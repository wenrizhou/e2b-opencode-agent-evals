#!/usr/bin/env python3
"""Normalize extracted reason labels with judge, then count unique losing battles."""
from __future__ import annotations

import argparse
import csv
from collections import Counter
import io
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import unicodedata

from build_leaderboard import atomic_text, load_config
from discover_judge_reasons import call_judge, _load_env_file, _parse_content
from postprocess_leaderboard import safe

ROOT = Path(__file__).resolve().parents[1]
ARENA = ROOT / "arena"
PROMPT_PATH = ARENA / "prompts/reason_merge_v1.md"


def make_batches(rows: list[dict], batch_size: int) -> list[list[dict]]:
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    return [rows[i:i + batch_size] for i in range(0, len(rows), batch_size)]


def _key(value: str) -> str:
    return "".join(unicodedata.normalize("NFKC", value).split())


def build_candidates(discovery_dir: Path) -> list[dict]:
    occurrences: dict[str, dict] = {}
    for result_path in sorted(discovery_dir.glob("batch_*.result.json")):
        result = json.loads(result_path.read_text(encoding="utf-8"))
        if result.get("status") != "ok":
            raise ValueError(f"discovery batch is not successful: {result_path.name}")
        input_path = discovery_dir / result_path.name.replace(".result.json", ".input.json")
        source = {row["uid"]: row for row in json.loads(input_path.read_text(encoding="utf-8"))}
        for item in result["result"]["items"]:
            uid = item["uid"]
            for reason in item["reasons"]:
                label = reason["label"].strip()
                entry = occurrences.setdefault(label, {"label": label, "uids": set(), "examples": []})
                entry["uids"].add(uid)
                if len(entry["examples"]) < 3:
                    entry["examples"].append({"uid": uid, "quote": reason["quote"],
                                              "loser_model": source.get(uid, {}).get("loser_model")})
    candidates = []
    for entry in occurrences.values():
        entry["uids"] = sorted(entry["uids"])
        entry["count"] = len(entry["uids"])
        candidates.append(entry)
    candidates.sort(key=lambda x: (-x["count"], _key(x["label"])))
    return candidates


def _prompt(batch_id: str, batch: list[dict]) -> str:
    data = [{"label": x["label"], "mention_count": x["count"], "examples": x["examples"]} for x in batch]
    return PROMPT_PATH.read_text(encoding="utf-8") + "\n\n本批次 batch_id: " + batch_id + "\n输入标签:\n" + json.dumps(data, ensure_ascii=False, sort_keys=True) + "\n"


def write_batch_files(candidates: list[dict], out: Path, batch_size: int = 100) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    (out / "candidates.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False, sort_keys=True) + "\n" for x in candidates), encoding="utf-8")
    entries = []
    for index, batch in enumerate(make_batches(candidates, batch_size), 1):
        batch_id = f"batch_{index:04d}"
        inp, prompt = out / f"{batch_id}.input.json", out / f"{batch_id}.prompt.txt"
        inp.write_text(json.dumps(batch, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        prompt.write_text(_prompt(batch_id, batch), encoding="utf-8")
        import hashlib
        entries.append({"batch_id": batch_id, "count": len(batch), "input": inp.name,
                        "prompt": prompt.name, "prompt_sha256": hashlib.sha256(prompt.read_bytes()).hexdigest(),
                        "result": f"{batch_id}.result.json"})
    manifest = {"schema_version": "reason_merge_batches.v1", "generated_at": datetime.now(timezone.utc).isoformat(),
                "candidate_count": len(candidates), "batch_size": batch_size, "batch_count": len(entries),
                "prompt": str(PROMPT_PATH.resolve()), "batches": entries}
    (out / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return manifest


def validate_mapping(answer: dict, batch: list[dict]) -> dict:
    if not isinstance(answer, dict) or not isinstance(answer.get("items"), list):
        raise ValueError("mapping result must contain items")
    source = {x["label"] for x in batch}; seen = set(); items = []
    for item in answer["items"]:
        if not isinstance(item, dict) or not isinstance(item.get("label"), str):
            raise ValueError("unknown label in mapping")
        supplied = item["label"]
        matches = [label for label in source if _key(label) == _key(supplied)]
        if len(matches) != 1:
            raise ValueError("unknown or ambiguous label in mapping")
        label, canonical = matches[0], item.get("canonical_label")
        if label in seen or not isinstance(canonical, str) or not canonical.strip():
            raise ValueError("duplicate label or empty canonical label")
        seen.add(label); items.append({"label": label, "canonical_label": canonical.strip(),
                                       "reason": str(item.get("reason") or "").strip()})
    if seen != source:
        raise ValueError("judge did not return every candidate label exactly once")
    return {"items": items}


def write_mapping(path, mapping):
    _write_json(path, {'items': [{'label': label, 'canonical_label': canonical}
                                for label, canonical in sorted(mapping.items())]})


def compose_mapping(initial, final):
    if set(initial.values()) != set(final):
        raise ValueError('global mapping does not cover the local labels')
    return {raw: final[canonical] for raw, canonical in initial.items()}


def frequency_report(candidates, mappings, source):
    groups = aggregate_candidates(candidates, mappings)
    if not source:
        raise ValueError('frequency denominator is empty')
    for rank, group in enumerate(groups, 1):
        if set(group['uids']) - set(source):
            raise ValueError('group references unknown battles')
        group.update(rank=rank, rate=group['mention_count'] / len(source),
                     task_count=len({source[u]['task_id'] for u in group['uids']}),
                     models=dict(Counter(source[u]['loser_model'] for u in group['uids'])))
    return {'schema_version': 'reason_frequency.v2', 'status': 'candidate',
            'denominator': len(source), 'raw_label_count': len(candidates),
            'reason_mentions': sum(c['count'] for c in candidates),
            'group_count': len(groups), 'groups': groups,
            'policy': 'Distinct losing battle UIDs per reason / all screened decisive judge reasons; '
                      'multi-label percentages may exceed 100%; not task defect incidence.'}


def load_local_mapping(out):
    manifest = json.loads((out / 'manifest.json').read_text())
    candidates = [json.loads(x) for x in (out / 'candidates.jsonl').read_text().splitlines() if x.strip()]
    mappings = {}
    for entry in manifest['batches']:
        row = json.loads((out / entry['result']).read_text())
        prompt_hash = hashlib.sha256((out / entry['prompt']).read_bytes()).hexdigest()
        if row.get('status') != 'ok' or row.get('prompt_sha256') != prompt_hash:
            raise ValueError(f"batch not successful or prompt changed: {entry['batch_id']}")
        batch = json.loads((out / entry['input']).read_text())
        # Historical successful outputs retain their exact original labels.
        items = row['result']['items']
        if len(items) != len(batch) or {x['label'] for x in items} != {x['label'] for x in batch}:
            raise ValueError('incomplete local label coverage')
        for item in items:
            if item['label'] in mappings:
                raise ValueError('duplicate local label')
            mappings[item['label']] = item['canonical_label']
    if set(mappings) != {x['label'] for x in candidates}:
        raise ValueError('missing candidate mappings')
    return candidates, mappings


def validate_review(answer, groups):
    if not isinstance(answer, dict) or not isinstance(answer.get('reviewed_groups'), list):
        raise ValueError('review requires covered group IDs')
    supplied, expected = answer['reviewed_groups'], {g['id'] for g in groups}
    if not all(isinstance(x, str) for x in supplied) or len(supplied) != len(expected) or set(supplied) != expected:
        raise ValueError('review did not cover every group')
    source = {m['id']: m for g in groups for m in g['members']}
    corrections = answer.get('corrections')
    if not isinstance(corrections, list):
        raise ValueError('review requires corrections list')
    result = {}
    for item in corrections:
        if not isinstance(item, dict) or item.get('id') not in source:
            raise ValueError('review correction references unknown label')
        canonical, reason = item.get('canonical_label'), item.get('reason')
        if not isinstance(canonical, str) or not canonical.strip() or not isinstance(reason, str) or not reason.strip():
            raise ValueError('correction requires label and explanation')
        label = source[item['id']]['label']
        if label in result:
            raise ValueError('duplicate correction')
        result[label] = canonical.strip()
    return result


def review_mapping(candidates, mapping, out, cfg, workers, run):
    by_label = {c['label']: c for c in candidates}
    review_groups, label_number = [], 0
    for group in aggregate_candidates(candidates, mapping):
        if group['raw_label_count'] < 2:
            continue
        members = []
        for label in group['labels']:
            label_number += 1
            members.append({'id': f'R{label_number:05d}', 'label': label,
                            'quote': (by_label[label]['examples'] or [{}])[0].get('quote', '')})
        review_groups.append({'id': f'G{len(review_groups)+1:04d}',
                              'canonical_label': group['canonical_label'], 'members': members})
    batches, pending, size = [], [], 0
    for group in review_groups:
        cost = len(json.dumps(group, ensure_ascii=False))
        if pending and size + cost > 18000:
            batches.append(pending)
            pending, size = [], 0
        pending.append(group)
        size += cost
    if pending:
        batches.append(pending)
    directory = out / 'semantic_review'
    directory.mkdir(parents=True, exist_ok=True)
    metadata = {'groups': len(review_groups), 'raw_labels': label_number, 'batches': len(batches)}
    _write_json(directory / 'manifest.json', metadata)
    print('semantic review: ' + json.dumps(metadata), flush=True)

    def process(index, batch):
        stem = f'batch_{index:04d}'
        result_path = directory / (stem + '.result.json')
        if not run and (not result_path.exists() or json.loads(result_path.read_text()).get('status') != 'ok'):
            raise ValueError('semantic review missing; use --run')
        prompt = (ARENA / 'prompts/reason_merge_review_v1.md').read_text() + '\n' + json.dumps(batch, ensure_ascii=False, separators=(',', ':'))
        result = _request_json(directory, stem, prompt, cfg, lambda answer: validate_review(answer, batch))
        print(f'review {stem} ok corrections={len(result)}', flush=True)
        return result

    changes, failures = {}, []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(process, i, b) for i, b in enumerate(batches, 1)]
        for future in as_completed(futures):
            try:
                changes.update(future.result())
            except ValueError as exc:
                failures.append(str(exc))
                print(str(exc), flush=True)
    if failures:
        raise ValueError(f'{len(failures)} semantic review batches failed; rerun resumes')
    write_mapping(directory / 'corrections.json', changes)
    return {**mapping, **changes}, {**metadata, 'corrected_labels': len(changes)}


def global_merge(out, discovery_dir, config_path, rounds=1, run=False, review=False, workers=2):
    if rounds < 1:
        raise ValueError('global rounds must be positive')
    candidates, initial = load_local_mapping(out)
    source, evidence = {}, []
    discovery_manifest = json.loads((discovery_dir / 'manifest.json').read_text())
    hashes = {}
    for entry in discovery_manifest['batches']:
        inp, res = discovery_dir / entry['input'], discovery_dir / entry['result']
        batch, result = json.loads(inp.read_text()), json.loads(res.read_text())
        if result.get('status') != 'ok':
            raise ValueError('discovery is incomplete')
        uids = {x['uid'] for x in batch}
        if uids & set(source) or uids != {x['uid'] for x in result['result']['items']}:
            raise ValueError('duplicate or incomplete discovery UIDs')
        source.update({x['uid']: x for x in batch})
        for item in result['result']['items']:
            for reason in item['reasons']:
                if reason['quote'] not in source[item['uid']]['reason']:
                    raise ValueError('nonverbatim discovery evidence')
                evidence.append({'uid': item['uid'], **reason})
        hashes[str(inp.resolve())] = hashlib.sha256(inp.read_bytes()).hexdigest()
        hashes[str(res.resolve())] = hashlib.sha256(res.read_bytes()).hexdigest()
    if set(initial) != {e['label'] for e in evidence}:
        raise ValueError('local mappings differ from source discovery labels')
    cfg = load_config(config_path)
    _load_env_file(ARENA / '.env')
    current_mapping = initial
    history = []
    directory = out / 'global'
    for number in range(1, rounds + 1):
        current_groups = aggregate_candidates(candidates, current_mapping)
        current = [{'label': x['canonical_label'], 'uids': x['uids'],
                    'count': x['mention_count'], 'examples': x['examples']}
                   for x in current_groups]
        payload = [{'id': f'C{i:04d}', 'label': x['label']} for i, x in enumerate(current, 1)]
        prompt = (ARENA / 'prompts/reason_global_merge_v1.md').read_text() + '\n' + json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
        stem = f'round_{number:02d}'
        result_path = directory / (stem + '.result.json')
        if not run and (not result_path.exists() or json.loads(result_path.read_text()).get('status') != 'ok'):
            raise ValueError('global result missing; use --run to request judge')
        mapping = _request_json(directory, stem, prompt, cfg,
                                lambda answer: validate_global_groups(answer, current))
        current_mapping = compose_mapping(current_mapping, mapping)
        history.append({'round': number, 'input_groups': len(current),
                        'output_groups': len(set(current_mapping.values()))})
        print(f'global round {number}: {len(current)} -> {history[-1]["output_groups"]}', flush=True)
    review_meta = None
    if review:
        current_mapping, review_meta = review_mapping(candidates, current_mapping, out, cfg, workers, run)
    report = frequency_report(candidates, current_mapping, source)
    report['semantic_review'] = review_meta
    report.update(judge_model=cfg['judge']['model'], global_rounds=history,
                  generated_at=datetime.now(timezone.utc).isoformat(), source_sha256=hashes)
    _write_json(out / 'merged_reason_frequency.json', report)
    write_mapping(out / 'label_mapping.json', current_mapping)
    for row in evidence:
        row['canonical_label'] = current_mapping[row['label']]
        row.update({k: source[row['uid']][k] for k in ('task_id', 'model_a', 'model_b', 'loser_model')})
    atomic_text(out / 'merged_reason_evidence.jsonl', ''.join(json.dumps(safe(x), ensure_ascii=False) + '\n' for x in evidence))
    table = io.StringIO()
    writer = csv.writer(table)
    writer.writerow(['rank', 'reason', 'mention_count', 'denominator', 'rate', 'task_count', 'raw_label_count'])
    for group in report['groups']:
        writer.writerow([group['rank'], group['canonical_label'], group['mention_count'], report['denominator'],
                         group['rate'], group['task_count'], group['raw_label_count']])
    atomic_text(out / 'merged_reason_frequency.csv', table.getvalue())
    lines = ['# 跨批次裁判败因候选频次', '',
             f"分母：{report['denominator']} 条筛选后的有胜负裁判理由。共 {report['group_count']} 个候选原因。", '',
             '每个原因按不同对战 UID 计数；一场可涉及多类，比例之和可能超过 100%。这是裁判理由提及率，不是任务缺陷发生率。', '',
             '以下列出前 100 项；全部候选、原始标签映射和证据见同目录 JSON、CSV 和 JSONL。', '',
             '| 排名 | 候选原因 | 提及场数 | 提及率 | 涉及题目数 |', '|---:|---|---:|---:|---:|']
    for g in report['groups'][:100]:
        label = g['canonical_label'].replace('|', '\\|').replace('\n', ' ')
        lines.append(f"| {g['rank']} | {label} | {g['mention_count']} | {g['rate']:.2%} | {g['task_count']} |")
    atomic_text(out / 'merged_reason_frequency.md', '\n'.join(lines) + '\n')
    return report


def validate_id_mapping(answer, batch):
    if not isinstance(answer, dict) or not isinstance(answer.get('items'), list):
        raise ValueError('mapping requires items')
    source = {f'L{i:04d}': x for i, x in enumerate(batch, 1)}
    seen, items = set(), []
    for item in answer['items']:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str):
            raise ValueError('invalid label ID')
        ident = item['id']
        if ident not in source or ident in seen:
            raise ValueError('unknown or duplicate label ID')
        canonical = item.get('canonical_label')
        if not isinstance(canonical, str) or not canonical.strip():
            raise ValueError('empty canonical label')
        seen.add(ident)
        items.append({'label': source[ident]['label'], 'canonical_label': canonical.strip()})
    if seen != set(source):
        raise ValueError('missing label IDs')
    return {'items': items}


def validate_global_groups(answer, batch):
    if not isinstance(answer, dict) or not isinstance(answer.get('groups'), list):
        raise ValueError('global result requires groups')
    source = {f'C{i:04d}': x['label'] for i, x in enumerate(batch, 1)}
    mapping = {label: label for label in source.values()}
    used, names = set(), set()
    for group in answer['groups']:
        if not isinstance(group, dict):
            raise ValueError('invalid global group')
        ids, canonical = group.get('member_ids'), group.get('canonical_label')
        if (not isinstance(ids, list) or len(ids) < 2
                or not all(isinstance(x, str) for x in ids)
                or len(set(ids)) != len(ids) or any(x not in source or x in used for x in ids)):
            raise ValueError('unknown, duplicate or overlapping global IDs')
        if not isinstance(canonical, str) or not canonical.strip():
            raise ValueError('empty global canonical label')
        canonical = canonical.strip()
        if canonical in names:
            raise ValueError('canonical name must identify a single group')
        if canonical in mapping and canonical not in {source[x] for x in ids}:
            raise ValueError('canonical name collides with an unlisted input label')
        used.update(ids)
        names.add(canonical)
        for ident in ids:
            mapping[source[ident]] = canonical
    return mapping


def _write_json(path, value):
    atomic_text(path, json.dumps(safe(value), ensure_ascii=False, indent=2) + '\n')


def _request_json(directory, stem, prompt, cfg, validator):
    """Record attempts and bind caches to the prompt, model and endpoint."""
    directory.mkdir(parents=True, exist_ok=True)
    judge_cfg = cfg['judge']
    base_url = os.environ.get(judge_cfg['base_url_env'], '').strip()
    api_key = os.environ.get(judge_cfg['api_key_env'], '').strip()
    if not base_url or not api_key:
        raise ValueError('judge credentials are missing')
    prompt = safe(prompt)
    prompt_hash = hashlib.sha256(prompt.encode()).hexdigest()
    signature = hashlib.sha256(json.dumps({
        'prompt_sha256': prompt_hash, 'model': judge_cfg['model'],
        'endpoint_sha256': hashlib.sha256(base_url.encode()).hexdigest(),
    }, sort_keys=True).encode()).hexdigest()
    result_path = directory / (stem + '.result.json')
    request_path = directory / (stem + '.request.json')
    if request_path.exists() and json.loads(request_path.read_text())['signature'] != signature:
        raise ValueError('request inputs changed; use a fresh output directory')
    if result_path.exists():
        cached = json.loads(result_path.read_text())
        if cached.get('status') == 'ok' and cached.get('signature') == signature:
            return validator(cached['answer'])
    atomic_text(directory / (stem + '.prompt.txt'), prompt)
    _write_json(request_path, {'signature': signature, 'prompt_sha256': prompt_hash,
                              'judge_model': judge_cfg['model']})
    number = len(list(directory.glob(stem + '.attempt_*.json'))) + 1
    record = {'signature': signature, 'judge_model': judge_cfg['model'],
              'prompt_sha256': prompt_hash, 'created_at': datetime.now(timezone.utc).isoformat()}
    try:
        response = call_judge(prompt, judge_cfg, base_url, api_key)
        answer = safe(_parse_content(response['content']))
        record.update(answer=answer, usage=safe(response.get('usage')))
        result = validator(answer)
        record.update(status='ok')
    except Exception as exc:
        record.update(status='error', error_type=type(exc).__name__)
        _write_json(directory / f'{stem}.attempt_{number:03d}.json', record)
        _write_json(result_path, record)
        raise ValueError(f'{stem} failed: {type(exc).__name__}') from None
    _write_json(directory / f'{stem}.attempt_{number:03d}.json', record)
    _write_json(result_path, record)
    return result


def retry_with_ids(out, config_path, workers=2):
    cfg = load_config(config_path)
    _load_env_file(ARENA / '.env')
    manifest = json.loads((out / 'manifest.json').read_text())
    todo = [e for e in manifest['batches'] if not (out / e['result']).exists()
            or json.loads((out / e['result']).read_text()).get('status') != 'ok']

    def process(entry):
        batch = json.loads((out / entry['input']).read_text())
        payload = [{'id': f'L{i:04d}', 'label': x['label'], 'examples': x['examples']}
                   for i, x in enumerate(batch, 1)]
        prompt = (ARENA / 'prompts/reason_merge_ids_v1.md').read_text() + '\n' + json.dumps(payload, ensure_ascii=False)
        result = _request_json(out / 'id_retries', entry['batch_id'], prompt, cfg,
                               lambda answer: validate_id_mapping(answer, batch))
        old = out / entry['result']
        if old.exists() and not old.with_suffix('.previous.json').exists():
            atomic_text(old.with_suffix('.previous.json'), old.read_text())
        _write_json(old, {'schema_version': 'reason_merge_result.v1', 'status': 'ok',
                         'batch_id': entry['batch_id'], 'prompt_sha256': entry['prompt_sha256'],
                         'method': 'id_retry', 'request': f"id_retries/{entry['batch_id']}.request.json",
                         'result': result})
        return entry['batch_id']

    failures = 0
    with ThreadPoolExecutor(max_workers=workers) as executor:
        pending = {executor.submit(process, e): e['batch_id'] for e in todo}
        for future in as_completed(pending):
            try:
                print(f'{future.result()} ok', flush=True)
            except ValueError as exc:
                failures += 1
                print(str(exc), flush=True)
    return failures


def aggregate_candidates(candidates: list[dict], mappings: dict[str, str]) -> list[dict]:
    groups = {}
    for candidate in candidates:
        canonical = mappings.get(candidate["label"])
        if not canonical:
            raise ValueError(f"missing mapping for {candidate['label']}")
        group = groups.setdefault(canonical, {"canonical_label": canonical, "labels": set(), "uids": set(), "examples": []})
        group["labels"].add(candidate["label"]); group["uids"].update(candidate["uids"])
        for example in candidate.get("examples", []):
            if len(group["examples"]) < 5: group["examples"].append(example)
    output = []
    for group in groups.values():
        group["labels"] = sorted(group["labels"]); group["uids"] = sorted(group["uids"])
        group["mention_count"] = len(group["uids"]); group["raw_label_count"] = len(group["labels"])
        output.append(group)
    output.sort(key=lambda x: (-x["mention_count"], _key(x["canonical_label"])))
    return output


def run_batches(out: Path, config_path: Path, workers: int = 1, limit: int | None = None) -> tuple[int, int]:
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    cfg = load_config(config_path); _load_env_file(ARENA / ".env"); judge_cfg = cfg["judge"]
    import os
    base_url, api_key = os.environ.get(judge_cfg["base_url_env"], "").strip(), os.environ.get(judge_cfg["api_key_env"], "").strip()
    if not base_url or not api_key: raise ValueError("judge credentials are missing")
    todo = []
    for entry in manifest["batches"]:
        path = out / entry["result"]
        if path.exists():
            try:
                old = json.loads(path.read_text(encoding="utf-8"))
                if old.get("status") == "ok" and old.get("prompt_sha256") == entry["prompt_sha256"]: continue
            except (OSError, json.JSONDecodeError): pass
        todo.append(entry)
    if limit is not None: todo = todo[:limit]
    def process(entry):
        batch = json.loads((out / entry["input"]).read_text(encoding="utf-8")); prompt = (out / entry["prompt"]).read_text(encoding="utf-8")
        row = {"schema_version":"reason_merge_result.v1","batch_id":entry["batch_id"],"prompt_sha256":entry["prompt_sha256"],"created_at":datetime.now(timezone.utc).isoformat()}
        try:
            response = call_judge(prompt, judge_cfg, base_url, api_key)
            row.update(status="ok", result=validate_mapping(_parse_content(response["content"]), batch), usage=response.get("usage"))
        except Exception as exc:
            row.update(status="error", error_type=type(exc).__name__, error_detail=str(exc).replace("\\n", " ")[:240])
        (out / entry["result"]).write_text(json.dumps(row, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return entry["batch_id"], row["status"]
    failed = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(process, entry) for entry in todo]
        for future in as_completed(futures):
            batch_id, status = future.result(); failed += status != "ok"; print(f"{batch_id} {status}", flush=True)
    return len(todo), failed


def aggregate_results(out: Path) -> list[dict]:
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8")); candidates = [json.loads(x) for x in (out / "candidates.jsonl").read_text().splitlines() if x.strip()]
    mappings = {}
    for entry in manifest["batches"]:
        row = json.loads((out / entry["result"]).read_text())
        if row.get("status") != "ok": raise ValueError(f"batch not successful: {entry['batch_id']}")
        for item in row["result"]["items"]: mappings[item["label"]] = item["canonical_label"]
    result = aggregate_candidates(candidates, mappings)
    (out / "merged_reason_frequency.json").write_text(json.dumps({"schema_version":"reason_frequency.v1","source_candidates":len(candidates),"groups":result},ensure_ascii=False,indent=2)+"\n")
    return result


def main(argv=None) -> int:
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--discovery-dir",type=Path,required=True); parser.add_argument("--out-dir",type=Path,required=True)
    parser.add_argument("--prepare-only",action="store_true"); parser.add_argument("--run",action="store_true"); parser.add_argument("--aggregate",action="store_true")
    parser.add_argument('--global-merge', action='store_true')
    parser.add_argument('--global-rounds', type=int, default=1)
    parser.add_argument('--review', action='store_true')
    parser.add_argument('--retry-with-ids', action='store_true')
    parser.add_argument("--batch-size",type=int,default=100); parser.add_argument("--workers",type=int,default=1); parser.add_argument("--limit",type=int); parser.add_argument("--config",type=Path,default=ARENA/"config.json")
    args=parser.parse_args(argv)
    if args.run and args.prepare_only: raise SystemExit("--run and --prepare-only are mutually exclusive")
    if args.retry_with_ids:
        if not args.run:
            parser.error('--retry-with-ids requires --run')
        return 3 if retry_with_ids(args.out_dir, args.config, args.workers) else 0
    if args.global_merge:
        report = global_merge(args.out_dir, args.discovery_dir, args.config, args.global_rounds,
                              args.run, args.review, args.workers)
        print(json.dumps({'groups': report['group_count'], 'denominator': report['denominator']}))
        return 0
    if not (args.out_dir/"manifest.json").exists() or args.prepare_only:
        candidates=build_candidates(args.discovery_dir); write_batch_files(candidates,args.out_dir,args.batch_size)
        print(json.dumps({"prepared":True,"candidates":len(candidates),"batches":len(make_batches(candidates,args.batch_size)),"out_dir":str(args.out_dir.resolve())},ensure_ascii=False))
    if args.run:
        submitted,failed=run_batches(args.out_dir,args.config,args.workers,args.limit); print(json.dumps({"submitted":submitted,"failed":failed},ensure_ascii=False)); return 3 if failed else 0
    if args.aggregate:
        groups=aggregate_results(args.out_dir); print(json.dumps({"aggregated":len(groups),"output":str((args.out_dir/"merged_reason_frequency.json").resolve())},ensure_ascii=False))
    return 0

if __name__ == "__main__": raise SystemExit(main())
