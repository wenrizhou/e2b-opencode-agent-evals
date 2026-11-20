#!/usr/bin/env python3
"""Offline first-300s diagnostics and a battle pool bound to those exact runs.

Never calls models, sandboxes or judges. Original runs/battles remain read-only.
"""
from __future__ import annotations
import argparse
from collections import Counter
from fractions import Fraction
import hashlib
import json
from pathlib import Path
import re
from statistics import median

from build_leaderboard import atomic_text, build_report, export_report, load_config, load_pool, normalized_row

METRICS = [
    ('turn_timeout', '轮次执行超时率', '最终以 TurnTimeoutError 结束；不是所有工具等待都属于此类。'),
    ('context_limit', '输入长度超限率', '模型服务明确拒绝过长输入；可能受端点限制与本地上下文配置影响。'),
    ('collection_timeout', '工作区／产物采集超时率', '轮后工作区采集或最终产物下载阶段的 ReadTimeout；不等于模型没有回复。'),
    ('other_error', '其他运行错误率', '其余导致整次运行失败的异常；不把已恢复的中间工具错误计入。'),
]
RUN_NAME = re.compile(r'^(?P<task>.+)__(?P<stamp>\d{8}_\d{6})(?:__retry(?P<retry>\d+))?\.(?:trajectory|failure)\.json$')


def classify(record):
    if record.get('run_status') == 'completed':
        return None
    error = record.get('error') or {}
    kind, message = error.get('type'), error.get('message', '')
    if kind == 'TurnTimeoutError':
        return 'turn_timeout'
    if re.search(r'Input length.*exceeds.*(?:maximum|allowed).*length', message, re.I | re.S):
        return 'context_limit'
    stage = record.get('stage', '')
    if kind == 'ReadTimeout' and (stage.endswith('_workspace_scan') or stage == 'download_artifacts'):
        return 'collection_timeout'
    return 'other_error'


def select_runs(directory, tasks):
    """Select first-run records, including published ``gen_trajectories`` bundles.

    External batches produced by ``gen_trajectories.py`` publish a flattened
    copy in ``<model>/*.trajectory.json`` but keep the authoritative run log
    and snapshots under ``<model>/../.generation/attempts/<model>/``.  When
    that attempts tree is present, read the source records there so the log,
    snapshot and trajectory provenance stay together.  Older batches without
    an attempts tree continue to use the top-level sibling-log layout.
    """
    candidates = {}
    audit = {'unverified_budget': [], 'ignored_budget': [], 'inputs': []}
    directory = Path(directory)
    attempts_root = None
    if (directory / ".generation" / "attempts").is_dir():
        # The caller may point at the model's published directory or directly
        # at its attempts directory.  Both forms are useful for external
        # trajectory admission and remain read-only.
        attempts_root = directory / ".generation" / "attempts"
    elif (directory.parent / ".generation" / "attempts" / directory.name).is_dir():
        attempts_root = directory.parent / ".generation" / "attempts" / directory.name
    elif (directory / "attempts").is_dir():
        attempts_root = directory / "attempts"

    if attempts_root is not None:
        model_root = attempts_root
        if model_root.name != directory.name and (model_root / directory.name).is_dir():
            model_root = model_root / directory.name
        paths = []
        for task_id in sorted(tasks):
            task_root = model_root / task_id
            for attempt in sorted(task_root.iterdir()) if task_root.is_dir() else []:
                if not attempt.is_dir():
                    continue
                paths.extend(attempt.glob("*.trajectory.json"))
                paths.extend(attempt.glob("*.failure.json"))
    else:
        paths = directory.glob('*.json')

    for path in sorted(paths):
        match = RUN_NAME.fullmatch(path.name)
        if not match or match['task'] not in tasks:
            continue
        blob = path.read_bytes()
        record = json.loads(blob)
        if record.get('task', {}).get('task_id') != match['task']:
            raise ValueError(f'task ID mismatch: {path}')
        if record.get('run_status') not in {'completed', 'failed', 'redaction_failed'}:
            raise ValueError(f'nonterminal or unknown run status: {path}')
        # record.log_path can be stale; derive the log from this exact run filename.
        log = path.with_name(re.sub(r'\.(trajectory|failure)\.json$', '.run.log', path.name))
        log_blob = log.read_bytes() if log.exists() else b''
        budgets = set(re.findall(rb'turn_wait_s=(\d+)', log_blob))
        if len(budgets) != 1:
            audit['unverified_budget'].append(path.name)
            continue
        budget = int(next(iter(budgets)))
        attempt = int(match['retry'] or 0)
        if (attempt == 0 and budget != 300) or (attempt > 0 and budget != 600):
            audit['ignored_budget'].append(path.name)
            continue
        item = dict(file=path.name, path=str(path.resolve()), stamp=match['stamp'],
                    attempt=attempt, budget=budget, status=record['run_status'],
                    category=classify(record), stage=record.get('stage', ''),
                    error_type=(record.get('error') or {}).get('type'),
                    sha256=hashlib.sha256(blob).hexdigest(), log_sha256=hashlib.sha256(log_blob).hexdigest())
        candidates.setdefault(match['task'], []).append(item)
        audit['inputs'].append(item)
    selected, retries = {}, {}
    for task, runs in candidates.items():
        initials = sorted((r for r in runs if r['attempt'] == 0), key=lambda r: (r['stamp'], r['file']))
        if not initials:
            continue
        first = selected[task] = initials[0]
        boundary = initials[1]['stamp'] if len(initials) > 1 else '99999999_999999'
        followups = sorted((r for r in runs if r['attempt'] > 0 and first['stamp'] <= r['stamp'] < boundary),
                           key=lambda r: (r['stamp'], r['attempt']))
        if first['category'] == 'turn_timeout' and followups:
            retries[task] = followups[0]
    return selected, retries, audit


def summarize(selected, retries, tasks):
    result = dict(schema_version='agent_arena_diagnostics.v1',
                  metric_definitions=[dict(key=k, label=l, help=h) for k,l,h in METRICS],
                  task_count=len(tasks), models={}, medians={})
    ratios = {key:{} for key,_,_ in METRICS}
    for model, runs in selected.items():
        runs = {t:r for t,r in runs.items() if t in tasks}
        counts = Counter(r['category'] for r in runs.values())
        n = len(runs)
        metrics = {}
        for key,_,_ in METRICS:
            value = Fraction(counts[key], n) if n else None
            ratios[key][model] = value
            metrics[key] = dict(count=counts[key], denominator=n, rate=float(value) if value is not None else None)
        followups = {t:r for t,r in retries.get(model, {}).items()
                     if t in runs and runs[t]['category'] == 'turn_timeout'}
        recovered = sum(r['status'] == 'completed' for r in followups.values())
        evidence = [dict(task=t, file=r['file'], status=r['status'], category=r['category'],
                         stage=r.get('stage',''), error_type=r.get('error_type')) for t,r in sorted(runs.items())
                    if r['category'] is not None]
        recovery_cases = [dict(task=t, first_file=runs[t]['file'], retry_file=r['file'],
                               status=r['status'], category=r['category']) for t,r in sorted(followups.items())]
        result['models'][model] = dict(n=n, expected=len(tasks), missing=len(tasks)-n,
            missing_tasks=sorted(tasks-set(runs)), completed=counts[None], failed=n-counts[None], metrics=metrics,
            evidence=evidence, recovery=dict(eligible=counts['turn_timeout'], attempted=len(followups),
                completed=recovered, failed=len(followups)-recovered,
                not_retried=counts['turn_timeout']-len(followups),
                rate=recovered/len(followups) if followups else None, cases=recovery_cases))
    for key,_,_ in METRICS:
        values = [r for r in ratios[key].values() if r is not None]
        ref = median(values) if values else None
        result['medians'][key] = float(ref) if ref is not None else None
        for model, value in ratios[key].items():
            metric = result['models'][model]['metrics'][key]
            metric.update(rank=1+sum(x < value for x in values) if value is not None else None,
                          participants=len(values), tied=values.count(value)>1 if value is not None else False,
                          median=float(ref) if ref is not None else None,
                          delta=float(value-ref) if value is not None else None,
                          relation=('lower' if value<ref else 'higher' if value>ref else 'equal') if value is not None else None)
    return result


def rebuild_battles(rows, selected, tasks):
    """Retain scheduled pairs only. Reuse a judge verdict only for identical run files."""
    output, events = [], []
    for row in rows:
        task = row['task_id']
        a, b = (selected.get(row['model_'+s], {}).get(task) for s in ('a','b'))
        reason = None
        if task not in tasks:
            reason = 'excluded_task'
        elif not a or not b:
            reason = 'missing_run'
        elif any(r['status'] != 'completed' and r['category'] != 'turn_timeout' for r in (a,b)):
            reason = 'non_timeout_failure'
        elif a['status'] == b['status'] == 'completed':
            if row['decided_by'] != 'judge' or any(row.get('run_choice', {}).get(s, {}).get('file') != r['file'] for s,r in [('a',a),('b',b)]):
                reason = 'needs_judge'
        if reason:
            events.append(dict(uid=row['uid'], task=task, reason=reason))
            continue
        new = dict(row)
        changed = any(row.get('run_choice',{}).get(s,{}).get('file') != r['file'] for s,r in [('a',a),('b',b)])
        if a['status'] != 'completed' or b['status'] != 'completed':
            new['outcome'] = ('A和B都不好' if a['status'] != 'completed' and b['status'] != 'completed'
                              else 'A比B好' if a['status'] == 'completed' else 'B比A好')
            new['decided_by'] = 'failure_routing'
            # Do not carry a retry's judge prose as evidence for the first run.
            for key in ['reason','judge_raw','judge_usage','render_meta','prompt_chars']:
                new.pop(key, None)
            new['routing'] = {'mode':'auto','reason':'first-300s timeout routing'}
        new['run_choice'] = {'a':a, 'b':b}
        output.append(new)
        events.append(dict(uid=row['uid'], task=task, reason='rerouted' if changed else 'retained'))
    return output, dict(counts=dict(Counter(e['reason'] for e in events)), events=events)


def read_exact_archives(pool, paths):
    wanted = {r['uid']:r for r in pool.records}
    found = {}
    for path in paths:
        for line in Path(path).read_text().splitlines():
            if not line.strip(): continue
            row = json.loads(line)
            if row.get('uid') in wanted and normalized_row(row) == wanted[row['uid']]:
                if row['uid'] in found and row.get('run_choice') != found[row['uid']].get('run_choice'):
                    raise ValueError(f'conflicting run provenance: {row["uid"]}')
                found[row['uid']] = row
    missing = set(wanted)-set(found)
    if missing:
        raise ValueError(f'missing exact full battle provenance: {len(missing)}')
    return [found[r['uid']] for r in pool.records]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--spec', type=Path, required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args(argv)
    spec = json.loads(args.spec.read_text())
    base = args.spec.resolve().parent
    resolve = lambda p: (base / p).resolve()
    out = args.out.resolve()
    # Require a fresh output directory: originals and previous reports are immutable inputs.
    if out.exists() and any(out.iterdir()):
        raise ValueError('output directory must be new or empty')
    excluded = spec.get('excluded_tasks', {})
    task_path = resolve(spec['tasks'])
    tasks = {json.loads(s)['task_id'] for s in task_path.read_text().splitlines() if s.strip()}-set(excluded)
    selected, retries, audit = {}, {}, {}
    for model, directory in spec['model_dirs'].items():
        selected[model], retries[model], audit[model] = select_runs(resolve(directory), tasks)
    diagnostics = summarize(selected, retries, tasks)
    old_paths = [resolve(p) for p in spec['battles']]
    pool = load_pool(old_paths)
    if set(diagnostics['models']) != {r[k] for r in pool.records for k in ('model_a','model_b')}:
        raise ValueError('diagnostics and leaderboard model rosters differ')
    archives = [resolve(p) for p in spec['full_archives']]
    rows = read_exact_archives(pool, archives)
    rebuilt, battle_audit = rebuild_battles(rows, selected, tasks)
    diagnostics.update(policy=dict(main_budget_seconds=300, retry_budget_seconds=600,
        selection='first_300s', excluded_tasks=excluded, flagged_tasks=spec.get('flagged_tasks',{}),
        batches={m:resolve(p).parent.name for m,p in spec['model_dirs'].items()},
        source_directories={m:str(resolve(p)) for m,p in spec['model_dirs'].items()},
        notes=spec.get('notes',[])), battle_audit=battle_audit['counts'])
    out.mkdir(parents=True, exist_ok=True)
    battle_path = out/'battles.jsonl'
    atomic_text(battle_path, ''.join(json.dumps(r, ensure_ascii=False)+'\n' for r in rebuilt))
    new_pool = load_pool([battle_path])
    report = build_report(new_pool, load_config(resolve(spec['scoring_config'])))
    diagnostics['battle_pool_sha256'] = report['metadata']['battle_pool_sha256']
    report['metadata']['run_policy'] = diagnostics['policy']
    export_report(report, out/'leaderboard')
    atomic_text(out/'diagnostics.json', json.dumps(diagnostics, ensure_ascii=False, indent=2)+'\n')
    inputs = [args.spec.resolve(), task_path, *old_paths, *archives]
    manifest = dict(schema_version='agent_arena_run_selection.v1', selected=selected, retries=retries,
                    audit=audit, battle_audit=battle_audit,
                    sources=[dict(path=str(p),sha256=hashlib.sha256(p.read_bytes()).hexdigest()) for p in inputs])
    atomic_text(out/'run_manifest.json', json.dumps(manifest, ensure_ascii=False, indent=2)+'\n')
    from export_html import attach_diagnostics, build_data, render_html
    data = build_data(report, [battle_path], version=out.name, label='首次 300 秒 · 排除 050 · 重试单列')
    attach_diagnostics(data, diagnostics)
    report_path = out/'leaderboard/leaderboard.json'
    data['leaderboard_source'] = dict(path=str(report_path),sha256=hashlib.sha256(report_path.read_bytes()).hexdigest())
    atomic_text(out/'leaderboard/leaderboard.html', render_html(data))
    print(json.dumps(dict(out=str(out), battles=len(rebuilt), audit=battle_audit['counts'],
                         models={m:dict(n=d['n'],failed=d['failed'],recovery=d['recovery']['completed'])
                                 for m,d in diagnostics['models'].items()}),ensure_ascii=False,indent=2))
    return 0

if __name__ == '__main__':
    raise SystemExit(main())
