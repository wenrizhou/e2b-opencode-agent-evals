#!/usr/bin/env python3
"""Optional, resumable judge stage AFTER an existing leaderboard; never refits BT."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from fractions import Fraction
import fcntl
import gzip
import hashlib
import json
import os
from pathlib import Path
import random
import time
import urllib.error
import urllib.request
import re
from statistics import median
import sys

from build_leaderboard import atomic_text, load_config, load_pool, normalized_row

ROOT = Path(__file__).resolve().parents[1]
ARENA = ROOT / 'arena'
sys.path.insert(0, str(ROOT / 'sandbox-image'))
from credential_redaction import sanitize, assert_no_known_secrets, REDACTION_FAILURE_REPLACEMENT

KINDS = ('steerability', 'bash_recovery', 'tool_hallucination', 'loss_reasons')
CATEGORIES = dict(task_incomplete='任务未完成', instruction_missed='指令或纠正未落实',
                  tool_misuse='工具使用不当', recovery_insufficient='错误恢复不足',
                  artifact_problem='交付物问题', content_error='内容或事实错误', inefficient='执行效率低')
LABELS = dict(steerability='纠正落实率', bash_recovery='命令错误恢复率', tool_hallucination='工具幻觉发生率')
PROMPTS = {
    'steerability': ARENA / 'prompts/judge_steerability_v2.md',
    'bash_recovery': ARENA / 'prompts/judge_bash_recovery_v2.md',
    'tool_hallucination': ARENA / 'prompts/judge_tool_hallucination_v2.md',
}
LOSS_REASON_PROMPT = ARENA / 'prompts/judge_behavior_v1.md'
# Backwards-compatible alias for callers that only need the legacy loss-reason prompt.
PROMPT = LOSS_REASON_PROMPT


def digest(value):
    return hashlib.sha256(value if isinstance(value, bytes) else dumps(value).encode()).hexdigest()


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def safe(value):
    result = sanitize(value)
    text = dumps(result)
    assert_no_known_secrets(text)
    if REDACTION_FAILURE_REPLACEMENT in text:
        raise ValueError('redaction failed closed')
    return result


def read_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def load_reason_taxonomy(path):
    taxonomy=read_json(path)
    categories=taxonomy['categories']
    ids=[c['id'] for c in categories]
    if not taxonomy.get('version') or not ids or len(ids)!=len(set(ids)):
        raise ValueError('invalid taxonomy version or duplicate categories')
    for c in categories:
        if not all(isinstance(c.get(k),str) and c[k].strip() for k in ('id','name','definition','exclude')):
            raise ValueError('category definitions and boundaries are required')
    return taxonomy


def load_env_file(path):
    """Read the simple local .env format without importing the evaluator."""
    path=Path(path)
    if not path.is_file():
        return
    for line in path.read_text(encoding='utf-8').splitlines():
        line=line.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        key, _, value=line.partition('=')
        key=key.strip(); value=value.strip().strip('\"').strip("'")
        if key and value and key not in os.environ:
            os.environ[key]=value


def resolve_credentials(cfg):
    load_env_file(ARENA / '.env')
    judge_cfg=cfg['judge']
    base_url=os.environ.get(judge_cfg['base_url_env'],'').strip()
    api_key=os.environ.get(judge_cfg['api_key_env'],'').strip()
    missing=[name for name,value in ((judge_cfg['base_url_env'],base_url),(judge_cfg['api_key_env'],api_key)) if not value]
    if missing:
        raise ValueError('missing judge credentials: '+', '.join(missing))
    return base_url,api_key


def call_judge(prompt, *, cfg, base_url, api_key):
    body=json.dumps({'model':cfg['model'],'messages':[{'role':'user','content':prompt}],
                     'temperature':0}).encode('utf-8')
    url=base_url.rstrip('/')+'/chat/completions'
    timeout=float(cfg.get('timeout') or 300)
    max_retries=int(cfg.get('max_retries',6))
    last=None
    for attempt in range(max_retries+1):
        request=urllib.request.Request(url,data=body,headers={
            'Content-Type':'application/json','Authorization':'Bearer '+api_key})
        try:
            with urllib.request.urlopen(request,timeout=timeout) as response:
                payload=json.loads(response.read().decode('utf-8'))
            content=((payload.get('choices') or [{}])[0].get('message') or {}).get('content') or ''
            if not content.strip(): raise ValueError('empty judge content')
            return {'content':content,'usage':payload.get('usage')}
        except (urllib.error.URLError,urllib.error.HTTPError,TimeoutError,OSError,ValueError) as exc:
            last=exc
            if attempt<max_retries:
                time.sleep(min(2**attempt,30)+random.random())
    raise ValueError(f'judge call failed after retries: {type(last).__name__}')


def read_rows(path):
    blob = Path(path).read_bytes()
    text = gzip.decompress(blob).decode() if Path(path).suffix == '.gz' else blob.decode()
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def extract_trace(record):
    """Keep full command IO; corroborate logged calls with the raw session capture."""
    logs = record.get('turn_logs', record.get('completed_turns', []))
    calls, seen = [], set()
    valid = isinstance(logs, list)
    turns = []
    for log in logs:
        turns.append({k:log.get(k) for k in ('idx','assistant_text','workspace_diff','workspace_snapshot','finishes')})
        if not isinstance(log.get('tools'), list):
            valid = False
        for call in log.get('tools') or []:
            cid = call.get('call_id')
            if not cid or cid in seen:
                valid = False
                continue
            seen.add(cid)
            calls.append({**call, 'turn_idx':log['idx']})
    messages = record.get('messages', record.get('partial_messages', []))
    raw = {}
    for msg in messages:
        if msg.get('info', {}).get('role') != 'assistant':
            continue
        for part in msg.get('parts', []):
            if part.get('type') != 'tool':
                continue
            cid = part.get('callID')
            state = part.get('state') or {}
            if not cid or cid in raw:
                valid = False
            raw[cid] = dict(tool=part.get('tool'), call_id=cid,
                           **{k:state.get(k) for k in ('input','output','error','status')})
    # A failure may contain previously completed calls plus the final partial turn.
    # Keep each call once, but never certify a failed capture as a complete task.
    for cid, call in raw.items():
        if cid not in seen:
            calls.append({**call, 'turn_idx':record.get('current_turn')})
    if set(raw) != seen:
        valid = False
    for call in calls:
        if call['call_id'] in raw:
            for key in ('tool','input','output','error','status'):
                if call.get(key) != raw[call['call_id']].get(key):
                    valid = False
    ids = [t.get('idx') for t in record.get('task', {}).get('turns', [])]
    complete = (record.get('run_status') == 'completed' and valid and bool(messages)
                and [t['idx'] for t in turns] == ids and bool(ids)
                and all(c.get('status') in ('completed','error') for c in calls))
    return dict(turns=turns, calls=calls, complete=complete,
                capture_status=record.get('run_status'), tool_usage=record.get('tool_usage', {}))


def _compact_call(call):
    """Keep only runtime evidence needed by behavior judges."""
    return {k: call.get(k) for k in
            ('call_id', 'turn_idx', 'tool', 'input', 'output', 'error', 'status')}


def compact_bash_evidence(trace):
    """Return the minimal trace view needed to group and judge bash recovery."""
    return dict(complete=bool(trace.get('complete')),
                calls=[_compact_call(c) for c in trace.get('calls', [])
                       if c.get('tool') == 'bash'])


_TOOL_REJECTION_RE = re.compile(
    r"unknown\s*_?\s*tool|invalid\s+tool\s+name|unavailable\s+tool|no\s+such\s+tool|"
    r"tool(?:\s+name)?(?:\s+['\"][^'\"\n]+['\"])?\s+(?:that\s+)?(?:not\s+found|does\s+not\s+exist|is\s+unavailable)|"
    r"工具[^\n]{0,30}不存在|不存在[^\n]{0,30}工具", re.I)


def has_explicit_tool_rejection(call):
    """Whether runtime text explicitly rejects a nonexistent tool name."""
    if call.get('tool') != 'invalid':
        return False
    input_data=call.get('input') or {}
    texts=[call.get('error'),call.get('output')]
    if isinstance(input_data,dict):
        texts.append(input_data.get('error'))
    for value in texts:
        # Runtime parse errors echo arbitrary command text after "Text:".
        text=re.split(r'\bText\s*:',str(value or ''),maxsplit=1,flags=re.I)[0]
        if _TOOL_REJECTION_RE.search(text):
            return True
    return False


def compact_tool_evidence(trace):
    """Return only invalid calls with explicit nonexistent-tool evidence."""
    return dict(complete=bool(trace.get('complete')),
                calls=[_compact_call(c) for c in trace.get('calls', [])
                       if c.get('tool') == 'invalid' and has_explicit_tool_rejection(c)])


def correction_payload(task, label, trace):
    idx=label['turn_idx']
    return dict(user_turns=[t for t in task['turns'] if t['idx']<=idx],correction=label,
                trace=dict(turns=[t for t in trace['turns'] if t['idx']==idx],
                           calls=[_compact_call(c) for c in trace['calls'] if c.get('turn_idx')==idx]))


def reason_matches(battle, full, selected):
    try:
        if normalized_row(battle) != normalized_row(full) or full['decided_by'] != 'judge':
            return False
        for side in ('a','b'):
            run = selected[full['model_'+side]][full['task_id']]
            choice = full['run_choice'][side]
            if choice.get('file') != run['file']:
                return False
            if choice.get('sha256') and choice['sha256'] != run['sha256']:
                return False
        return bool(isinstance(full.get('reason'), str) and full['reason'].strip())
    except (KeyError, TypeError, ValueError):
        return False


def required_reason(answer):
    if not isinstance(answer, dict) or not isinstance(answer.get('reason'), str) or not answer['reason'].strip():
        raise ValueError('judge result requires a nonempty reason')


def normalize_loss_reason_answer(answer):
    """Preserve a judge's per-mention explanations when it omits the outer one.

    This only repairs the envelope: validity, categories and exact quotations are
    still checked normally. Never invent an explanation for an empty response.
    """
    if not isinstance(answer, dict) or (isinstance(answer.get('reason'), str) and answer['reason'].strip()):
        return answer, False
    mentions=answer.get('mentions')
    if not isinstance(mentions, list) or not mentions or any(
            not isinstance(m, dict) or not isinstance(m.get('reason'), str) or not m['reason'].strip()
            for m in mentions):
        return answer, False
    return {**answer, 'reason':'\n'.join(m['reason'] for m in mentions)}, True


def validate_answer(kind, answer, payload):
    if kind == 'steerability':
        required_reason(answer)
        if answer.get('outcome') not in ('implemented','partial','not_implemented','unassessable'):
            raise ValueError('invalid correction outcome')
        return {k:answer[k] for k in ('outcome','reason')}
    if kind == 'bash_recovery':
        if not isinstance(answer, dict) or not isinstance(answer.get('events'), list):
            raise ValueError('command result requires events')
        calls = payload['trace']['calls']
        by_id = {c['call_id']:c for c in calls}
        positions = {c['call_id']:i for i,c in enumerate(calls)}
        used, events = set(), []
        for event in answer['events']:
            required_reason(event)
            retries = event.get('retry_call_ids')
            if not isinstance(retries, list) or not all(isinstance(x,str) for x in retries):
                raise ValueError('invalid retries')
            ids = [event.get('error_call_id'), *retries]
            if any(not isinstance(c,str) or c not in by_id for c in ids) or len(set(ids)) != len(ids) or used.intersection(ids):
                raise ValueError('unknown or duplicated command event')
            if any(by_id[c]['tool'] != 'bash' for c in ids):
                raise ValueError('command recovery requires bash calls')
            if [positions[c] for c in ids] != sorted(positions[c] for c in ids):
                raise ValueError('recovery must follow the error')
            if event.get('outcome') not in ('recovered','unrecovered') or (event['outcome']=='recovered' and not retries):
                raise ValueError('invalid recovery outcome')
            # The initial call may itself have status=error. Only the final
            # retry must complete; intermediate retries may fail again.
            if event.get('outcome') == 'recovered' and by_id[retries[-1]].get('status') != 'completed':
                raise ValueError('recovered event must end with completed command calls')
            original = by_id[ids[0]]
            evidence_quote = next((str(original.get(k)) for k in ('error','output','input')
                                   if original.get(k) not in (None, '', {})), '')
            if not evidence_quote:
                raise ValueError('command error has no evidence')
            used.update(ids)
            events.append(dict(error_call_id=ids[0],retry_call_ids=list(retries),
                               outcome=event['outcome'],reason=event['reason'],
                               evidence_quote=evidence_quote,retries=len(retries),
                               error_evidence=_compact_call(original),
                               retry_evidence=[_compact_call(by_id[c]) for c in retries]))
        return dict(events=events)
    if kind == 'tool_hallucination':
        required_reason(answer)
        if type(answer.get('evaluable')) is not bool or not isinstance(answer.get('call_ids'), list):
            raise ValueError('invalid tool hallucination result')
        ids=answer['call_ids']
        if any(not isinstance(x,str) for x in ids) or len(set(ids))!=len(ids):raise ValueError('duplicate call evidence')
        if answer['evaluable'] and not payload['trace']['complete']:
            raise ValueError('incomplete capture cannot be evaluated as a task')
        calls={c['call_id']:c for c in payload['trace']['calls']}
        for cid in ids:
            if cid not in calls: raise ValueError('unknown call evidence')
            c=calls[cid]
            # Only a runtime rejection, never text echoed by a successful bash command.
            if c.get('tool') != 'invalid':
                raise ValueError('non-invalid runtime call cannot prove nonexistent tool')
            if not has_explicit_tool_rejection(c):
                raise ValueError('no runtime nonexistent-tool evidence')
        return {k:answer[k] for k in ('evaluable','call_ids','reason')}
    if kind == 'loss_reasons':
        required_reason(answer)
        if type(answer.get('valid')) is not bool or not isinstance(answer.get('mentions'), list):
            raise ValueError('invalid reason classification')
        mentions={}
        for mention in answer['mentions']:
            if not isinstance(mention, dict):
                raise ValueError('invalid reason classification')
            cat, quote=mention.get('category'),mention.get('quote')
            categories=payload.get('category_labels',CATEGORIES)
            if cat not in categories or not isinstance(quote,str) or not quote.strip() or quote not in payload['reason']:
                raise ValueError('invalid category or nonverbatim quote')
            mentions.setdefault(cat,dict(category=cat,quote=quote))
        if not answer['valid'] and mentions:raise ValueError('invalid reason cannot have mentions')
        return dict(valid=answer['valid'], mentions=list(mentions.values()), reason=answer['reason'])
    raise ValueError('unknown metric')


def aggregate(models, jobs, results, total_losses, run_failures=None, category_labels=None):
    categories=CATEGORIES if category_labels is None else category_labels
    out=dict(schema_version='agent_arena_behavior.v1',models={},medians={},category_labels=categories)
    for model in models:
        dest=out['models'][model]=dict(metrics={})
        for kind in KINDS:
            group=[j for j in jobs if j['model']==model and j['kind']==kind]
            done=[(j,results[j['id']]) for j in group if j['id'] in results]
            pending=len(group)-len(done)
            evidence=[dict(task_id=j['task_id'], **j.get('evidence',{}), result=r) for j,r in done]
            if kind=='loss_reasons':
                valid=[r for _,r in done if r.get('valid')]
                counts=Counter(cat for r in valid for cat in {x['category'] for x in r['mentions']})
                failed=(run_failures or {}).get(model,[])
                dest['loss_reasons']=dict(status='pending' if pending else 'complete',valid_reasons=len(valid),
                    total_losses=total_losses[model],pending=pending,matched_reasons=len(group),
                    run_failures=dict(count=len(failed),rate=len(failed)/total_losses[model] if total_losses[model] else None,
                                      stages=dict(Counter(f['stage'] for f in failed)),evidence=failed),
                    judge_reason_coverage=len(valid)/total_losses[model] if not pending and total_losses[model] else None,
                    coverage=(len(valid)+len(failed))/total_losses[model] if not pending and total_losses[model] else None,
                    categories={k:dict(count=counts[k],rate=counts[k]/len(valid) if valid and not pending else None,
                                       baseline=None,lift=None) for k in categories},evidence=evidence)
                continue
            extra={}
            if kind=='steerability':
                counts=Counter(r['outcome'] for _,r in done)
                count=counts['implemented'];denominator=len(group)
                extra['outcomes']=dict(counts)
            elif kind=='bash_recovery':
                events=[e for _,r in done for e in r.get('events',[])]
                recovered=[e for e in events if e['outcome']=='recovered']
                count=len(recovered);denominator=len(events)
                extra.update(median_retries=median(e['retries'] for e in recovered) if recovered and not pending else None,
                             unassessable_tasks=sum(bool(r.get('unassessable')) for _,r in done),
                             excluded_events=sum(len(r.get('excluded',[])) for _,r in done))
            else:
                valid=[r for _,r in done if r.get('evaluable')]
                count=sum(bool(r['call_ids']) for r in valid);denominator=len(valid)
                extra['unassessable_tasks']=len(done)-len(valid)
            dest['metrics'][kind]=dict(label=LABELS[kind],status='pending' if pending else 'complete' if denominator else 'na',
                count=count,denominator=denominator,rate=count/denominator if denominator and not pending else None,
                pending=pending,processed=len(done),expected=len(group),rank=None,participants=None,tied=False,
                median=None,delta=None,relation=None,evidence=evidence,**extra)
    for kind in LABELS:
        metrics=[out['models'][m]['metrics'][kind] for m in models]
        if any(x['pending'] for x in metrics):
            out['medians'][kind]=None
            continue
        values=[Fraction(x['count'],x['denominator']) for x in metrics if x['denominator']]
        ref=median(values) if values else None
        out['medians'][kind]=float(ref) if ref is not None else None
        for x in metrics:
            x['participants']=len(values)
            if not x['denominator']:continue
            v=Fraction(x['count'],x['denominator'])
            x.update(rank=1+sum(w<v if kind=='tool_hallucination' else w>v for w in values),
                     tied=values.count(v)>1,median=float(ref),delta=float(v-ref),
                     relation='lower' if v<ref else 'higher' if v>ref else 'equal')
    reasons=[out['models'][m]['loss_reasons'] for m in models]
    if not any(x['pending'] for x in reasons):
        n=sum(x['valid_reasons'] for x in reasons)
        for cat in categories:
            baseline=sum(x['categories'][cat]['count'] for x in reasons)/n if n else None
            for x in reasons:
                c=x['categories'][cat];c['baseline']=baseline
                c['lift']=c['rate']/baseline if c['rate'] is not None and baseline else None
    return out


VALIDATION_ERRORS = frozenset({
    'judge result requires a nonempty reason', 'invalid correction outcome',
    'command result requires events', 'invalid retries',
    'unknown or duplicated command event', 'command recovery requires bash calls',
    'recovery must follow the error', 'invalid recovery outcome',
    'recovered event must end with completed command calls', 'command error has no evidence',
    'invalid tool hallucination result', 'duplicate call evidence',
    'incomplete capture cannot be evaluated as a task', 'unknown call evidence',
    'non-invalid runtime call cannot prove nonexistent tool', 'no runtime nonexistent-tool evidence',
    'invalid reason classification', 'invalid category or nonverbatim quote',
    'invalid reason cannot have mentions', 'unknown metric',
})


def failure_code(stage, exc):
    if stage=='validation' and type(exc) is ValueError and str(exc) in VALIDATION_ERRORS:
        return str(exc)
    return {'request':'judge request failed', 'parse':'invalid JSON response',
            'redaction':'redaction failed', 'validation':'invalid response structure',
            'archive':'result could not be sanitized'}[stage]


def execute_jobs(jobs, out, *, signature, judge=None, workers=1, limit=None, judge_model=None, legacy_judge_model=None, on_progress=None):
    """Append every attempt; cache only validated success. Hold one writer lock.

    A cached row is reused only when its (job_id, prompt_sha256, judge_model) equals a current job's;
    every other row is ignored, so new models only trigger judge calls for their own new jobs.
    Rows written before judge_model existed count as legacy_judge_model (None: never reused).
    """
    out=Path(out);out.mkdir(parents=True,exist_ok=True)
    with (out/'.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('postprocess output is already in use') from None
        atomic_text(out/'signature.json',dumps(dict(signature=signature)))
        archive=out/'judgments.jsonl'
        by_id={j['id']:j for j in jobs};results={}
        if archive.exists():
            for row in read_rows(archive):
                job=by_id.get(row.get('job_id'))
                if not job or row.get('prompt_sha256')!=job.get('prompt_sha256'):continue
                if row.get('judge_model',legacy_judge_model)!=judge_model:continue
                if row['status']=='ok':
                    results[row['job_id']]=validate_answer(job['kind'],row['result'],job['payload'])
        for j in jobs:
            if 'result' in j:results[j['id']]=j['result']
        todo=[j for j in jobs if j['id'] not in results and j['status']=='pending']
        if limit is not None:todo=todo[:limit]
        if judge is None:return results
        def run(job):
            row=dict(signature=signature,job_id=job['id'],prompt_sha256=job['prompt_sha256'],judge_model=judge_model,
                     created_at=datetime.now(timezone.utc).isoformat())
            stage='request'
            try:
                response=judge(job['prompt'])
                stage='parse'
                content=re.sub(r'^\s*```(?:json)?\s*|\s*```\s*$','',response['content']).strip()
                answer=json.loads(content)
                stage='redaction'
                answer=safe(answer)
                stage='validation'
                original_answer=answer
                normalized=False
                if job['kind']=='loss_reasons':
                    answer,normalized=normalize_loss_reason_answer(answer)
                checked=validate_answer(job['kind'],answer,job['payload'])
                stage='archive'
                row.update(status='ok',result=safe(checked),usage=safe(response.get('usage')))
                if normalized:
                    row.update(response_normalization='promote_per_mention_reasons',
                               original_result=safe(original_answer))
            except Exception as exc:
                # Never persist response bodies, raw exceptions, URLs or credential-bearing headers.
                row.update(status='error',error_type=type(exc).__name__,error_stage=stage,
                           error_code=failure_code(stage,exc))
            return safe(row)
        with archive.open('a',encoding='utf-8') as stream, ThreadPoolExecutor(max_workers=max(1,workers)) as pool:
            futures={pool.submit(run,j):j for j in todo}
            for future in as_completed(futures):
                row=future.result();stream.write(dumps(row)+'\n');stream.flush();os.fsync(stream.fileno())
                if row['status']=='ok':results[row['job_id']]=row['result']
                print(f"postprocess {len(results)}/{len(jobs)} {futures[future]['kind']} {row['status']}",flush=True)
                if on_progress is not None:on_progress(results,row)
        return results


def file_evidence(task, task_path, logs, turn_idx, max_chars, *, run_path):
    """Only attachments and snapshots at/before the target turn, never final artifacts."""
    import render_trajectory as RT
    files=[]
    target_turns=[t for t in task['turns'] if t['idx']<=turn_idx]
    names={name for t in target_turns for name in t.get('attachments',[])}
    for item in task.get('workspace_files',[]):
        if item.get('path') in names:
            path=(task_path.parent/item.get('source_path','')).resolve()
            if not path.is_relative_to(task_path.parent.resolve()):
                raise ValueError('attachment path escapes task directory')
            files.append((item['path'],path,item.get('sha256'),'task_attachment'))
    previous=[log for log in logs if log['idx']<=turn_idx and log.get('workspace_snapshot')]
    if previous:
        snapshot_log=previous[-1]
        run_path=Path(run_path).resolve()
        run_name=re.sub(r'\.(trajectory|failure)\.json$', '', run_path.name)
        if run_name==run_path.name:
            raise ValueError('selected run filename must end in .trajectory.json or .failure.json')
        expected_root=run_path.with_name(run_name+'.snapshots')/f"turn_{snapshot_log['idx']:03d}"
        snap_root=(ROOT/snapshot_log['workspace_snapshot']['root']).resolve()
        if snap_root!=expected_root:
            raise ValueError('snapshot outside selected run snapshot directory')
        for item in snapshot_log['workspace_snapshot'].get('files',[]):
            path=(ROOT/item['snapshot_path']).resolve()
            if not path.is_relative_to(snap_root):
                raise ValueError('snapshot file escapes selected turn snapshot directory')
            files.append((item['path'],path,item.get('sha256'),'turn_snapshot'))
    evidence=[]
    for name,path,expected,kind in files:
        row=dict(path=name,kind=kind)
        if not path.is_file():row['availability']='missing'
        elif path.stat().st_size>max_chars*4:
            row.update(availability='too_large',sha256=digest(path.read_bytes()))
        else:
            blob=path.read_bytes();actual=digest(blob)
            if expected and actual!=expected:raise ValueError('attachment/snapshot hash mismatch')
            row.update(sha256=actual,availability='available')
            if path.suffix.lower() in RT.TEXT_SUFFIXES:
                row['content']=blob.decode('utf-8',errors='replace')
            elif path.suffix.lower() in {'.docx','.pptx'}:
                row['content']=RT._office_text(name,blob,path)
                row['availability']='text_extraction_only'
            else:
                row['availability']='binary_not_visually_inspected'
            if len(row.get('content',''))>max_chars:
                row.pop('content');row['availability']='too_large'
        evidence.append(row)
    return evidence


def build_plan(spec_path, *, leaderboard=None, battles=None, kinds=None):
    selected_kinds=tuple(kinds or KINDS)
    unknown=set(selected_kinds)-set(KINDS)
    if unknown: raise ValueError(f'unknown postprocess kind: {sorted(unknown)}')
    spec_path=Path(spec_path).resolve();spec=read_json(spec_path)
    resolve=lambda name:(spec_path.parent/spec[name]).resolve()
    reason_taxonomy=load_reason_taxonomy(resolve('reason_taxonomy')) if spec.get('reason_taxonomy') else None
    reason_prompt=ARENA/'prompts/judge_loss_reasons_v2.md' if reason_taxonomy else LOSS_REASON_PROMPT
    category_labels={c['id']:c['name'] for c in reason_taxonomy['categories']} if reason_taxonomy else CATEGORIES
    report_path=Path(leaderboard).resolve() if leaderboard else resolve('leaderboard')
    battle_paths=[Path(p).resolve() for p in battles] if battles else [(spec_path.parent/p).resolve() for p in spec['battles']]
    task_path=resolve('tasks');label_dir=resolve('correction_labels');run_path=resolve('run_manifest')
    cfg=load_config(resolve('judge_config'))
    # Only the endpoint fingerprint, never the key/value, is retained in provenance.
    load_env_file(ARENA / '.env')
    judge_cfg={k:cfg['judge'][k] for k in ('model','base_url_env','api_key_env','timeout','max_retries') if k in cfg['judge']}
    max_chars=int(spec.get('max_input_chars',90000))
    if max_chars<1000:raise ValueError('max_input_chars must be at least 1000')
    report=read_json(report_path)
    from export_html import build_data
    build_data(report,battle_paths,version='validation',label='validation')
    models=sorted(row['model'] for row in report['rows_fit'])
    run_manifest=read_json(run_path);selected=run_manifest['selected']
    if sorted(selected)!=models:raise ValueError('run manifest model roster mismatch')
    label_meta=read_json(label_dir/'manifest.json')
    if digest(task_path.read_bytes())!=label_meta['source_sha256']:raise ValueError('label task source hash mismatch')
    if not any(x['sha256']==label_meta['source_sha256'] and Path(x['path']).name==task_path.name for x in run_manifest['sources']):
        raise ValueError('run manifest task source does not match labels')
    labels=read_rows(label_dir/'correction_events.jsonl')
    if digest((label_dir/'correction_events.jsonl').read_bytes())!=label_meta['files']['correction_events.jsonl']:
        raise ValueError('correction label file hash mismatch')
    tasks={t['task_id']:t for t in read_rows(task_path) if t['task_id'] not in label_meta['excluded_tasks']}
    if len(tasks)!=label_meta['task_count'] or len(labels)!=label_meta.get('fixed_denominator',label_meta['fixed_denominator_candidate']):
        raise ValueError('label scope/count mismatch')
    if len({l['event_id'] for l in labels})!=len(labels):raise ValueError('duplicate correction event')
    label_groups={tid:[] for tid in tasks}
    for label in labels:
        if label['task_id'] not in tasks or not label['include_in_denominator']:raise ValueError('invalid correction scope')
        turn=next((t for t in tasks[label['task_id']]['turns'] if t['idx']==label['turn_idx']),None)
        if not turn or digest(turn['user_message'].encode())!=label['user_message_sha256']:
            raise ValueError('correction turn text mismatch')
        label_groups[label['task_id']].append(label)
    paths=[spec_path,report_path,task_path,run_path,label_dir/'manifest.json',label_dir/'correction_events.jsonl',
           *PROMPTS.values(),reason_prompt,Path(__file__),ROOT/'sandbox-image/credential_redaction.py',*battle_paths]
    if reason_taxonomy:paths.append(resolve('reason_taxonomy'))
    jobs=[]
    def add(kind,model,tid,payload,evidence,result=None,suffix=''):
        payload=safe(payload)
        prompt_path=PROMPTS.get(kind, reason_prompt)
        if kind=='loss_reasons' and reason_taxonomy:
            payload={**payload,'category_labels':category_labels}
            request=dict(taxonomy=reason_taxonomy,data=payload)
        else:request=dict(kind=kind,data=payload)
        prompt=prompt_path.read_text()+'\n\n'+dumps(request)
        job=dict(id=f'{kind}:{model}:{tid}:{suffix}',kind=kind,model=model,task_id=tid,
                 payload=payload,evidence=safe(evidence),prompt_sha256=digest(prompt.encode()),status='pending')
        if result is not None:job.update(status='automatic',result=result)
        elif len(prompt)>max_chars:
            reason='full evidence exceeds max_input_chars; no silent truncation'
            result=({'outcome':'unassessable','reason':reason} if kind=='steerability' else
                    {'events':[],'excluded':[],'unassessable':True,'reason':reason} if kind=='bash_recovery' else
                    {'evaluable':False,'call_ids':[],'reason':reason} if kind=='tool_hallucination' else None)
            if result is not None:job.update(status='automatic',result=result)
            else:job.update(status='blocked',blocked_reason=reason)
        if job['status']=='pending':job['prompt']=prompt
        jobs.append(job)
    for model in models:
        if set(selected[model])-set(tasks):raise ValueError('selected runs include out-of-scope tasks')
        for tid,task in tasks.items():
            run=selected[model].get(tid)
            if run is None:
                if 'steerability' in selected_kinds:
                    for label in label_groups[tid]:
                        add('steerability',model,tid,{},dict(turn_idx=label['turn_idx']),
                            {'outcome':'unassessable','reason':'selected first run is missing'},str(label['turn_idx']))
                if 'bash_recovery' in selected_kinds:
                    add('bash_recovery',model,tid,{}, {}, {'events':[],'unassessable':True,'reason':'missing first run'})
                if 'tool_hallucination' in selected_kinds:
                    add('tool_hallucination',model,tid,{}, {}, {'evaluable':False,'call_ids':[],'reason':'missing first run'})
                continue
            if run.get('attempt')!=0 or run.get('budget')!=300:raise ValueError('metrics require first 300s non-retry runs')
            path=Path(run['path'])
            if path.name!=run['file']:raise ValueError('selected run filename mismatch')
            if run.get('log_sha256'):
                log=path.with_name(re.sub(r'\.(trajectory|failure)\.json$', '.run.log',path.name))
                if digest(log.read_bytes())!=run['log_sha256'] or set(re.findall(rb'turn_wait_s=(\d+)',log.read_bytes()))!={b'300'}:
                    raise ValueError('selected run budget/log provenance mismatch')
            blob=path.read_bytes()
            if digest(blob)!=run['sha256']:raise ValueError('selected run hash mismatch')
            record=json.loads(blob)
            if record.get('task',{}).get('task_id')!=tid:raise ValueError('selected run task mismatch')
            if record.get('task',{}).get('turns')!=[{k:t.get(k,[]) for k in ('idx','user_message','attachments')} for t in task['turns']]:
                # Sanitized source messages must still match the captured task exactly.
                if safe(record.get('task',{}).get('turns'))!=safe([{k:t.get(k,[]) for k in ('idx','user_message','attachments')} for t in task['turns']]):
                    raise ValueError('captured task turns differ from current labeled task')
            trace=extract_trace(record)
            evidence=dict(run_file=run['file'],run_sha256=run['sha256'])
            logs=record.get('turn_logs',record.get('completed_turns',[]))
            if 'steerability' in selected_kinds:
                for label in label_groups[tid]:
                    idx=label['turn_idx'];logged=next((x for x in logs if x['idx']==idx),None)
                    context=correction_payload(task,label,trace)
                    result=None
                    if not logged:
                        current=record.get('current_turn')
                        if current is not None and current<idx:
                            result={'outcome':'unreached','reason':'run terminated before correction turn'}
                        else:
                            result={'outcome':'unassessable','reason':'target turn has no complete response/snapshot capture'}
                    else:
                        context['files']=file_evidence(task,task_path,logs,idx,max_chars,run_path=path)
                    add('steerability',model,tid,context,dict(evidence,turn_idx=idx,event_id=label['event_id']),result,str(idx))
            # Behavior judges receive metric-specific compact evidence rather than the full trace.
            if 'bash_recovery' in selected_kinds:
                bash_trace=compact_bash_evidence(trace)
                bash_payload=dict(user_turns=task['turns'],trace=bash_trace)
                # A complete run with no bash calls has no command-error events. Incomplete capture has unknown coverage.
                command_result=None if bash_trace['calls'] else dict(events=[],unassessable=not trace['complete'],reason='no captured bash calls')
                add('bash_recovery',model,tid,bash_payload,evidence,command_result)
            if 'tool_hallucination' in selected_kinds:
                all_invalid_calls=[c for c in trace.get('calls',[]) if c.get('tool')=='invalid']
                tool_trace=compact_tool_evidence(trace)
                tool_payload=dict(trace=tool_trace)
                if not trace['complete']:
                    hallucination_result={'evaluable':False,'call_ids':[],'reason':'incomplete task call capture'}
                elif not all_invalid_calls:
                    hallucination_result={'evaluable':True,'call_ids':[],'reason':'no invalid tool calls'}
                elif not tool_trace['calls']:
                    hallucination_result={'evaluable':False,'call_ids':[],'reason':'no explicit runtime nonexistent-tool evidence'}
                else:
                    hallucination_result=None
                add('tool_hallucination',model,tid,tool_payload,evidence,hallucination_result)
    for path in battle_paths:
        for raw in read_rows(path):
            if raw.get('outcome') is None:continue
            for side in ('a','b'):
                run=selected.get(raw['model_'+side],{}).get(raw['task_id'])
                choice=raw.get('run_choice',{}).get(side,{})
                if not run or choice.get('file')!=run['file'] or (choice.get('sha256') and choice['sha256']!=run['sha256']):
                    raise ValueError('battle pool must carry matching first-run provenance for both sides')
    losses=Counter();reason_audit=Counter();run_failures={m:[] for m in models}
    if 'loss_reasons' in selected_kinds:
        pool=load_pool(battle_paths)
        originals={r['uid']:r for r in pool.records}
        raw_runs={raw['uid']:raw.get('run_choice',{}) for path in battle_paths for raw in read_rows(path) if raw.get('uid')}
        candidates={}
        archive_paths=[(spec_path.parent/p).resolve() for p in spec.get('full_archives',[])]
        for path in [*battle_paths,*archive_paths]:
            for full in read_rows(path):
                uid=full.get('uid');battle=originals.get(uid)
                if battle and reason_matches(battle,full,selected):
                    if uid in candidates and candidates[uid]['reason']!=full['reason']:
                        raise ValueError('conflicting exact-run reason records')
                    candidates[uid]=full
        paths+=archive_paths
        for battle in pool.records:
            if battle['outcome'] not in ('A比B好','B比A好'):continue
            side='b' if battle['outcome']=='A比B好' else 'a';model=battle['model_'+side]
            losses[model]+=1
            full=candidates.get(battle['uid'])
            if not full:
                loser_run=raw_runs.get(battle['uid'],{}).get(side,{})
                winner_run=raw_runs.get(battle['uid'],{}).get('a' if side=='b' else 'b',{})
                if loser_run.get('status')=='failed' and loser_run.get('category')=='turn_timeout' and winner_run.get('status')=='completed':
                    run_failures[model].append(dict(battle_uid=battle['uid'],task_id=battle['task_id'],
                        opponent=battle['model_'+('a' if side=='b' else 'b')],stage=loser_run.get('stage'),
                        error_type=loser_run.get('error_type'),loser_run=loser_run.get('file'),
                        loser_run_sha256=loser_run.get('sha256')))
                    reason_audit['run_failure_timeout']+=1
                else:reason_audit['unmatched_or_no_substantive_source']+=1
                continue
            add('loss_reasons',model,battle['task_id'],dict(reason=full['reason'],loser_side=side,
                outcome=battle['outcome']),dict(battle_uid=battle['uid'],model_a=battle['model_a'],model_b=battle['model_b'],
                run_a=selected[battle['model_a']][battle['task_id']]['file'],run_b=selected[battle['model_b']][battle['task_id']]['file'],
                original_reason=full['reason']),suffix=battle['uid'])
    fingerprints={str(p):digest(p.read_bytes()) for p in paths}
    endpoint_hash=digest(os.environ.get(judge_cfg['base_url_env'],'').strip().encode())
    signature=digest(dict(inputs=fingerprints,judge=judge_cfg,endpoint_sha256=endpoint_hash,jobs=[(j['id'],j['prompt_sha256'],j.get('result')) for j in jobs]))
    return dict(jobs=jobs,models=models,total_losses={m:losses[m] for m in models},run_failures=run_failures,judge_cfg=judge_cfg,
        workers=int(spec.get('workers',4)),signature=signature,report_path=str(report_path),battle_paths=[str(p) for p in battle_paths],
        kinds=list(selected_kinds),category_labels=category_labels,reason_taxonomy=reason_taxonomy,
        provenance=dict(inputs=fingerprints,judge_model=judge_cfg['model'],
            prompt_sha256={kind:digest(path.read_bytes()) for kind,path in {**PROMPTS,'loss_reasons':reason_prompt}.items()},
            endpoint_sha256=endpoint_hash,label_version=label_meta.get('annotation_version','v1'),fixed_correction_denominator=len(labels),
            run_manifest_sha256=digest(run_path.read_bytes()),max_input_chars=max_chars,reason_audit=dict(reason_audit)),
        battle_pool_sha256=report['metadata']['battle_pool_sha256'])


def publish_summary(plan, results, out):
    summary=aggregate(plan['models'],plan['jobs'],results,plan['total_losses'],plan.get('run_failures'),
                      category_labels=plan.get('category_labels'))
    if plan.get('reason_taxonomy'):summary['reason_taxonomy']=plan['reason_taxonomy']
    if 'loss_reasons' not in plan.get('kinds',KINDS):
        for model in summary['models'].values():
            model['loss_reasons'].update(status='pending',coverage=None)
    summary['behavior_version']='v2'
    summary['kinds']=plan.get('kinds',list(KINDS))
    summary.update(battle_pool_sha256=plan['battle_pool_sha256'],provenance=plan['provenance'],
                   signature=plan['signature'],generated_at=datetime.now(timezone.utc).isoformat(),
                   policy=dict(correction_denominator='fixed_labeled_events',unknown_correction='not counted as implemented; separately disclosed',
                               loss_scope='decisive_losses_only',zero_baseline='relative multiple is NA',
                               complete_calls='completed task; per-turn and raw message tool captures agree',
                               comparison='new diagnostic ruler; BT and prior scores unchanged'))
    atomic_text(Path(out)/'behavior_metrics.json',json.dumps(safe(summary),ensure_ascii=False,indent=2,allow_nan=False)+'\n')
    return summary


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--spec',type=Path,required=True)
    parser.add_argument('--out',type=Path,required=True)
    parser.add_argument('--leaderboard',type=Path)
    parser.add_argument('--battles',type=Path,nargs='+')
    parser.add_argument('--run',action='store_true',help='call configured judge; default is offline plan/aggregate')
    parser.add_argument('--kinds', nargs='+', choices=KINDS, default=list(KINDS), help='metric kinds to build; defaults to all')
    parser.add_argument('--legacy-judge-model',help='judge model that produced cache rows written before rows recorded judge_model')
    parser.add_argument('--limit',type=int,help='maximum new requests in this invocation; rerun resumes')
    parser.add_argument('--export-html',type=Path,help='refresh existing HTML using results; never refits leaderboard')
    parser.add_argument('--diagnostics',type=Path,help='existing objective diagnostics for HTML refresh')
    args=parser.parse_args(argv)
    try:
        if args.limit is not None and args.limit<1:raise ValueError('limit must be positive')
        # Resolve environment before redaction when actually calling the network.
        credentials=None
        if args.run:
            spec=read_json(args.spec)
            cfg=load_config((args.spec.resolve().parent/spec['judge_config']).resolve())
            credentials=resolve_credentials(cfg)
        plan=build_plan(args.spec,leaderboard=args.leaderboard,battles=args.battles,kinds=args.kinds)
        if args.export_html:
            forbidden={Path(p).resolve() for p in plan['provenance']['inputs']}
            forbidden.update({(args.out/'signature.json').resolve(),(args.out/'judgments.jsonl').resolve(),
                              (args.out/'plan.json').resolve(),(args.out/'behavior_metrics.json').resolve()})
            if args.export_html.resolve() in forbidden:
                raise ValueError('HTML output must not overwrite an input or postprocess output')
        args.out.mkdir(parents=True,exist_ok=True)
        # Cache validates the immutable signature before any output replacement.
        judge=(lambda prompt:call_judge(prompt,cfg=plan['judge_cfg'],base_url=credentials[0],api_key=credentials[1])) if credentials else None
        results=execute_jobs(plan['jobs'],args.out,signature=plan['signature'],judge=judge,workers=plan['workers'],limit=args.limit,
                             judge_model=plan['judge_cfg']['model'],legacy_judge_model=args.legacy_judge_model)
        public_plan={k:v for k,v in plan.items() if k not in ('jobs','judge_cfg')}
        public_plan['jobs']=[{k:v for k,v in j.items() if k not in ('payload','prompt')} for j in plan['jobs']]
        atomic_text(args.out/'plan.json',json.dumps(safe(public_plan),ensure_ascii=False,indent=2)+'\n')
        summary=publish_summary(plan,results,args.out)
        if args.export_html:
            from export_html import build_data, attach_diagnostics, attach_behavior_metrics, render_html
            report=read_json(plan['report_path'])
            version=Path(plan['report_path']).parent.parent.name;label=version
            if args.export_html.exists():
                match=re.search(r'<script id="data" type="application/json">(.*?)</script>',args.export_html.read_text(),re.S)
                if match:
                    old=json.loads(match[1]);version=old['version'];label=old['label']
            data=build_data(report,[Path(p) for p in plan['battle_paths']],version=version,label=label)
            data['leaderboard_source']=dict(path=plan['report_path'],sha256=digest(Path(plan['report_path']).read_bytes()))
            if args.diagnostics:attach_diagnostics(data,read_json(args.diagnostics))
            else:
                adjacent=Path(plan['report_path']).parent.parent/'diagnostics.json'
                if adjacent.exists():attach_diagnostics(data,read_json(adjacent))
            attach_behavior_metrics(data,summary)
            atomic_text(args.export_html,render_html(data))
        counts=Counter((j['kind'],j['status']) for j in plan['jobs'])
        print(dumps(dict(output=str((args.out/'behavior_metrics.json').resolve()),judge=plan['provenance']['judge_model'],
                         jobs={f'{k}/{s}':n for (k,s),n in counts.items()},resolved=len(results),total=len(plan['jobs']))))
        if args.run and any(j['status'] in ('pending','blocked') and j['id'] not in results for j in plan['jobs']) and args.limit is None:
            return 3
        return 0
    except (ValueError,OSError,KeyError,TypeError) as exc:
        print(f'postprocess error: {type(exc).__name__}: {safe(str(exc))}',file=sys.stderr)
        return 2


if __name__=='__main__':
    raise SystemExit(main())
