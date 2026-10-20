"""Anthropic Messages transport and resumable writing for category reports."""

import json
import os
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request

from build_leaderboard import atomic_text
from model_report_automation import run_analysis_jobs, summary_evidence
from postprocess_leaderboard import digest, dumps, load_env_file
from track_report_analysis import track_analysis_job


RETRY_FEEDBACK = (
    '\n\n引用校验反馈：上一次输出中有引用与证据原文不一致。请重新生成有证据支持的分析。'
    '使用少于 80 个字符的简短原文引用，优先引用用户消息或助手回复，避免引用序列化 JSON 或跨行文本。'
    '逐字复制，不得更改标点、空白或反斜杠。逐一核对证据 ID 与引用原文，分析结论应限于这些引用所能支持的内容。'
)


def writer_config(model, endpoint, api_key_env, *, max_tokens=8192, timeout=600, max_retries=2):
    url = urllib.parse.urlsplit(endpoint)
    if (url.scheme != 'https' or not url.hostname or url.username or url.password
            or url.query or url.fragment or not url.path.endswith('/messages')):
        raise ValueError('report endpoint must be an HTTPS Messages URL without credentials or query parameters')
    if not model.strip() or not api_key_env.strip() or max_tokens < 1 or timeout <= 0 or max_retries < 0:
        raise ValueError('invalid report writer settings')
    return dict(model=model, endpoint=endpoint, api_key_env=api_key_env, max_tokens=max_tokens,
                timeout=timeout, max_retries=max_retries, anthropic_version='2023-06-01')


def credentials(cfg, env_files=()):
    for path in [*env_files, Path(__file__).with_name('.env')]:
        load_env_file(path)
    key = os.environ.get(cfg['api_key_env'], '').strip()
    if not key:
        raise ValueError('missing report credential environment variable: ' + cfg['api_key_env'])
    # Register custom variable names with the existing exact-value redaction.
    os.environ['ARENA_REPORT_API_KEY'] = key
    return key


def call_messages(prompt, *, cfg, api_key):
    body = json.dumps(dict(model=cfg['model'], max_tokens=cfg['max_tokens'],
                           messages=[dict(role='user', content=prompt)]), ensure_ascii=False).encode('utf-8')
    for attempt in range(cfg['max_retries'] + 1):
        request = urllib.request.Request(cfg['endpoint'], data=body, headers={
            'Content-Type': 'application/json', 'x-api-key': api_key,
            'anthropic-version': cfg['anthropic_version']})
        try:
            with urllib.request.urlopen(request, timeout=cfg['timeout']) as response:
                payload = json.loads(response.read().decode('utf-8'))
            if payload.get('type') == 'error':
                raise ValueError('report service returned an error')
            if payload.get('stop_reason') != 'end_turn':
                if payload.get('stop_reason') == 'max_tokens':
                    raise ValueError('report response reached max_tokens')
                raise ValueError('report response did not finish normally')
            content = ''.join(block['text'] for block in payload.get('content', [])
                              if block.get('type') == 'text' and isinstance(block.get('text'), str))
            if not content.strip():
                raise ValueError('report service returned no text')
            return dict(content=content, usage=payload.get('usage'))
        except urllib.error.HTTPError as exc:
            status = exc.code
            exc.close()
            if status not in (408, 409, 429) and status < 500:
                raise ValueError(f'report HTTP status {status}') from None
            if attempt == cfg['max_retries']:
                raise ValueError(f'report HTTP status {status} after retries') from None
        except (urllib.error.URLError, TimeoutError, OSError):
            if attempt == cfg['max_retries']:
                raise ValueError('report request failed after retries') from None
        except ValueError as exc:
            if str(exc) in {'report service returned an error', 'report response reached max_tokens',
                            'report response did not finish normally', 'report service returned no text'}:
                raise
            raise ValueError('report service returned invalid or incomplete content') from None
        except (TypeError, KeyError):
            raise ValueError('report service returned invalid or incomplete content') from None
        time.sleep(min(2 ** attempt, 30))


def _bind_writer_cache(cache, cfg):
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    identity = dict(model=cfg['model'], api_type='anthropic_messages',
                    endpoint_sha256=digest(cfg['endpoint'].encode()), max_tokens=cfg['max_tokens'],
                    anthropic_version=cfg['anthropic_version'])
    identity_path = cache / 'writer.json'
    if identity_path.exists():
        if json.loads(identity_path.read_text(encoding='utf-8')) != identity:
            raise ValueError('report writer settings changed; use a new analysis cache')
    elif (cache / 'analyses.jsonl').exists():
        raise ValueError('report cache lacks writer provenance; use a new analysis cache')
    else:
        atomic_text(identity_path, dumps(identity) + '\n')
    return identity


def write_category_analysis(data, jobs, cache, cfg, make_job, *, run=False, workers=2,
                            max_chars=180000, env_files=(), judge=None, summary_max_tokens=16384):
    cache = Path(cache)
    identity = _bind_writer_cache(cache, cfg)
    supplied_judge = judge
    if run and judge is None:
        api_key = credentials(cfg, env_files)
        judge = lambda prompt: call_messages(prompt, cfg=cfg, api_key=api_key)

    def resolve(items, stage_workers, stage_cache=cache, stage_cfg=cfg, stage_judge=judge):
        attempts = 0
        results = {}
        for _ in range(2 if run else 1):
            results, count = run_analysis_jobs(items, stage_cache, stage_cfg, run=run, workers=stage_workers,
                                               judge=stage_judge, retry_feedback=RETRY_FEEDBACK)
            attempts += count
            if len(results) == len(items):
                break
        return results, attempts

    print(f"Report cases: {len(jobs)}; writer: {cfg['model']}", flush=True)
    results, attempts = resolve(jobs, workers)
    for case in data['cases']:
        result = results.get(case['id'])
        if result is None:
            continue
        case.update(title=result['title'], analysis='\n\n'.join(c['text'] for c in result['claims']),
                    boundary=result['boundary'], analysis_evidence=result['claims'])
        for letter, side in zip(('focus', 'opponent'), case['sides']):
            side['quotes'] = list(dict.fromkeys(ref['quote'] for claim in result['claims']
                                 for ref in claim['evidence'] if ref['id'].startswith(letter + ':turn:')
                                 and ref['id'].endswith(':assistant')))[:2]
    summary_done = False
    cases_done = len(results) == len(jobs)
    track_done = 'dimensions' not in data
    track_attempts = 0
    if not track_done:
        data['track_analysis'] = dict(status='pending', model=cfg['model'], api_type='anthropic_messages',
                                     text='', evidence=[], new_analysis_jobs=0,
                                     endpoint_sha256=identity['endpoint_sha256'])
        if cases_done:
            track_cache = cache.parent / 'track_analysis_cache'
            _bind_writer_cache(track_cache, cfg)
            track_job = track_analysis_job(data, max_chars)
            atomic_text(track_cache / 'track_plan.json', dumps(dict(model=cfg['model'], jobs=[track_job])) + '\n')
            print('Report track analysis: ready', flush=True)
            track_results, track_attempts = resolve([track_job], 1, track_cache)
            attempts += track_attempts
            if 'track' in track_results:
                data['track_analysis'].update(status='complete', **track_results['track'])
                track_done = True
            data['track_analysis'].update(new_analysis_jobs=track_attempts,
                                          prompt_sha256=track_job['prompt_sha256'])
    if cases_done and track_done:
        summary = make_job('summary', 'summary', summary_evidence(data),
                           dict(focus_model=data['focus_model']), max_chars)
        print('Report synthesis: ready', flush=True)
        summary_cache, summary_cfg, summary_judge = cache, cfg, judge
        if 'dimensions' in data:
            if summary_max_tokens < 1:
                raise ValueError('summary max_tokens must be positive')
            summary_cache = cache.parent / 'summary_analysis_cache'
            summary_cfg = dict(cfg, max_tokens=summary_max_tokens)
            _bind_writer_cache(summary_cache, summary_cfg)
            if run and supplied_judge is None:
                summary_judge = lambda prompt: call_messages(prompt, cfg=summary_cfg, api_key=api_key)
        atomic_text(summary_cache / 'summary_plan.json', dumps(dict(model=summary_cfg['model'], jobs=[summary])) + '\n')
        summary_results, count = resolve([summary], 1, summary_cache, summary_cfg, summary_judge)
        attempts += count
        if 'summary' in summary_results:
            answer = summary_results['summary']
            for key, claim in answer['sections'].items():
                data['editorial'][key] += '\n\n' + claim['text']
            data['editorial']['conclusions'] = [dict(title=c['title'], body=c['text'], source=c['source'])
                                                for c in answer['conclusions']]
            if 'dimension_summary' in answer:
                data['editorial']['dimension_summary'] = answer['dimension_summary']['text']
            data['editorial_evidence'] = answer
            summary_done = True
    data['analysis_generation'] = dict(mode='llm_evidence_analysis', model=cfg['model'],
        api_type='anthropic_messages', status='complete' if summary_done else 'pending',
        case_results=len(results), cases=len(jobs), summary_complete=summary_done, new_analysis_jobs=attempts,
        track_complete=track_done, track_analysis_jobs=track_attempts,
        summary_max_tokens=summary_max_tokens if 'dimensions' in data else cfg['max_tokens'],
        endpoint_sha256=identity['endpoint_sha256'],
        note='Report interpretation only; rankings, outcomes and metric labels unchanged. '
             'Literal quote validation does not establish semantic correctness.')
    return summary_done
