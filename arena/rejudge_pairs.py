#!/usr/bin/env python3
"""Replay frozen Arena pairs with a new judge, without scheduling or ranking."""
from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from datetime import datetime, timezone
import fcntl
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sys
import tempfile
import time
import urllib.error
import urllib.request
from urllib.parse import urlsplit

import render_trajectory as renderer
from rubric_verdicts import validate_rubric_verdict

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / 'sandbox-image'))
from credential_redaction import (  # noqa: E402
    REDACTION_FAILURE_REPLACEMENT, assert_no_known_secrets, sanitize,
)
from trajectory_viewer.export_work_orders import scan_bytes  # noqa: E402

VALID_OUTCOMES = ('A比B好', 'B比A好', 'A和B都好', 'A和B都不好')
SAMPLING = {'temperature': 0}
RUBRIC_SCHEMA = 'rubric_verdicts.v1'
ENV_NAME = re.compile(r'[A-Za-z_][A-Za-z0-9_]*\Z')
UID = re.compile(r'[A-Za-z0-9_-]+\Z')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False) + '\n').encode('utf-8')


def fingerprint(value):
    return digest(encoded(value))


def read_json(path):
    return json.loads(path.read_bytes())


def read_rows(path):
    return [json.loads(line) for line in path.read_bytes().splitlines() if line.strip()]


def indexed(rows, key):
    result = {}
    for row in rows:
        value = row[key]
        if value in result:
            raise ValueError('duplicate ' + key)
        result[value] = row
    return result


def package_file(root, relative):
    relative = Path(relative)
    if relative.is_absolute() or '..' in relative.parts:
        raise ValueError('unsafe dataset-relative path')
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ValueError('missing or unsafe dataset file')
    return path


def atomic_bytes(path, data):
    scan_bytes(data)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
            temporary = Path(stream.name)
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        if temporary is not None and temporary.exists():
            temporary.unlink()


def write_json(path, value):
    atomic_bytes(path, encoded(value))


def safe_result(value, api_key):
    def replace(item):
        if isinstance(item, str):
            return item.replace(api_key, '[REDACTED]') if api_key else item
        if isinstance(item, list):
            return [replace(v) for v in item]
        if isinstance(item, dict):
            return {k: replace(v) for k, v in item.items()}
        return item

    result = sanitize(replace(value))
    blob = encoded(result)
    assert_no_known_secrets(blob.decode('utf-8'))
    if REDACTION_FAILURE_REPLACEMENT.encode() in blob:
        raise ValueError('redaction failed closed')
    return result


@dataclass
class Dataset:
    root: Path
    rows: list
    identity: dict
    template_sha256: str
    template_text: str = ''
    response_schema: str = 'result_reason.v1'


def load_dataset(directory, *, rubric_prompt_template=None):
    root = Path(directory).resolve()
    manifest_path = package_file(root, 'manifest.json')
    manifest = read_json(manifest_path)
    files = indexed(manifest['files'], 'path')
    for item in files.values():
        path = package_file(root, item['path'])
        data = path.read_bytes()
        if digest(data) != item['sha256'] or len(data) != item['bytes']:
            raise ValueError('dataset file hash or size mismatch: ' + item['path'])
    required = ('pairs.jsonl', 'tasks_with_rubrics.jsonl', 'reference/config.original.json',
                'reference/judge_prompt.original.md', 'reference/payload_checksums.jsonl')
    if not set(required) <= files.keys():
        raise ValueError('manifest does not cover the replay inputs')
    pairs = read_rows(root / 'pairs.jsonl')
    indexed(pairs, 'uid')
    tasks = indexed(read_rows(root / 'tasks_with_rubrics.jsonl'), 'task_id')
    checks = indexed(read_rows(root / 'reference/payload_checksums.jsonl'), 'uid')
    if (len(pairs) != manifest['counts']['battles'] or len(tasks) != manifest['counts']['tasks']
            or set(checks) != {p['uid'] for p in pairs}
            or set(tasks) != {p['task_id'] for p in pairs}):
        raise ValueError('dataset coverage mismatch')
    config = read_json(root / 'reference/config.original.json')
    if (set(config['valid_outcomes']) != set(VALID_OUTCOMES)
            or config['judge']['criteria_mode'] != 'task_rubric'):
        raise ValueError('unsupported original judging configuration')
    template_bytes = (root / 'reference/judge_prompt.original.md').read_bytes()
    template_sha256 = digest(template_bytes)
    if template_sha256 != manifest['prior_ruler']['prompt_sha256']:
        raise ValueError('original prompt template hash mismatch')
    template = template_bytes.decode('utf-8')
    active_template = template
    active_template_sha256 = template_sha256
    if rubric_prompt_template is not None:
        active_bytes = Path(rubric_prompt_template).read_bytes()
        scan_bytes(active_bytes)
        active_template = active_bytes.decode('utf-8')
        if not all('{' + key + '}' in active_template for key in renderer.PLACEHOLDERS):
            raise ValueError('rubric prompt must contain all six input placeholders')
        active_template_sha256 = digest(active_bytes)
    bundles, rows = {}, []
    for pair in pairs:
        uid, task_id = pair['uid'], pair['task_id']
        if (not isinstance(uid, str) or not UID.fullmatch(uid)
                or pair['question_id'] != task_id + '__' + uid
                or pair['model_a'] == pair['model_b']):
            raise ValueError('invalid fixed pair identity')
        task = tasks[task_id]
        if task['rubrics']['review_status'] != 'reviewed':
            raise ValueError('unreviewed rubric')
        runs, choices = [], {}
        for side in ('a', 'b'):
            choice = pair['run_choice'][side]
            relative = choice['relative_path']
            path = package_file(root, relative)
            if relative not in files or files[relative]['sha256'] != choice['sha256']:
                raise ValueError('pair trajectory hash mismatch')
            if path not in bundles:
                bundle = renderer.load_bundle(path, project_root=root)
                record = bundle.record
                if (record['run_status'] != 'completed' or bundle.task_id != task_id
                        or record.get('redaction', {}).get('applied') is not True):
                    raise ValueError('trajectory identity or redaction mismatch')
                dependencies = list((record.get('artifacts') or {}).values())
                for turn in bundle.turn_logs:
                    dependencies.extend(item['snapshot_path']
                                        for item in (turn.get('workspace_snapshot') or {}).get('files', []))
                if not all(dep in files for dep in dependencies):
                    raise ValueError('manifest does not cover a trajectory dependency')
                bundles[path] = bundle
            runs.append(bundles[path])
            choices[side] = {'relative_path': relative, 'sha256': choice['sha256']}
        payload = renderer.build_payload(*runs, task, config=config, template=template)
        prompt = payload['prompt']
        prompt_sha256 = digest(prompt.encode('utf-8'))
        if checks[uid]['task_id'] != task_id or checks[uid]['prompt_sha256'] != prompt_sha256:
            raise ValueError('complete prompt hash mismatch for ' + uid)
        expected_rubrics = None
        if rubric_prompt_template is not None:
            expected_rubrics = []
            for pos, turn in enumerate(task['rubrics']['turns'], start=1):
                if not isinstance(turn, dict):
                    continue
                checkpoints = [c for c in turn['checkpoints'] if isinstance(c, dict)]
                expected_rubrics.append({'turn_index': int(turn.get('turn_index') or pos),
                                         'rubric_indices': list(range(1, len(checkpoints) + 1))})
            prompt = renderer.fill_prompt(active_template, payload['parts'])
            prompt_sha256 = digest(prompt.encode('utf-8'))
        scan_bytes(prompt.encode('utf-8'))
        rows.append({k: pair[k] for k in ('uid', 'question_id', 'task_id', 'model_a', 'model_b')})
        rows[-1].update(run_choice=choices, prompt=prompt, prompt_sha256=prompt_sha256,
                        prompt_chars=len(prompt), render_meta=payload['render_meta'])
        if expected_rubrics is not None:
            rows[-1]['expected_rubrics'] = expected_rubrics
    identity = {'dataset_manifest_sha256': digest(manifest_path.read_bytes()),
                'inputs': {name: files[name]['sha256'] for name in required},
                'payloads': {r['uid']: r['prompt_sha256'] for r in rows}}
    if rubric_prompt_template is not None:
        identity['prompt_override'] = {'response_schema': RUBRIC_SCHEMA,
                                       'template_sha256': active_template_sha256,
                                       'original_template_sha256': template_sha256}
    return Dataset(root, rows, identity, active_template_sha256, active_template,
                   RUBRIC_SCHEMA if rubric_prompt_template is not None else 'result_reason.v1')


def load_env(path):
    if not path.is_file():
        return
    for line in path.read_text(encoding='utf-8').splitlines():
        line = line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, value = line.split('=', 1)
        key, value = key.strip(), value.strip().strip('\"').strip("'")
        if ENV_NAME.fullmatch(key) and value:
            os.environ.setdefault(key, value)


def resolve_credentials(args):
    load_env(Path(args.env_file))
    base_url = os.environ.get(args.base_url_env, '').strip()
    api_key = os.environ.get(args.api_key_env, '').strip()
    if not base_url or not api_key:
        raise ValueError('missing judge environment variables: ' + args.base_url_env + ', ' + args.api_key_env)
    parsed = urlsplit(base_url)
    if (parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username
            or parsed.password or parsed.query or parsed.fragment):
        raise ValueError('judge base URL must be HTTP(S), without credentials, query, or fragment')
    return base_url.rstrip('/') + '/chat/completions', api_key


def request_body(prompt, model):
    return {'model': model, 'messages': [{'role': 'user', 'content': prompt}], **SAMPLING}


def call_judge(prompt, *, model, endpoint, api_key, timeout):
    body = json.dumps(request_body(prompt, model)).encode('utf-8')
    request = urllib.request.Request(endpoint, data=body, headers={
        'Content-Type': 'application/json', 'Authorization': 'Bearer ' + api_key})
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode('utf-8'))


def parse_verdict_response(response, *, expected_rubrics=None):
    choice = response['choices'][0]
    if choice.get('finish_reason') in ('length', 'max_tokens', 'content_filter'):
        raise ValueError('incomplete judge response')
    content = choice['message']['content']
    if not isinstance(content, str) or not content.strip():
        raise ValueError('empty judge response')
    if expected_rubrics is not None:
        def unique_object(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError('duplicate judge JSON field')
                result[key] = value
            return result

        def invalid_constant(value):
            raise ValueError('nonfinite judge JSON value')

        verdict = json.loads(content, object_pairs_hook=unique_object, parse_constant=invalid_constant)
        return validate_rubric_verdict(verdict, expected_rubrics)
    cleaned = re.sub(r'^\s*```(?:json)?\s*|\s*```\s*$', '', content.strip())
    try:
        verdict = json.loads(cleaned)
    except json.JSONDecodeError:
        start, end = cleaned.find('{'), cleaned.rfind('}')
        if start < 0 or end <= start:
            raise ValueError('judge response is not JSON') from None
        verdict = json.loads(cleaned[start:end + 1])
    if (not isinstance(verdict, dict) or verdict.get('result') not in VALID_OUTCOMES
            or not isinstance(verdict.get('reason'), str) or not verdict['reason'].strip()):
        raise ValueError('invalid judge result or reason')
    verdict['reason'] = verdict['reason'].strip()
    return verdict


def parse_response(response):
    verdict = parse_verdict_response(response)
    return verdict['result'], verdict['reason']


def judge_one(row, args, endpoint, api_key, signature):
    attempts_dir = Path(args.out) / 'attempts' / row['uid']
    previous = [int(p.stem) for p in attempts_dir.glob('*.json') if p.stem.isdigit()]
    first_attempt = max(previous, default=0) + 1
    for retry in range(args.max_retries + 1):
        attempt = first_attempt + retry
        started = time.monotonic()
        record = {'uid': row['uid'], 'signature': signature, 'attempt': attempt,
                  'created_at': datetime.now(timezone.utc).isoformat(), 'timeout': args.timeout}
        response = None
        try:
            response = call_judge(row['prompt'], model=args.judge_model, endpoint=endpoint,
                                  api_key=api_key, timeout=args.timeout)
            verdict = parse_verdict_response(response, expected_rubrics=row.get('expected_rubrics'))
            record.update(status='success', response=response)
            result = {k: v for k, v in row.items() if k != 'prompt'}
            result.update(signature=signature, outcome=verdict['result'], reason=verdict['reason'], decided_by='judge',
                          ruler={'judge_model': args.judge_model, 'prompt_sha256': args.template_sha256,
                                 'criteria_mode': 'task_rubric'}, sampling=dict(SAMPLING),
                          judge_raw=response['choices'][0]['message']['content'],
                          judge_usage=response.get('usage'), judge_response_model=response.get('model'), attempt=attempt)
            if 'expected_rubrics' in row:
                result.update({key: verdict[key] for key in ('rubric_judgments', 'evidence_sufficient', 'confidence')})
                result.update(response_schema=RUBRIC_SCHEMA, review_required=not verdict['evidence_sufficient'])
        except Exception as exc:
            record.update(status='failed', error_type=type(exc).__name__)
            record['error_message'] = str(exc)[:2000]
            if isinstance(exc, urllib.error.HTTPError):
                record['http_status'] = exc.code
                record['error_body'] = exc.read(16000).decode('utf-8', errors='replace')
            if response is not None:
                record['response'] = response
            result = None
        record['elapsed_seconds'] = round(time.monotonic() - started, 3)
        write_json(attempts_dir / f'{attempt:06d}.json', safe_result(record, api_key))
        if result is not None:
            result = safe_result(result, api_key)
            write_json(Path(args.out) / 'results' / (row['uid'] + '.json'), result)
            return result
        if retry < args.max_retries:
            time.sleep(min(2 ** retry, 30))
    return None


def cached_results(out, dataset, signature):
    expected = {r['uid']: r for r in dataset.rows}
    results = {}
    for path in (out / 'results').glob('*.json'):
        value = read_json(path)
        uid = value['uid']
        if uid not in expected or path.name != uid + '.json':
            raise ValueError('unexpected cached battle')
        row = expected[uid]
        if (value['signature'] != signature or value['outcome'] not in VALID_OUTCOMES
                or not isinstance(value.get('reason'), str) or not value['reason'].strip()
                or any(value[k] != row[k] for k in ('task_id', 'model_a', 'model_b', 'run_choice', 'prompt_sha256'))):
            raise ValueError('cached judgment identity mismatch')
        if 'expected_rubrics' in row:
            verdict = parse_verdict_response({'choices': [{'message': {'content': value['judge_raw']}}]},
                                             expected_rubrics=row['expected_rubrics'])
            if (value.get('response_schema') != RUBRIC_SCHEMA
                    or value.get('expected_rubrics') != row['expected_rubrics']
                    or value.get('review_required') is not (not verdict['evidence_sufficient'])
                    or value['outcome'] != verdict['result'] or value['reason'] != verdict['reason']
                    or any(value.get(key) != verdict[key]
                           for key in ('rubric_judgments', 'evidence_sufficient', 'confidence'))):
                raise ValueError('cached rubric judgment mismatch')
        results[uid] = value
    return results


def summarize(out, dataset, signature):
    results = cached_results(out, dataset, signature)
    ordered = [results[row['uid']] for row in dataset.rows if row['uid'] in results]
    atomic_bytes(out / 'battles.jsonl', b''.join(encoded(r) for r in ordered))
    coverage = {'total': len(dataset.rows), 'succeeded': len(results),
                'remaining_uids': [r['uid'] for r in dataset.rows if r['uid'] not in results],
                'complete': len(results) == len(dataset.rows)}
    if dataset.response_schema == RUBRIC_SCHEMA:
        coverage['review_required_uids'] = [r['uid'] for r in ordered if r['review_required']]
        coverage['evidence_sufficient_count'] = sum(r['evidence_sufficient'] for r in ordered)
    write_json(out / 'coverage.json', coverage)
    return results, coverage


def run(args):
    if (args.workers < 1 or args.max_retries < 0 or not math.isfinite(args.timeout) or args.timeout <= 0
            or (args.limit is not None and args.limit < 1)):
        raise ValueError('workers, timeout and limit must be positive; retries must be nonnegative')
    if not all(ENV_NAME.fullmatch(v) for v in (args.base_url_env, args.api_key_env)):
        raise ValueError('invalid credential environment variable name')
    if args.execute and (not args.judge_model or not args.judge_model.strip()):
        raise ValueError('--judge-model is required with --execute')
    dataset = load_dataset(args.dataset, rubric_prompt_template=args.rubric_prompt_template)
    out = Path(args.out).resolve()
    if out.is_relative_to(dataset.root) or dataset.root.is_relative_to(out):
        raise ValueError('output must be separate from the frozen dataset')
    out.mkdir(parents=True, exist_ok=True)
    args.out = str(out)
    args.template_sha256 = dataset.template_sha256
    with (out / '.rejudge.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('another rejudge process is using this output') from None
        dataset_fingerprint = fingerprint(dataset.identity)
        manifest_path = out / 'run_manifest.json'
        existing_manifest = read_json(manifest_path) if manifest_path.exists() else None
        preflight_path = out / 'preflight.json'
        if existing_manifest is not None and existing_manifest['identity']['dataset'] != dataset.identity:
            raise ValueError('output belongs to a different dataset; use a new --out')
        if preflight_path.exists() and read_json(preflight_path)['dataset_fingerprint'] != dataset_fingerprint:
            raise ValueError('output preflight belongs to a different dataset; use a new --out')
        if existing_manifest is None and any((out / name).exists() for name in ('results', 'attempts', 'battles.jsonl')):
            raise ValueError('existing output has no replay manifest; use a new --out')
        template_archive = out / 'judge_prompt.md'
        if template_archive.exists() and digest(template_archive.read_bytes()) != dataset.template_sha256:
            raise ValueError('archived prompt differs; use a new --out')
        if args.execute:
            endpoint, api_key = resolve_credentials(args)
            identity = {'dataset': dataset.identity, 'judge_model': args.judge_model,
                        'endpoint_sha256': digest(endpoint.encode('utf-8')), 'protocol': 'chat_completions',
                        'sampling': dict(SAMPLING), 'message_roles': ['user']}
            signature = fingerprint(identity)
            if existing_manifest is not None and existing_manifest['signature'] != signature:
                raise ValueError('output belongs to different inputs, judge, or endpoint; use a new --out')
        selected = dataset.rows[:args.limit] if args.limit else dataset.rows
        atomic_bytes(template_archive, dataset.template_text.encode('utf-8'))
        for row in selected:
            write_json(out / 'judge_payloads' / (row['uid'] + '.json'), row)
        preflight = {'battles': len(dataset.rows), 'selected': len(selected),
                     'dataset_fingerprint': dataset_fingerprint,
                     'complete_prompts_verified': len(dataset.rows), 'template_sha256': dataset.template_sha256,
                     'sampling': dict(SAMPLING), 'min_prompt_chars': min(r['prompt_chars'] for r in dataset.rows),
                     'max_prompt_chars': max(r['prompt_chars'] for r in dataset.rows)}
        if dataset.response_schema == RUBRIC_SCHEMA:
            preflight.update(response_schema=RUBRIC_SCHEMA, original_complete_prompts_verified=len(dataset.rows),
                             expected_rubric_judgments=sum(len(t['rubric_indices']) * 2
                                                          for r in dataset.rows for t in r['expected_rubrics']))
        write_json(out / 'preflight.json', preflight)
        if not args.execute:
            print(json.dumps(dict(preflight, mode='dry-run', judge_requests=0), ensure_ascii=False))
            return 0
        if existing_manifest is None:
            write_json(manifest_path, {'schema_version': 'fixed_pair_rejudge.v1', 'signature': signature,
                                      'identity': identity, 'created_at': datetime.now(timezone.utc).isoformat()})
        completed, _ = summarize(out, dataset, signature)
        pending = [row for row in selected if row['uid'] not in completed]
        print(f'Preflight passed: {len(dataset.rows)} fixed pairs; {len(pending)} requests pending.', flush=True)
        failed = 0
        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            jobs = {pool.submit(judge_one, row, args, endpoint, api_key, signature): row['uid'] for row in pending}
            for job in as_completed(jobs):
                result = job.result()
                failed += result is None
                _, coverage = summarize(out, dataset, signature)
                print(f'{jobs[job]}: {"success" if result else "failed"}; '
                      f'{coverage["succeeded"]}/{coverage["total"]} complete', flush=True)
        _, coverage = summarize(out, dataset, signature)
        print(json.dumps(coverage, ensure_ascii=False))
        return 1 if failed else 0


def parser():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--dataset', required=True, help='Frozen extraction directory with pairs.jsonl and manifest.json')
    ap.add_argument('--out', required=True, help='Separate output directory; reuse it to resume the same judge')
    ap.add_argument('--judge-model', help='Exact new judge model ID; required for live requests')
    ap.add_argument('--rubric-prompt-template', help='Use a new rubric-verdict template after verifying frozen inputs')
    ap.add_argument('--execute', action='store_true', help='Send judge requests; default is offline preflight only')
    ap.add_argument('--limit', type=int, help='Process the first N fixed pairs; omit on resume to finish all pairs')
    ap.add_argument('--base-url-env', default='ARENA_JUDGE_BASE_URL')
    ap.add_argument('--api-key-env', default='ARENA_JUDGE_API_KEY')
    ap.add_argument('--env-file', default=str(ROOT / 'arena/.env'))
    ap.add_argument('--workers', type=int, default=4)
    ap.add_argument('--timeout', type=float, default=300)
    ap.add_argument('--max-retries', type=int, default=1)
    return ap


def main():
    try:
        return run(parser().parse_args())
    except (ValueError, KeyError, TypeError, IndexError, OSError) as exc:
        # Exception values can contain server responses or source data.
        print('Rejudge stopped: ' + type(exc).__name__ + '. Check frozen inputs, configuration, and output identity.',
              file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
