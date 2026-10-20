#!/usr/bin/env python3
"""Reclassify saved full battle reasons; preserve existing behavior metrics and BT.

One reason per request. Versioned taxonomy/prompt/endpoint-bound caches resume
without rereading trajectories. Only complete runs replace requested HTML files.
"""
from __future__ import annotations
import argparse
import copy
from collections import Counter
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import re
import sys

import postprocess_leaderboard as pp
from build_leaderboard import atomic_text, load_config, load_pool, normalized_row
from export_html import build_data, render_html, attach_behavior_metrics

ARENA = Path(__file__).resolve().parent
PROMPT = ARENA / 'prompts/judge_loss_reasons_v2.md'
TAXONOMY = ARENA / 'reason_taxonomy_v2.json'


def load_taxonomy(path):
    return pp.load_reason_taxonomy(path)


def make_jobs(reasons, pool, taxonomy, prompt, identity):
    battles = {r['uid']: r for r in pool.records}
    categories = {c['id']:c['name'] for c in taxonomy['categories']}
    jobs=[];seen=set()
    for record in reasons:
        uid=record['uid'];battle=battles.get(uid)
        if uid in seen:raise ValueError('duplicate reason UID')
        seen.add(uid)
        # Screened records do not include ruler/decided_by. The caller verifies
        # the full source archive; compare retained identity fields here.
        keys=('uid','task_id','model_a','model_b','outcome')
        if not battle or any(record.get(k)!=battle.get(k) for k in keys):
            raise ValueError('reason does not match a ranked battle')
        if battle['outcome'] not in ('A比B好','B比A好') or battle['decided_by']!='judge':
            raise ValueError('reason must come from a decisive judge battle')
        side='b' if battle['outcome']=='A比B好' else 'a'
        if record.get('loser_side')!=side or record.get('loser_model')!=battle['model_'+side]:
            raise ValueError('reason loser attribution mismatch')
        reason=record['reason']
        if not isinstance(reason,str) or not reason.strip():raise ValueError('empty source reason')
        payload=pp.safe(dict(reason=reason,loser_side=side,outcome=battle['outcome'],category_labels=categories))
        request=prompt+'\n\n'+pp.dumps(dict(taxonomy=taxonomy,data=payload))
        if len(request)>90000:raise ValueError('full reason exceeds input budget; no truncation')
        choices=record.get('run_choice',{})
        evidence=dict(battle_uid=uid,model_a=battle['model_a'],model_b=battle['model_b'],
                      run_a=choices.get('a',{}).get('file'),run_b=choices.get('b',{}).get('file'),
                      original_reason=payload['reason'])
        jobs.append(dict(id=f'loss_reasons:{identity}:{uid}',kind='loss_reasons',model=record['loser_model'],
            task_id=record['task_id'],payload=payload,evidence=evidence,prompt=request,
            prompt_sha256=pp.digest(request.encode()),status='pending'))
    return jobs


def combine_metrics(existing, jobs, results, taxonomy, total_losses, provenance):
    models=sorted(existing['models'])
    failures={m:existing['models'][m].get('loss_reasons',{}).get('run_failures',{}).get('evidence',[])
              for m in models}
    labels={c['id']:c['name'] for c in taxonomy['categories']}
    classified=pp.aggregate(models,jobs,results,total_losses,failures,category_labels=labels)
    combined=copy.deepcopy(existing)
    combined.update(category_labels=labels,reason_taxonomy=taxonomy,
                    generated_at=datetime.now(timezone.utc).isoformat())
    for m in models:
        lr=classified['models'][m]['loss_reasons']
        lr['valid_without_mentions']=sum(r.get('valid') and not r.get('mentions')
            for j in jobs if j['model']==m and (r:=results.get(j['id'])) is not None)
        lr['invalid_reasons']=sum(not r.get('valid')
            for j in jobs if j['model']==m and (r:=results.get(j['id'])) is not None)
        lr['excluded_uncertain_policy']='Skip uncertain claims; retain other supported mentions in the same reason.'
        combined['models'][m]['loss_reasons']=lr
    combined.setdefault('provenance',{})['loss_reasons']=provenance
    combined.setdefault('policy',{})['loss_reason_uncertainty']='uncertain claims excluded; empty labels do not mean no defects'
    combined['signature']=pp.digest(dict(base_signature=existing.get('signature'),reason_provenance=provenance))
    combined['kinds']=list(dict.fromkeys([*existing.get('kinds',[]),'loss_reasons']))
    return combined


def publish_html(path, combined, fallback_data, backup_dir):
    """Retain the existing page's embedded ranking, diagnostics and display label."""
    data=copy.deepcopy(fallback_data)
    if path.exists():
        source=path.read_text()
        match=re.search(r'<script id="data" type="application/json">(.*?)</script>',source,re.S)
        if not match:raise ValueError('existing HTML lacks recognized report data')
        data=json.loads(match[1])
        backup=backup_dir/(pp.digest(str(path.resolve()).encode())[:12]+'_'+path.name)
        if not backup.exists():
            backup_dir.mkdir(parents=True,exist_ok=True)
            atomic_text(backup,source)
    attach_behavior_metrics(data,combined)
    data['exported_at']=datetime.now(timezone.utc).isoformat()
    path.parent.mkdir(parents=True,exist_ok=True)
    atomic_text(path,render_html(data))


def main(argv=None):
    ap=argparse.ArgumentParser(description=__doc__)
    ap.add_argument('--spec',type=Path,required=True)
    ap.add_argument('--reasons',type=Path,required=True)
    ap.add_argument('--behavior-metrics',type=Path,required=True)
    ap.add_argument('--taxonomy',type=Path,default=TAXONOMY)
    ap.add_argument('--out',type=Path,required=True)
    ap.add_argument('--workers',type=int,default=12)
    ap.add_argument('--limit',type=int)
    ap.add_argument('--rounds',type=int,default=3,help='bounded retry passes for invalid or failed responses')
    ap.add_argument('--run',action='store_true')
    ap.add_argument('--export-html',type=Path,nargs='*',default=[])
    args=ap.parse_args(argv)
    if args.workers<1 or args.rounds<1 or (args.limit is not None and args.limit<1):
        ap.error('workers, rounds and limit must be positive')
    args.out.mkdir(parents=True,exist_ok=True)
    with (args.out/'.driver.lock').open('a') as lock:
        try:fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:raise ValueError('classification output already in use') from None
        spec=pp.read_json(args.spec)
        resolve=lambda value:(args.spec.resolve().parent/value).resolve()
        report_path=resolve(spec['leaderboard'])
        battle_paths=[resolve(p) for p in spec['battles']]
        report=pp.read_json(report_path)
        data=build_data(report,battle_paths,version=report_path.parent.parent.name,label=report_path.parent.parent.name)
        existing=pp.read_json(args.behavior_metrics)
        attach_behavior_metrics(data,existing)
        taxonomy=load_taxonomy(args.taxonomy)
        cfg=load_config(resolve(spec['judge_config']))
        credentials=pp.resolve_credentials(cfg) if args.run else None
        pp.load_env_file(ARENA/'.env')
        import os
        endpoint=pp.digest(os.environ.get(cfg['judge']['base_url_env'],'').strip().encode())
        identity=pp.digest(dict(taxonomy=taxonomy,model=cfg['judge']['model'],endpoint=endpoint,
                               prompt_sha256=pp.digest(PROMPT.read_bytes())))[:20]
        pool=load_pool(battle_paths)
        reasons=pp.read_rows(args.reasons)
        originals={}
        for path in [*battle_paths,*[resolve(p) for p in spec.get('full_archives',[])]]:
            for full in pp.read_rows(path):
                if full.get('reason'):
                    previous=originals.get(full['uid'])
                    if previous and previous['reason']!=full['reason']:
                        raise ValueError('conflicting source reasons')
                    originals[full['uid']]=full
        battles_by_uid={b['uid']:b for b in pool.records}
        for r in reasons:
            full=originals.get(r['uid'])
            if (not full or full['reason'].strip()!=r['reason']
                    or normalized_row(full)!=battles_by_uid.get(r['uid'])
                    or full.get('run_choice',{})!=r.get('run_choice',{})):
                raise ValueError('screened reason does not match original ranked judge record')
        jobs=make_jobs(reasons,pool,taxonomy,PROMPT.read_text(),identity)
        total_losses=Counter()
        for b in pool.records:
            if b['outcome'] in ('A比B好','B比A好'):
                total_losses[b['model_b' if b['outcome']=='A比B好' else 'model_a']]+=1
        provenance=dict(taxonomy_version=taxonomy['version'],taxonomy_sha256=pp.digest(args.taxonomy.read_bytes()),
            judge_model=cfg['judge']['model'],endpoint_sha256=endpoint,prompt_sha256=pp.digest(PROMPT.read_bytes()),
            reason_source=str(args.reasons.resolve()),reason_source_sha256=pp.digest(args.reasons.read_bytes()),
            behavior_source=str(args.behavior_metrics.resolve()),behavior_source_sha256=pp.digest(args.behavior_metrics.read_bytes()),
            battle_pool_sha256=data['metadata']['battle_pool_sha256'],
            source_count=len(jobs),scope='decisive ranked battles with full judge reasons; each reason classified separately')
        signature=pp.digest(provenance)
        public=dict(provenance=provenance,workers=args.workers,total=len(jobs),
                    jobs=[{k:v for k,v in j.items() if k not in ('prompt','payload','evidence')} for j in jobs])
        atomic_text(args.out/'plan.json',json.dumps(pp.safe(public),ensure_ascii=False,indent=2)+'\n')
        # Persist full requests for review and reproducibility; never keys or URLs.
        atomic_text(args.out/'requests.jsonl',''.join(pp.dumps(pp.safe(dict(job_id=j['id'],prompt_sha256=j['prompt_sha256'],prompt=j['prompt'])))+'\n' for j in jobs))
        inputs={p.resolve() for p in [args.spec,args.reasons,args.behavior_metrics,args.taxonomy,report_path,*battle_paths]}
        for path in args.export_html:
            if path.suffix.lower() not in ('.html','.htm') or path.resolve() in inputs:
                raise ValueError('HTML output must not overwrite inputs')
        def progress(results,row=None):
            info=dict(total=len(jobs),resolved=len(results),remaining=len(jobs)-len(results),
                      judge=cfg['judge']['model'],taxonomy=taxonomy['version'],
                      updated_at=datetime.now(timezone.utc).isoformat())
            if row:info.update(last_status=row['status'],last_error=row.get('error_code'))
            atomic_text(args.out/'progress.json',json.dumps(info,ensure_ascii=False,indent=2)+'\n')
        judge=(lambda prompt:pp.call_judge(prompt,cfg=cfg['judge'],base_url=credentials[0],api_key=credentials[1])) if credentials else None
        results={}
        for _ in range(args.rounds if args.run and args.limit is None else 1):
            results=pp.execute_jobs(jobs,args.out,signature=signature,judge=judge,workers=args.workers,
                limit=args.limit,judge_model=cfg['judge']['model'],on_progress=progress)
            progress(results)
            combined=combine_metrics(existing,jobs,results,taxonomy,dict(total_losses),provenance)
            atomic_text(args.out/'behavior_metrics.json',json.dumps(pp.safe(combined),ensure_ascii=False,indent=2)+'\n')
            if len(results)==len(jobs) or judge is None:break
        # Always provide an honest preview; existing pages publish only at completion.
        fallback=copy.deepcopy(data)
        diagnostics=report_path.parent.parent/'diagnostics.json'
        if diagnostics.exists():fallback['diagnostics']=pp.read_json(diagnostics)
        publish_html(args.out/'leaderboard_16_categories.html',combined,fallback,args.out/'html_backups')
        if len(results)==len(jobs):
            for path in args.export_html:publish_html(path,combined,fallback,args.out/'html_backups')
        print(pp.dumps(dict(resolved=len(results),total=len(jobs),taxonomy=taxonomy['version'],
                            output=str((args.out/'behavior_metrics.json').resolve()),
                            published_html=[str(p.resolve()) for p in args.export_html] if len(results)==len(jobs) else [])))
        return 3 if args.run and args.limit is None and len(results)!=len(jobs) else 0


if __name__=='__main__':
    try:raise SystemExit(main())
    except (ValueError,OSError,KeyError,TypeError) as exc:
        print(f'classification error: {type(exc).__name__}: {pp.safe(str(exc))}',file=sys.stderr)
        raise SystemExit(2)
