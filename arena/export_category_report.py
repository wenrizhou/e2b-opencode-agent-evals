#!/usr/bin/env python3
"""Prepare or write a report with one distinct battle per observed loss category."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import sys

from build_leaderboard import atomic_text, load_pool
import export_model_report as report
from model_report_automation import case_evidence, numeric_editorial
from postprocess_leaderboard import digest, dumps, safe


def analysis_job(key, kind, evidence, context, max_chars):
    # Keep templates frozen by an active admission run separate from this report.
    path = Path(__file__).parent / 'prompts' / 'zh' / f'model_report_{kind}_v1.md'
    prompt = path.read_text(encoding='utf-8') + '\n\n' + dumps(safe(dict(context=context, evidence=evidence)))
    if len(prompt) > max_chars:
        raise ValueError(f'report analysis evidence exceeds max_input_chars for {key}; no silent truncation')
    return dict(id=key, kind=kind, prompt=prompt, prompt_sha256=digest(prompt.encode()), evidence=evidence)


def select_category_cases(entries, focus, labels):
    """Find a maximum category/battle matching; stable IDs resolve choices."""
    candidates = {category: [] for category in labels}
    battles = {}
    for battle in entries:
        if (focus not in (battle['model_a'], battle['model_b'])
                or battle['outcome'] not in ('win', 'loss')
                or battle['decided_by'] != 'judge' or not battle.get('reason_valid')):
            continue
        loser = focus if battle['outcome'] == 'loss' else battle['opponent']
        if battle.get('loser') != loser:
            raise ValueError('category case has the wrong loser')
        mentions = battle['categories']
        for mention in mentions:
            if mention['category'] not in labels:
                raise ValueError('category case uses an unknown category')
            if not mention.get('quote') or mention['quote'] not in battle['reason']:
                raise ValueError('category case quote is not verbatim')
        uid = battle['uid']
        if uid in battles:
            if battles[uid] != battle:
                raise ValueError('conflicting category battle records')
            continue
        battles[uid] = battle
        for category in {mention['category'] for mention in mentions}:
            candidates[category].append(uid)
    for values in candidates.values():
        values.sort()

    assigned = {}

    def assign(category, visited):
        # Reassign earlier choices so a multi-label battle cannot block a rare label.
        for uid in candidates[category]:
            if uid in visited:
                continue
            visited.add(uid)
            if uid not in assigned or assign(assigned[uid], visited):
                assigned[uid] = category
                return True
        return False

    order = {category: idx for idx, category in enumerate(labels)}
    for category in sorted(labels, key=lambda key: (len(candidates[key]), order[key])):
        assign(category, set())
    by_category = {category: uid for uid, category in assigned.items()}
    selected = []
    for category, name in labels.items():
        if category not in by_category:
            continue
        uid = by_category[category]
        battle = battles[uid]
        evidence = dict(category=category, name=name, loser=battle['loser'],
                        loser_is_focus=battle['loser'] == focus,
                        mentions=[m for m in battle['categories'] if m['category'] == category])
        selected.append(dict(id=f'category-{category}-{uid}', battle_uid=uid,
                             target_category=category, theme=name, category_evidence=evidence,
                             title=name + '：案例分析待生成', quotes={},
                             analysis='等待基于双方轨迹的分类案例分析。',
                             boundary='按已有败因标签选择，案例不用于估计总体问题发生率。',
                             selection=dict(category=category, candidate_count=len(candidates[category]))))
    available = [key for key in labels if candidates[key]]
    missing = [key for key in labels if not candidates[key]]
    conflicts = [key for key in available if key not in by_category]
    audit = dict(method='distinct_battle_per_category_v1', requested=len(labels),
                 available_categories=available, covered_categories=[key for key in labels if key in by_category],
                 absent_categories=missing, unmatched_categories=conflicts,
                 selected=len(selected), candidates=len(battles),
                 candidate_counts={key: len(value) for key, value in candidates.items()},
                 assignments={case['target_category']: case['battle_uid'] for case in selected},
                 outcomes=dict(Counter(battles[case['battle_uid']]['outcome'] for case in selected)),
                 policy='Maximum category/battle matching; no battle reuse; repeated tasks allowed. '
                        'No outcome, behavior-theme or opponent balancing; stable UID tie-break.')
    return selected, audit


def admission_spec(directory):
    directory = directory.resolve()
    board = report.read_json(directory / 'leaderboard/leaderboard.json')
    post_path = directory / 'postprocess_spec.json'
    post = report.read_json(post_path)
    policy = board['metadata']['run_policy']
    return dict(focus_model=policy['incremental_model'], mark_as_new=policy.get('mark_as_new', True),
                version=directory.name, label=directory.name, new_model_demo=False,
                tasks=str((post_path.parent / post['tasks']).resolve()),
                battles=[str(directory / 'battles.jsonl')],
                full_archives=[str(directory / 'battles.jsonl')],
                **{key: str(directory / path) for key, path in dict(
                    leaderboard='leaderboard/leaderboard.json', diagnostics='diagnostics.json',
                    behavior_metrics='metrics/behavior_metrics.json', run_manifest='run_manifest.json').items()})


def output_paths(destination):
    return [destination, destination.with_suffix('.json'), destination.with_suffix('.sources.json'),
            destination.parent / 'category_report_spec.json', destination.parent / 'category_case_plan.json']


def prepare_category_report(spec, destination, *, analysis_model, max_chars=180000, source_spec=None,
                            classification_path=None, taxonomy_path=None):
    """Reuse verified report inputs; write a separate derived spec and case plan."""
    destination = Path(destination).resolve()
    input_paths = {Path(spec[key]).resolve() for key in
                   ('leaderboard', 'diagnostics', 'behavior_metrics', 'run_manifest', 'tasks')}
    input_paths.update(Path(path).resolve() for key in ('battles', 'full_archives') for path in spec.get(key, []))
    input_paths.update(Path(spec[key]).resolve() for key in ('behavior_plan', 'behavior_judgments') if spec.get(key))
    if source_spec is not None:
        input_paths.add(Path(source_spec).resolve())
    if classification_path is not None:
        input_paths.add(Path(classification_path).resolve())
        input_paths.add(Path(taxonomy_path or Path(classification_path).with_name('taxonomy.json')).resolve())
    paths = output_paths(destination)
    if len(set(paths)) != len(paths) or set(paths) & input_paths:
        raise ValueError('category report output must not overwrite an input')
    metrics = report.read_json(spec['behavior_metrics'])
    for model in metrics['models'].values():
        if any(value['pending'] for value in model['metrics'].values()) or model['loss_reasons']['status'] != 'complete':
            raise ValueError('category report requires completed metric and reason results')
    manifest = report.read_json(spec['run_manifest'])
    input_paths.update(Path(run['path']).resolve() for runs in manifest['selected'].values() for run in runs.values())
    input_paths.update(Path(path).resolve() for path in metrics['provenance']['inputs'])
    if set(paths) & input_paths:
        raise ValueError('category report output must not overwrite an input')
    pool = load_pool([Path(path) for path in spec['battles']])
    by_uid = {battle['uid']: battle for battle in pool.records}
    reasons = report.reason_index(metrics, by_uid, manifest['selected'])
    focus = spec['focus_model']
    entries = []
    for battle in pool.records:
        if focus not in (battle['model_a'], battle['model_b']):
            continue
        reason = reasons.get(battle['uid'], {})
        entries.append(dict(battle, outcome=report.outcome_for(battle, focus),
                            opponent=battle['model_b'] if battle['model_a'] == focus else battle['model_a'],
                            reason=reason.get('original_reason', ''), loser=reason.get('loser'),
                            reason_valid=reason.get('result', {}).get('valid', False),
                            categories=reason.get('result', {}).get('mentions', [])))
    cases, selection = select_category_cases(entries, focus, metrics['category_labels'])
    definitions = {item['id']: item for item in metrics.get('reason_taxonomy', {}).get('categories', [])}
    tasks = {task['task_id']: task for task in report.rows(spec['tasks'])}
    for case in cases:
        category = case['target_category']
        if category in definitions:
            case['category_evidence'].update({key: definitions[category][key] for key in ('definition', 'exclude')})
        task_id = by_uid[case['battle_uid']]['task_id']
        case['turns'] = [turn['idx'] for turn in tasks[task_id]['turns']]
    derived = dict(spec, cases=cases, editorial={})
    derived_path = destination.parent / 'category_report_spec.json'
    destination.parent.mkdir(parents=True, exist_ok=True)
    atomic_text(derived_path, dumps(safe(derived)) + '\n')
    data = report.build_model_report(derived_path)
    data['cases'] = [report.case_data(case, by_uid[case['battle_uid']], focus, manifest, metrics,
                                     reasons[case['battle_uid']]['original_reason'], all_tools=True) for case in cases]
    data['case_selection'] = selection
    data['editorial'] = numeric_editorial(data)
    if classification_path is not None:
        from export_html import attach_dimensions
        attach_dimensions(data, [Path(p) for p in spec['battles']], tasks_path=Path(spec['tasks']),
                          classification_path=Path(classification_path), taxonomy_path=taxonomy_path)
    subject = "新模型" if spec.get('mark_as_new', True) else "本模型"
    policy = f"在{subject}参与的有效对战中，按败因逐类选择 {len(cases)} 个不同对战案例；同一对战不复用，允许任务重复。"
    policy += '不要求胜负或对手均衡，三个行为指标不参与类别覆盖。案例不用于估计总体问题发生率。'
    for key, title in (('absent_categories', '无有效候选的类别'), ('unmatched_categories', '无法分配独立对战的类别')):
        if selection[key]:
            policy += title + '：' + '、'.join(metrics['category_labels'][category] for category in selection[key]) + '。'
    data['editorial']['case_policy'] = policy
    jobs = []
    for case in data['cases']:
        evidence = case_evidence(case) + [dict(id='category', type='existing_reason_classification',
                                             text=dumps(case['category_evidence']))]
        job = analysis_job(case['id'], 'case', evidence,
                           dict(focus_model=focus, opponent=case['opponent'], task_id=case['task_id'],
                                original_sides=case['original_sides'], outcome=case['outcome'],
                                selected_theme=case['theme'], target_category=case['target_category']), max_chars)
        instruction = ('请围绕 category 证据中分配的败因类别进行分析，明确指出败方的实际模型名称。'
                       '针对与该类别相关的用户要求，比较双方轨迹。'
                       '区分已有分类结论与轨迹摘录能够直接证明的事实。'
                       '如果败方是对手，不得将该缺陷归于本次重点分析的模型。\n\n')
        job['prompt'] = instruction + job['prompt']
        if len(job['prompt']) > max_chars:
            raise ValueError('category analysis exceeds max_input_chars; no silent truncation')
        job['prompt_sha256'] = digest(job['prompt'].encode())
        jobs.append(job)
    data['analysis_generation'] = dict(mode='llm_evidence_analysis', model=analysis_model, status='pending',
                                       case_results=0, cases=len(cases), summary_complete=False, new_analysis_jobs=0,
                                       note='Offline category selection and evidence plan only; no model called.')
    for path in (Path(__file__), Path(__file__).with_name('category_report_writer.py'),
                 Path(__file__).with_name('model_report_automation.py'),
                 Path(__file__).with_name('model_report_template.html'),
                 *(Path(__file__).parent / 'prompts' / 'zh' / f'model_report_{kind}_v1.md'
                   for kind in ('case', 'summary'))):
        data['report_sources'].append(dict(path=str(path.resolve()), sha256=report.sha(path)))
    if classification_path is not None:
        for path in (Path(classification_path), Path(taxonomy_path or Path(classification_path).with_name('taxonomy.json')),
                     Path(__file__).with_name('dimension_leaderboard.py'),
                     Path(__file__).with_name('dimension_section.html'),
                     Path(__file__).with_name('track_report_analysis.py'),
                     Path(__file__).parent / 'prompts' / 'zh' / 'model_report_track_v1.md'):
            data['report_sources'].append(dict(path=str(path.resolve()), sha256=report.sha(path)))
    if source_spec is not None:
        data['report_sources'].append(dict(path=str(Path(source_spec).resolve()), sha256=report.sha(Path(source_spec))))
    atomic_text(destination.parent / 'category_case_plan.json',
                dumps(safe(dict(model=analysis_model, jobs=jobs, track_required=classification_path is not None))) + '\n')
    return safe(data)


def seed_analysis_cache(source, destination):
    """Copy only immutable cached attempts and writer identity into a new report."""
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if source == destination:
        raise ValueError('reuse cache must be outside the new report cache')
    files = [source / name for name in ('writer.json', 'analyses.jsonl')]
    payloads = [(path, path.read_text(encoding='utf-8')) for path in files]
    for path, content in payloads:
        if path.name == 'writer.json' and (destination / path.name).exists():
            if json.loads(content) != report.read_json(destination / path.name):
                raise ValueError('reused writer identity does not match destination cache')
    destination.mkdir(parents=True, exist_ok=True)
    for path, content in payloads:
        if not (destination / path.name).exists():
            atomic_text(destination / path.name, content)
    return [dict(path=str(path), sha256=report.sha(path)) for path in files]


def render_category_report(data):
    html = report.render_report(data)
    return (html.replace('典型题目：把差距落实到具体一轮', '分类案例：按败因比较双方表现')
            .replace('${D.cases.length} 题 ·', '${D.cases.length} 个对战案例 ·')
            .replace('案例由已有标签和行为证据自动选取', '案例按已有败因分类匹配不同对战')
            .replace('七类标签 · 一场可涉及多类', f"{len(data['behavior_metrics']['category_labels'])} 类标签 · 一场可涉及多类"))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument('--spec', type=Path, help='existing focused-report spec')
    source.add_argument('--admission-out', type=Path, help='completed admission leaderboard/metrics output')
    parser.add_argument('--out', type=Path, required=True, help='independent report HTML')
    parser.add_argument('--run-analysis', action='store_true',
                        help='call Opus for missing cases, optional track analysis, and synthesis')
    parser.add_argument('--analysis-model', default='claude-opus-5-5')
    parser.add_argument('--analysis-url', default='https://llm-center.modelbest.co/v1/messages')
    parser.add_argument('--api-key-env', default='ARENA_JUDGE_API_KEY')
    parser.add_argument('--env-file', action='append', type=Path, default=[])
    parser.add_argument('--workers', type=int, default=2)
    parser.add_argument('--max-tokens', type=int, default=8192)
    parser.add_argument('--summary-max-tokens', type=int, default=16384,
                        help='output budget for synthesis with track statistics; separate cache identity')
    parser.add_argument('--timeout', type=float, default=600)
    parser.add_argument('--max-retries', type=int, default=2)
    parser.add_argument('--max-input-chars', type=int, default=180000)
    parser.add_argument('--classification-tasks', type=Path, help='classified task catalog for dimension rankings')
    parser.add_argument('--classification-taxonomy', type=Path, help='defaults to adjacent taxonomy.json')
    parser.add_argument('--reuse-analysis-cache', type=Path, help='read-only source of existing case/synthesis results')
    args = parser.parse_args(argv)
    try:
        from category_report_writer import writer_config, write_category_analysis
        cfg = writer_config(args.analysis_model, args.analysis_url, args.api_key_env,
                            max_tokens=args.max_tokens, timeout=args.timeout, max_retries=args.max_retries)
        if args.workers < 1:
            raise ValueError('workers must be positive')
        if args.summary_max_tokens < 1:
            raise ValueError('summary max_tokens must be positive')
        if args.classification_taxonomy and not args.classification_tasks:
            raise ValueError('dimension options require --classification-tasks')
        if args.spec:
            spec = report.read_json(args.spec)
            for key in ('leaderboard', 'diagnostics', 'behavior_metrics', 'run_manifest', 'tasks',
                        'behavior_plan', 'behavior_judgments'):
                if key in spec:
                    spec[key] = str((args.spec.resolve().parent / spec[key]).resolve())
            for key in ('battles', 'full_archives'):
                if key in spec:
                    spec[key] = [str((args.spec.resolve().parent / path).resolve()) for path in spec[key]]
        else:
            if args.out.resolve().is_relative_to(args.admission_out.resolve()):
                raise ValueError('use a report output outside the admission directory')
            spec = admission_spec(args.admission_out)
        data = prepare_category_report(spec, args.out, analysis_model=args.analysis_model,
                                       max_chars=args.max_input_chars, source_spec=args.spec,
                                       classification_path=args.classification_tasks,
                                       taxonomy_path=args.classification_taxonomy)
        cache = args.out.parent / 'analysis_cache'
        if args.reuse_analysis_cache:
            data['report_sources'].extend(seed_analysis_cache(args.reuse_analysis_cache, cache))
        jobs = report.read_json(args.out.parent / 'category_case_plan.json')['jobs']
        write_category_analysis(data, jobs, cache, cfg, analysis_job,
                                run=args.run_analysis, workers=args.workers, max_chars=args.max_input_chars,
                                env_files=args.env_file, summary_max_tokens=args.summary_max_tokens)
        atomic_text(args.out, render_category_report(data))
        atomic_text(args.out.with_suffix('.json'), json.dumps(data, ensure_ascii=False, indent=2) + '\n')
        atomic_text(args.out.with_suffix('.sources.json'), dumps(data['source_audit']) + '\n')
        complete = data['analysis_generation']['status'] == 'complete'
        print(dumps(dict(status='complete' if complete else 'pending', selected=len(data['cases']),
                         selection=data['case_selection'], analysis=data['analysis_generation'],
                         output=str(args.out.resolve()))))
        return 0 if complete else 3
    except (ValueError, OSError, KeyError, TypeError) as exc:
        print('category report error: ' + safe(str(exc)), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
