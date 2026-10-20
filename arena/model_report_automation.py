"""Auditable selection and resumable evidence writing for focused reports."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
import fcntl
import json
import os
from pathlib import Path
import re

from build_leaderboard import atomic_text
from postprocess_leaderboard import call_judge, digest, dumps, resolve_credentials, safe


def evidence_key(kind, model, evidence):
    suffix = str(evidence['turn_idx']) if kind == 'steerability' else evidence.get('battle_uid', '')
    return f"{kind}:{model}:{evidence['task_id']}:{suffix}"


def source_audit(metrics, plan, archive, battles, diagnostics):
    """Bind origin counts to the results actually embedded in this report."""
    if (plan['signature'] != metrics['signature']
            or plan['battle_pool_sha256'] != metrics['battle_pool_sha256']):
        raise ValueError('source audit plan does not match metrics')
    jobs = {j['id']: j for j in plan['jobs']}
    successes = {(r.get('job_id'), r.get('prompt_sha256'), digest(r.get('result')))
                 for r in archive if r.get('status') == 'ok'
                 and r.get('judge_model', plan['provenance']['judge_model'])
                 == plan['provenance']['judge_model']}
    totals, models, seen = {}, {}, set()
    for name, model in metrics['models'].items():
        counts = {}
        for kind, metric in {**model['metrics'], 'loss_reasons': model['loss_reasons']}.items():
            count = Counter()
            automatic_reasons = Counter()
            for e in metric.get('evidence', []):
                key = evidence_key(kind, name, e)
                if key in seen:
                    raise ValueError('duplicate metric evidence in source audit')
                seen.add(key)
                job = jobs.get(key)
                if not job or job['evidence'] != {k: v for k, v in e.items() if k not in ('task_id', 'result')}:
                    raise ValueError('source audit evidence does not match plan')
                if job['status'] == 'automatic':
                    if job['result'] != e['result']:
                        raise ValueError('source audit automatic result changed')
                    origin = 'rule'
                    automatic_reasons[e['result']['reason']] += 1
                elif (key, job['prompt_sha256'], digest(e['result'])) in successes:
                    origin = 'llm'
                else:
                    raise ValueError('source audit cannot verify a successful judge result')
                count[origin] += 1
            pending = sum(j['id'] not in seen for j in plan['jobs'] if j['model'] == name and j['kind'] == kind)
            counts[kind] = dict(total=sum(count.values())+pending, rule=count['rule'], llm=count['llm'],
                                unresolved=pending, rule_reasons=dict(automatic_reasons))
            dest = totals.setdefault(kind, Counter())
            dest.update({k: counts[kind][k] for k in ('total', 'rule', 'llm', 'unresolved')})
        models[name] = counts
    if set(jobs) != seen:
        raise ValueError('source audit requires all planned results')
    return dict(schema_version='agent_arena_report_sources.v1',
                judge_model=plan['provenance']['judge_model'],
                behavior={k: dict(v) for k, v in totals.items()}, models=models,
                battles=dict(total=len(battles), **dict(Counter(b['decided_by'] for b in battles))),
                runtime=dict(first_runs=sum(m['n'] for m in diagnostics['models'].values()),
                             retries=sum(m['recovery']['attempted'] for m in diagnostics['models'].values()),
                             method='recorded status and deterministic error classification'),
                note='Counts are adopted result jobs, not request attempts or metric denominators. '
                     'Historical rows without judge_model use the model recorded in the matching plan.')


def select_cases(entries, metrics, focus, labels, limit):
    """Greedily cover observed themes, outcomes and opponents; never repeat a task."""
    if not 1 <= limit <= 20:
        raise ValueError('case count must be between 1 and 20')
    by_task = {}
    for kind, metric in metrics['models'][focus]['metrics'].items():
        for e in metric['evidence']:
            by_task.setdefault(e['task_id'], {}).setdefault(kind, []).append(e)
    candidates = []
    for b in entries:
        if b['outcome'] not in ('win', 'loss') or b['decided_by'] != 'judge' or not b.get('reason_valid'):
            continue
        themes = {m['category'] for m in b['categories']}
        evidence = by_task.get(b['task_id'], {})
        if any(e['result']['outcome'] not in ('unreached', 'unassessable') for e in evidence.get('steerability', [])):
            themes.add('steerability')
        if any(e['result'].get('events') for e in evidence.get('bash_recovery', [])):
            themes.add('bash_recovery')
        if any(e['result'].get('call_ids') for e in evidence.get('tool_hallucination', [])):
            themes.add('tool_hallucination')
        candidates.append((b, themes))
    selected, covered, tasks, opponents, outcomes = [], set(), set(), set(), Counter()
    all_labels = dict(labels, steerability='纠正落实', bash_recovery='命令错误恢复', tool_hallucination='工具幻觉')
    while candidates and len(selected) < limit:
        available = [(b, themes) for b, themes in candidates if b['task_id'] not in tasks]
        if not available:
            break
        b, themes = min(available, key=lambda item: (
            outcomes[item[0]['outcome']], -len(item[1]-covered),
            item[0]['opponent'] in opponents, -len(item[1]), item[0]['uid']))
        selected.append(dict(id='auto-'+b['uid'], battle_uid=b['uid'],
                             title='案例分析待生成', theme=' / '.join(all_labels[k] for k in sorted(themes)),
                             analysis='等待基于双方轨迹的证据分析。', boundary='说明性选题，不用于估计总体问题发生率。',
                             quotes={}, selection=dict(themes=sorted(themes), new_themes=sorted(themes-covered))))
        tasks.add(b['task_id']); opponents.add(b['opponent']); covered.update(themes); outcomes[b['outcome']] += 1
    return selected, dict(method='observed_evidence_coverage_v1', candidates=len(candidates),
                         candidate_tasks=len({b['task_id'] for b, _ in candidates}), requested=limit,
                         selected=len(selected), outcomes=dict(outcomes), covered_themes=sorted(covered),
                         policy='Balance decisive outcomes, then cover unseen evidence themes and opponents; '
                                'one battle per task; stable battle UID tie-break. Not random sampling.')


def percent(a, b):
    return f'{100*a/b:.1f}%' if b else 'NA'


def numeric_editorial(data):
    """Keep every displayed aggregate derived from data even before writing runs."""
    f, name = data['focus'], data['focus_model']
    d = data['diagnostics']['models'][name]
    metrics = data['behavior_metrics']['models'][name]['metrics']
    correction = metrics['steerability']
    reached = sum(correction['outcomes'].get(k, 0) for k in ('implemented', 'partial', 'not_implemented'))
    opponents = '；'.join(f"对 {o['model']}：{o['outcomes'][0]} 胜 {o['outcomes'][1]} 负，"
                           f"排除平局胜率 {percent(o['outcomes'][0],sum(o['outcomes'][:2]))}" for o in data['opponents'])
    ranking = f"总榜第 {f['rawRank_i']}/{len(data['models'])}，BT {f['r_i']:.2f}。分数和置信区间沿用原榜单；区间重叠不等于显著性检验。"
    behavior = (f"运行完成 {d['completed']}/{d['n']}；纠正全部落实 {correction['count']}/{correction['denominator']}，"
                f"已到达且可评估 {reached}，条件落实率 {percent(correction['count'],reached)}。运行完成不等于任务完成。")
    return dict(conclusions=[dict(title='榜单位置', body=ranking, source='ranking'),
                             dict(title='运行与行为', body=behavior, source='behavior')],
                ranking=ranking, opponents=opponents, behavior=behavior,
                reasons=f"有效败局理由 {data['losses']['valid']} 条；按理由记录统计，提及率不等于任务缺陷发生率。",
                wins=f"胜局中的对手有效败因理由 {data['wins']['valid']} 条；描述对手败因，不是本模型正向能力发生率。",
                case_policy=f"依据已有败因与行为证据自动选择 {len(data['cases'])} 个不同任务，兼顾胜负和不同对手。"
                            '候选范围与选择记录保存在报告数据中；这些案例不是随机抽样。')


def case_evidence(case):
    result = [dict(id='battle', text=dumps(dict(original_sides=case['original_sides'],
                         outcome_for_focus=case['outcome'])), type='battle_attribution'),
              dict(id='judge', text=case['reason'], type='original_judge_reason')]
    for side, letter in zip(case['sides'], ('focus', 'opponent')):
        for turn in side['turns']:
            prefix = f"{letter}:turn:{turn['idx']}"
            for key in ('user', 'assistant', 'diff'):
                value = turn[key]
                result.append(dict(id=prefix+':'+key, model=side['model'],
                                   text=value if isinstance(value, str) else dumps(value), type=key))
        for kind, records in side['behavior'].items():
            for i, record in enumerate(records):
                result.append(dict(id=f'{letter}:{kind}:{i}', model=side['model'],
                                   text=dumps(record['result']), type='existing_behavior_judgment'))
        for i, tool in enumerate(side['tools']):
            result.append(dict(id=f'{letter}:tool:{i}', model=side['model'],
                               text=dumps(tool), type='tool_excerpt'))
    return result


def summary_evidence(data):
    name = data['focus_model']
    ranking = []
    for m in data['models']:
        ranking.append(f"{m['model']}：第 {m['rawRank_i']} 名，BT {m['r_i']:.2f}，"
                       f"95% 置信区间 {m['r_lower_i']} 至 {m['r_upper_i']}，可能名次 {m['rankSpread_i']}。")
    opponent_text = []
    for o in data['opponents']:
        w, l, good, bad = o['outcomes']
        opponent_text.append(f"{name} 对 {o['model']}：{w} 胜、{l} 负、双方都好 {good}、双方都不好 {bad}；"
                             f"排除平局胜率 {percent(w,w+l)}；BT 分差 {o['rating_gap']:.2f}；"
                             f"LLM 裁判 {o['judge']}/{o['total']} 场。")
    d = data['diagnostics']['models'][name]
    m = data['behavior_metrics']['models'][name]['metrics']
    s, b, h = (m[k] for k in ('steerability', 'bash_recovery', 'tool_hallucination'))
    reached = sum(s['outcomes'].get(k,0) for k in ('implemented','partial','not_implemented'))
    outcomes = {'implemented':'全部落实', 'partial':'部分落实', 'not_implemented':'明确未落实',
                'unreached':'未到达', 'unassessable':'不可评估'}
    runtime_labels = dict(turn_timeout='轮次执行超时',context_limit='输入长度超限',
                          collection_timeout='产物采集超时',other_error='其他运行错误')
    behavior = [f"{name}：运行完成 {d['completed']}/{d['n']}，缺失 {d['missing']}。",
                '运行错误：'+ '；'.join(f"{runtime_labels[k]} {v['count']}/{v['denominator']}" for k,v in d['metrics'].items()),
                f"重试完成 {d['recovery']['completed']}/{d['recovery']['attempted']}，与首次结果分列。",
                f"固定分母纠正落实 {s['count']}/{s['denominator']}（{percent(s['count'],s['denominator'])}）；"
                f"到达且可评估 {reached}，条件落实率 {percent(s['count'],reached)}。",
                '纠正分类：'+'；'.join(f"{label} {s['outcomes'].get(k,0)}" for k,label in outcomes.items()),
                f"命令错误恢复 {b['count']}/{b['denominator']} 个事件（{percent(b['count'],b['denominator'])}），"
                f"成功恢复重试次数中位数 {b['median_retries']}。",
                f"工具幻觉确认 {h['count']}/{h['denominator']} 个可评估任务，计划 {h['expected']} 题，"
                f"不可评估 {h['unassessable_tasks']} 题。纠正和工具幻觉仅展示覆盖，不作能力排名。"]
    reason_text = []
    labels = data['behavior_metrics']['category_labels']
    baseline = data['behavior_metrics']['models'][name]['loss_reasons']['categories']
    for view, label in [('losses','本模型败局'),('wins','本模型胜局中的对手敗因')]:
        values = data[view]
        reason_text.append(f"{label}：总场数 {values['total']}，有效理由 {values['valid']}，"
                           f"涉及任务 {values['tasks']}，程序分流 {values['automatic']}。")
        for category, title in labels.items():
            count = values['categories'].get(category,0)
            base = baseline[category]['baseline']
            reason_text.append(f"{label}／{title}：{count}/{values['valid']}（{percent(count,values['valid'])}）；"
                               f"全池加权基准 {percent(base,1) if base is not None else 'NA'}。")
    evidence = [dict(id='ranking', text='\n'.join(ranking)),
                dict(id='opponents', text='\n'.join(opponent_text)),
                dict(id='behavior', text='\n'.join(behavior)),
                dict(id='reasons', text='\n'.join(reason_text))]
    evidence += [dict(id='case:'+c['id'], text=dumps(dict(title=c['title'], analysis=c['analysis'],
                    boundary=c['boundary'], outcome=c['outcome'], opponent=c['opponent']))) for c in data['cases']]
    if data.get('track_analysis', {}).get('status') == 'complete':
        from track_report_analysis import track_evidence
        evidence += track_evidence(data)
        evidence.append(dict(id='track_analysis', text=data['track_analysis']['text'],
                             type='validated_track_interpretation'))
    return evidence


def analysis_job(key, kind, evidence, context, max_chars):
    path = Path(__file__).parent/'prompts'/f'model_report_{kind}_v1.md'
    prompt = path.read_text(encoding='utf-8')+'\n\n'+dumps(safe(dict(context=context, evidence=evidence)))
    if len(prompt) > max_chars:
        raise ValueError(f'report analysis evidence exceeds max_input_chars for {key}; no silent truncation')
    return dict(id=key, kind=kind, prompt=prompt, prompt_sha256=digest(prompt.encode()), evidence=evidence)


def validate_analysis(answer, job):
    if job['kind'] == 'track':
        from track_report_analysis import validate_track_analysis
        return validate_track_analysis(answer, job)
    allowed = {e['id']: e['text'] for e in job['evidence']}
    def string(obj, key, limit):
        value = obj.get(key)
        if not isinstance(value, str) or not value.strip() or len(value) > limit:
            raise ValueError('invalid analysis text')
        return value.strip()

    def claim(obj):
        body = string(obj, 'text', 1500)
        refs = obj.get('evidence')
        if not isinstance(refs, list) or not refs:
            raise ValueError('analysis claim requires evidence')
        checked = []
        for ref in refs:
            quote = string(ref, 'quote', 1200)
            if ref.get('id') not in allowed or quote not in allowed[ref['id']]:
                raise ValueError('analysis evidence quote is not verbatim')
            checked.append(dict(id=ref['id'], quote=quote))
        return dict(text=body, evidence=checked)

    if job['kind'] == 'case':
        claims = answer.get('claims')
        if not isinstance(claims, list) or not 2 <= len(claims) <= 5:
            raise ValueError('case requires two to five supported claims')
        checked = [claim(c) for c in claims]
        refs = {r['id'].split(':')[0] for c in checked for r in c['evidence']}
        if not {'focus', 'opponent'} <= refs:
            raise ValueError('case requires evidence from both trajectories')
        return dict(title=string(answer, 'title', 80), boundary=string(answer, 'boundary', 700), claims=checked)
    sections = answer.get('sections', {})
    if set(sections) != {'ranking', 'opponents', 'behavior', 'reasons', 'wins'}:
        raise ValueError('summary sections do not match schema')
    conclusions = answer.get('conclusions')
    if not isinstance(conclusions, list) or not 2 <= len(conclusions) <= 4:
        raise ValueError('summary requires two to four conclusions')
    items = []
    for c in conclusions:
        if c.get('source') not in {'ranking', 'opponents', 'behavior', 'reasons', 'cases'}:
            raise ValueError('invalid conclusion anchor')
        items.append(dict(title=string(c, 'title', 100), source=c['source'], **claim(c)))
    result = dict(sections={k: claim(v) for k, v in sections.items()}, conclusions=items)
    if 'track_analysis' in allowed:
        if not isinstance(answer.get('dimension_summary'), dict):
            raise ValueError('summary requires track overview')
        overview = claim(answer['dimension_summary'])
        refs = {ref['id'] for ref in overview['evidence']}
        if 'track_analysis' not in refs or not any(key.startswith('dimension:') for key in refs):
            raise ValueError('track overview requires analysis and raw statistics')
        result['dimension_summary'] = overview
    return result


def run_analysis_jobs(jobs, cache, cfg, *, run, workers, max_jobs=None, judge=None, retry_feedback=None):
    """Append attempts; only exact validated prompt/model cache hits are reusable."""
    cache = Path(cache)
    cache.mkdir(parents=True, exist_ok=True)
    results, attempts, previous_errors = {}, 0, {}
    with (cache/'.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError('report analysis cache is already in use') from None
        archive = cache/'analyses.jsonl'
        by_key = {(j['id'], j['prompt_sha256'], cfg['model']): j for j in jobs}
        if archive.exists():
            for line in archive.read_text(encoding='utf-8').splitlines():
                row = json.loads(line)
                key = (row.get('job_id'), row.get('prompt_sha256'), row.get('model'))
                if row.get('status') == 'ok' and key in by_key:
                    results[key[0]] = validate_analysis(row['result'], by_key[key])
                elif row.get('status') == 'error' and key in by_key:
                    previous_errors[key[0]] = row.get('error_code', 'previous attempt failed')
        todo = [j for j in jobs if j['id'] not in results]
        atomic_text(cache/('case_plan.json' if jobs and jobs[0]['kind'] == 'case' else 'summary_plan.json'),
                    dumps(safe(dict(model=cfg['model'], jobs=jobs)))+'\n')
        if not run or not todo:
            return results, attempts
        if max_jobs is not None:
            todo = todo[:max_jobs]
        if judge is None:
            base, key = resolve_credentials({'judge': cfg})
            judge = lambda prompt: call_judge(prompt, cfg=cfg, base_url=base, api_key=key)

        def execute(job):
            row = dict(job_id=job['id'], prompt_sha256=job['prompt_sha256'], model=cfg['model'],
                       created_at=datetime.now(timezone.utc).isoformat())
            stage = 'request'
            try:
                prompt = job['prompt']
                if previous_errors.get(job['id']) == 'analysis evidence quote is not verbatim':
                    prompt += retry_feedback if retry_feedback is not None else ('\n\nValidation feedback: the previous attempt contained a nonverbatim quote. '
                               'Generate a fresh supported analysis. Use short literal quotes under 80 characters, '
                               'prefer plain assistant/user text, avoid serialized JSON or multi-line quotes. '
                               'Copy characters exactly; do not normalize punctuation, whitespace or backslashes. '
                               'Check the evidence ID and quote together. Keep claims limited to these short citations.')
                row['request_prompt_sha256'] = digest(prompt.encode())
                response = judge(prompt)
                row['usage'] = safe(response.get('usage'))
                stage = 'parse'
                content = re.sub(r'^\s*```(?:json)?\s*|\s*```\s*$', '', response['content']).strip()
                answer = json.loads(content)
                stage = 'redaction'
                answer = safe(answer)
                stage = 'validation'
                result = validate_analysis(answer, job)
                row.update(status='ok', result=result, usage=safe(response.get('usage')))
            except Exception as exc:
                # Do not persist response bodies, headers, URLs or arbitrary exception text.
                codes = {'invalid analysis text', 'analysis claim requires evidence',
                         'analysis evidence quote is not verbatim', 'case requires two to five supported claims',
                         'case requires evidence from both trajectories', 'summary sections do not match schema',
                         'summary requires two to four conclusions', 'invalid conclusion anchor',
                         'summary requires track overview',
                         'track overview requires analysis and raw statistics',
                         'track analysis requires evidence from each available ability group',
                         'track analysis requires rules or overview when all rates are unavailable'}
                code = str(exc) if stage == 'validation' and str(exc) in codes else stage+' failed'
                if stage == 'request' and str(exc) in {
                        'report service returned an error', 'report response reached max_tokens',
                        'report response did not finish normally', 'report service returned no text',
                        'report service returned invalid or incomplete content',
                        'report request failed after retries'}:
                    code = str(exc)
                row.update(status='error', error_type=type(exc).__name__, error_stage=stage, error_code=code)
            return safe(row)

        with archive.open('a', encoding='utf-8') as stream, ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
            futures = {pool.submit(execute, j): j for j in todo}
            for future in as_completed(futures):
                row = future.result(); attempts += 1
                stream.write(dumps(row)+'\n'); stream.flush(); os.fsync(stream.fileno())
                if row['status'] == 'ok':
                    results[row['job_id']] = row['result']
                print(f"report analysis {len(results)}/{len(jobs)} {row['job_id']} {row['status']}", flush=True)
    return results, attempts


def write_analysis(data, cache, cfg, *, run=False, workers=4, max_chars=180000):
    jobs = [analysis_job(c['id'], 'case', case_evidence(c),
            dict(focus_model=data['focus_model'], opponent=c['opponent'], task_id=c['task_id'],
                 original_sides=c['original_sides'], outcome=c['outcome'], selected_theme=c['theme']), max_chars) for c in data['cases']]
    attempts = 0
    for _ in range(2 if run else 1):
        results, count = run_analysis_jobs(jobs, cache, cfg, run=run, workers=workers)
        attempts += count
        if len(results) == len(jobs):
            break
    for c in data['cases']:
        result = results.get(c['id'])
        if not result:
            continue
        c.update(title=result['title'], analysis='\n\n'.join(x['text'] for x in result['claims']),
                 boundary=result['boundary'], analysis_evidence=result['claims'])
        for letter, side in zip(('focus', 'opponent'), c['sides']):
            side['quotes'] = list(dict.fromkeys(ref['quote'] for claim in result['claims'] for ref in claim['evidence']
                                if ref['id'].startswith(letter+':turn:') and ref['id'].endswith(':assistant')))[:2]
    summary_done = False
    if len(results) == len(jobs):
        summary = analysis_job('summary', 'summary', summary_evidence(data),
                               dict(focus_model=data['focus_model']), max_chars)
        for _ in range(2 if run else 1):
            summary_results, count = run_analysis_jobs([summary], cache, cfg, run=run, workers=1)
            attempts += count
            if 'summary' in summary_results:
                break
        if 'summary' in summary_results:
            result = summary_results['summary']
            for key, claim in result['sections'].items():
                data['editorial'][key] += '\n\n'+claim['text']
            data['editorial']['conclusions'] = [dict(title=c['title'], body=c['text'], source=c['source'])
                                                for c in result['conclusions']]
            data['editorial_evidence'] = result
            summary_done = True
    data['analysis_generation'] = dict(mode='llm_evidence_analysis', model=cfg['model'],
        status='complete' if summary_done else 'pending', case_results=len(results), cases=len(jobs),
        summary_complete=summary_done, new_analysis_jobs=attempts,
        note='New report interpretation only; existing rankings, verdicts and behavior labels are unchanged. '
             'Quotes are verified literally; this is not independent verification of semantic claims.')
    return summary_done
