"""Post-board metrics: fixed events, complete traces, exact reasons and resumable judging."""
import copy
import importlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


class PostprocessTests(unittest.TestCase):
    def setUp(self):
        self.assertTrue((Path(__file__).resolve().parents[1] / 'postprocess_leaderboard.py').exists(),
                        'post-leaderboard metrics stage is missing')
        self.p = importlib.import_module('postprocess_leaderboard')
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def record(self):
        tools = [dict(tool='bash', call_id='c1', status='completed', input={'command':'python broken.py'},
                      output='SyntaxError: invalid syntax', error=None),
                 dict(tool='bash', call_id='c2', status='completed', input={'command':'python fixed.py'},
                      output='OK', error=None)]
        parts = [dict(type='tool', tool=t['tool'], callID=t['call_id'], state={k:v for k,v in t.items() if k not in ('tool','call_id')}) for t in tools]
        return dict(run_status='completed', task={'task_id':'t','turns':[{'idx':1,'user_message':'write it'}]},
                    turn_logs=[dict(idx=1,assistant_text=['done'],tools=tools,finishes=[{'finish':'stop'}])],
                    messages=[{'info':{'role':'user','id':'u'},'parts':[]},
                              {'info':{'role':'assistant','id':'a','finish':'stop'},'parts':parts}],
                    tool_usage={'bash':2})

    def job(self, kind, model='A', suffix='1', payload=None):
        return dict(id=f'{kind}:{model}:{suffix}',kind=kind,model=model,task_id='t',
                    payload=payload or {},status='pending',evidence={'run_file':'first.trajectory.json'})

    def snapshot_fixture(self, directory, suffix='.trajectory.json'):
        directory=self.root/directory
        directory.mkdir(parents=True)
        run=directory/('t__20261027_120000'+suffix)
        run.write_text('{}')
        snapshot=directory/'t__20261027_120000.snapshots'/'turn_002'
        snapshot.mkdir(parents=True)
        output=snapshot/'answer.txt'
        output.write_bytes(b'corrected answer\n')
        logs=[dict(idx=2,workspace_snapshot=dict(root=str(snapshot.relative_to(self.root)),files=[dict(
            path='answer.txt',snapshot_path=str(output.relative_to(self.root)),sha256=self.p.digest(output.read_bytes()))]))]
        return run,output,logs

    def snapshot_evidence(self, run, logs, turn_idx=2):
        with patch.object(self.p,'ROOT',self.root):
            return self.p.file_evidence({'turns':[]},self.root/'tasks.jsonl',logs,turn_idx,90000,run_path=run)

    def test_snapshots_support_legacy_and_scheduler_outputs_for_success_and_failure(self):
        for base in ('sandbox-image/results/batch','arena/out/batch/trajectories/.generation/attempts/A/t/attempt'):
            for suffix in ('.trajectory.json','.failure.json'):
                with self.subTest(base=base,suffix=suffix):
                    run,_,logs=self.snapshot_fixture(base/suffix if isinstance(base,Path) else Path(base)/suffix,suffix)
                    evidence=self.snapshot_evidence(run,logs)
                    self.assertEqual(evidence[0]['content'],'corrected answer\n')
                    self.assertEqual(evidence[0]['kind'],'turn_snapshot')

    def test_snapshot_uses_original_run_when_trajectory_is_a_symlink(self):
        run,_,logs=self.snapshot_fixture('arena/out/original')
        collection=self.root/'source137'
        collection.mkdir()
        alias=collection/run.name
        alias.symlink_to(run)
        self.assertEqual(self.snapshot_evidence(alias,logs),self.snapshot_evidence(run,logs))

    def test_snapshot_rejects_other_run_or_wrong_turn_even_without_files(self):
        run,_,logs=self.snapshot_fixture('arena/out/original')
        for root in ('arena/out/other/t__20261027_120000.snapshots/turn_002',
                     'arena/out/original/t__20261027_120000.snapshots/turn_003'):
            with self.subTest(root=root):
                bad=copy.deepcopy(logs)
                bad[0]['workspace_snapshot'].update(root=root,files=[])
                with self.assertRaisesRegex(ValueError,'outside selected run'):
                    self.snapshot_evidence(run,bad)

    def test_snapshot_directory_symlinks_cannot_redirect_evidence(self):
        for target in ('run','turn'):
            with self.subTest(target=target):
                run,output,logs=self.snapshot_fixture('arena/out/'+target)
                directory=output.parent.parent if target=='run' else output.parent
                moved=self.root/('other-'+target)
                directory.rename(moved)
                directory.symlink_to(moved,target_is_directory=True)
                with self.assertRaisesRegex(ValueError,'outside selected run'):
                    self.snapshot_evidence(run,logs)

    def test_snapshot_files_cannot_escape_by_traversal_or_symlink(self):
        run,output,logs=self.snapshot_fixture('arena/out/original')
        outside=output.parent.parent/'outside.txt'
        outside.write_text('other turn')
        link=output.parent/'link.txt'
        link.symlink_to(outside)
        for path in (output.parent/'..'/'outside.txt',link):
            with self.subTest(path=path):
                bad=copy.deepcopy(logs)
                bad[0]['workspace_snapshot']['files'][0]['snapshot_path']=str(path.relative_to(self.root))
                with self.assertRaisesRegex(ValueError,'escapes selected turn'):
                    self.snapshot_evidence(run,bad)

    def test_snapshot_hash_is_checked_and_future_snapshots_are_excluded(self):
        run,output,logs=self.snapshot_fixture('arena/out/original')
        logs.append(dict(idx=3,workspace_snapshot=dict(root='arena/out/other',files=[])))
        self.assertEqual(self.snapshot_evidence(run,logs,1),[])
        self.assertEqual(self.snapshot_evidence(run,logs)[0]['content'],'corrected answer\n')
        output.write_text('modified after generation')
        with self.assertRaisesRegex(ValueError,'hash mismatch'):
            self.snapshot_evidence(run,logs)

    def test_v2_prompts_are_metric_specific_and_exclude_loss_reason_rules(self):
        self.assertEqual(set(self.p.PROMPTS), {'steerability', 'bash_recovery', 'tool_hallucination'})
        texts={kind:path.read_text() for kind,path in self.p.PROMPTS.items()}
        self.assertNotEqual(texts['steerability'], texts['bash_recovery'])
        self.assertNotEqual(texts['bash_recovery'], texts['tool_hallucination'])
        for text in texts.values():
            self.assertNotIn('loss_reasons', text)
            self.assertNotIn('败因', text)

    def test_runtime_rejection_gate_and_validator_agree_on_real_wording(self):
        for message in [
            'Model tried to call a tool that does not exist.',
            "Tool 'read_document' not found",
            "Model tried to call unavailable tool 'ls'. Available tools: bash, read.",
        ]:
            with self.subTest(message=message):
                call=dict(tool='invalid',call_id='x',status='completed',input={'tool':'made_up'},output=message)
                trace={'complete':True,'calls':[call]}
                compact=self.p.compact_tool_evidence(trace)
                self.assertEqual([c['call_id'] for c in compact['calls']],['x'])
                answer={'evaluable':True,'call_ids':['x'],'reason':'runtime rejected tool name'}
                self.assertEqual(self.p.validate_answer('tool_hallucination',answer,{'trace':compact})['call_ids'],['x'])

    def test_echoed_argument_text_cannot_prove_nonexistent_tool(self):
        call=dict(tool='invalid',call_id='x',input={'tool':'bash','command':'echo unknown tool'},
                  output='Invalid input for tool bash: JSON parsing failed: Text: unknown tool')
        self.assertFalse(self.p.has_explicit_tool_rejection(call))
        self.assertEqual(self.p.compact_tool_evidence({'complete':True,'calls':[call]})['calls'],[])

    def test_correction_payload_contains_only_target_response_and_target_calls(self):
        task={'turns':[{'idx':1,'user_message':'first'},{'idx':2,'user_message':'correct'},
                       {'idx':3,'user_message':'later'}]}
        trace={'complete':False,'turns':[{'idx':1,'assistant_text':['old']},
            {'idx':2,'assistant_text':['fixed']},{'idx':3,'assistant_text':['future']}],
            'calls':[dict(tool='bash',call_id='c1',turn_idx=1),dict(tool='bash',call_id='c2',turn_idx=2),
                     dict(tool='bash',call_id='c3',turn_idx=3)],'tool_usage':{'bash':999}}
        payload=self.p.correction_payload(task,{'turn_idx':2},trace)
        self.assertEqual([t['idx'] for t in payload['user_turns']],[1,2])
        self.assertEqual(payload['trace']['turns'],[{'idx':2,'assistant_text':['fixed']}])
        self.assertEqual([c['call_id'] for c in payload['trace']['calls']],['c2'])
        self.assertNotIn('tool_usage',payload['trace'])
        self.assertNotIn('complete',payload['trace'])

    def test_kinds_scope_does_not_report_unrequested_reasons_as_complete(self):
        spec=self.fixture_spec()
        plan=self.p.build_plan(spec,kinds=list(self.p.LABELS))
        self.assertEqual(len(plan['jobs']),6)
        self.assertEqual(set(j['kind'] for j in plan['jobs']),set(self.p.LABELS))
        results=self.p.execute_jobs(plan['jobs'],self.root/'run',signature=plan['signature'])
        report=self.p.publish_summary(plan,results,self.root/'run')
        self.assertEqual(report['models']['A']['loss_reasons']['status'],'pending')
        self.assertIsNone(report['models']['A']['loss_reasons']['coverage'])

    def test_failed_validation_records_safe_reason_without_judge_text(self):
        job=self.job('bash_recovery',payload={'trace':self.p.extract_trace(self.record())})
        job.update(prompt='safe',prompt_sha256='p')
        secret='private-response-body-must-not-be-logged'
        answer={'events':[{'error_call_id':'missing','retry_call_ids':[],
                          'outcome':'unrecovered','reason':secret}]}
        self.p.execute_jobs([job],self.root,signature='s',judge=lambda _: {'content':json.dumps(answer)})
        text=(self.root/'judgments.jsonl').read_text()
        row=json.loads(text)
        self.assertEqual(row.get('error_stage'),'validation')
        self.assertEqual(row.get('error_code'),'unknown or duplicated command event')
        self.assertNotIn(secret,text)

    def test_events_ignore_unrequested_fields_and_derive_structured_evidence(self):
        trace=self.p.extract_trace(self.record())
        event={'error_call_id':'c1','retry_call_ids':['c2'],'outcome':'recovered',
               'reason':'fixed','evidence_quote':'fabricated','extra':'not requested'}
        answer=self.p.validate_answer('bash_recovery',{'events':[event]}, {'trace':trace})
        result=answer['events'][0]
        self.assertEqual(result['error_evidence']['output'],'SyntaxError: invalid syntax')
        self.assertEqual(result['retry_evidence'][0]['call_id'],'c2')
        self.assertNotIn('extra',result)
        self.assertNotEqual(result['evidence_quote'],'fabricated')

    def test_retry_limit_zero_makes_exactly_one_http_attempt(self):
        import urllib.error
        with patch.object(self.p.urllib.request,'urlopen',side_effect=urllib.error.URLError('private-url')) as opener:
            with self.assertRaises(Exception):
                self.p.call_judge('x',cfg={'model':'test','max_retries':0},base_url='https://example.invalid',api_key='test')
            self.assertEqual(opener.call_count,1)

    def test_v2_prompt_files_remain_separate(self):
        self.assertEqual(set(self.p.PROMPTS), {'steerability', 'bash_recovery', 'tool_hallucination'})
        texts={kind:path.read_text() for kind,path in self.p.PROMPTS.items()}
        self.assertNotEqual(texts['steerability'], texts['bash_recovery'])
        self.assertNotEqual(texts['bash_recovery'], texts['tool_hallucination'])
        for text in texts.values():
            self.assertNotIn('loss_reasons', text)
            self.assertNotIn('败因', text)

    def test_bash_recovery_derives_evidence_and_allows_failed_initial_call(self):
        record=self.record()
        record['turn_logs'][0]['tools'][0]['status']='error'
        record['messages'][1]['parts'][0]['state']['status']='error'
        trace=self.p.extract_trace(record)
        answer={'events':[{'error_call_id':'c1','retry_call_ids':['c2'],
                           'outcome':'recovered','reason':'后续命令完成'}]}
        checked=self.p.validate_answer('bash_recovery',answer,{'trace':trace})
        self.assertIn('SyntaxError',checked['events'][0]['evidence_quote'])
        self.assertEqual(checked['events'][0]['retries'],1)

    def test_bash_recovery_allows_intermediate_failed_retry_but_requires_final_success(self):
        record=self.record()
        extra=dict(tool='bash',call_id='c3',status='completed',input={'command':'python fixed2.py'},output='OK',error=None)
        record['turn_logs'][0]['tools'][1].update(status='error',input={'command':'python retry.py'},output='SyntaxError again',error='syntax')
        record['turn_logs'][0]['tools'].append(extra)
        record['messages'][1]['parts']=[dict(type='tool',tool=t['tool'],callID=t['call_id'],state={k:v for k,v in t.items() if k not in ('tool','call_id')}) for t in record['turn_logs'][0]['tools']]
        trace=self.p.extract_trace(record)
        answer={'events':[{'error_call_id':'c1','retry_call_ids':['c2','c3'],
                           'outcome':'recovered','reason':'最后一次修复成功'}]}
        checked=self.p.validate_answer('bash_recovery',answer,{'trace':trace})
        self.assertEqual(checked['events'][0]['retries'],2)

    def test_tool_evidence_filters_invalid_calls_without_explicit_runtime_rejection(self):
        trace=self.p.extract_trace(self.record())
        trace['calls'][0].update(tool='invalid',input={'tool':'bash'},output='Invalid arguments')
        compact=self.p.compact_tool_evidence(trace)
        self.assertEqual(compact['calls'],[])
        self.assertTrue(self.p.has_explicit_tool_rejection(trace['calls'][0]) is False)

    def test_trace_retains_command_io_and_detects_missing_call_capture(self):
        record=self.record(); trace=self.p.extract_trace(record)
        self.assertTrue(trace['complete'])
        self.assertEqual(trace['calls'][0]['output'],'SyntaxError: invalid syntax')
        record['messages'][1]['parts'].pop()
        self.assertFalse(self.p.extract_trace(record)['complete'])
        record=self.record();record['run_status']='failed'
        self.assertFalse(self.p.extract_trace(record)['complete'])

    def test_compact_bash_evidence_keeps_only_command_recovery_fields(self):
        trace=self.p.extract_trace(self.record())
        trace['turns'][0]['assistant_text']=['long unrelated response']
        compact=self.p.compact_bash_evidence(trace)
        self.assertEqual([c['call_id'] for c in compact['calls']], ['c1','c2'])
        self.assertEqual(compact['calls'][0]['input'], {'command':'python broken.py'})
        self.assertIn('output', compact['calls'][0])
        self.assertNotIn('tool_usage', compact)
        self.assertNotIn('assistant_text', compact['calls'][0])

    def test_compact_tool_evidence_keeps_only_invalid_tool_candidates(self):
        trace=self.p.extract_trace(self.record())
        trace['calls'][1]['tool']='invalid'
        trace['calls'][1]['input']={'tool':'made_up'}
        trace['calls'][1]['error']='unknown tool: made_up'
        compact=self.p.compact_tool_evidence(trace)
        self.assertEqual([c['call_id'] for c in compact['calls']], ['c2'])
        self.assertEqual(compact['calls'][0]['tool'], 'invalid')
        self.assertNotIn('turns', compact)
        self.assertIn('complete', compact)

    def test_failure_partial_calls_are_not_duplicated_and_are_not_complete(self):
        record=self.record();record['run_status']='failed'
        record['completed_turns']=record.pop('turn_logs');record['partial_messages']=record.pop('messages')
        trace=self.p.extract_trace(record)
        self.assertEqual(len(trace['calls']),2)
        self.assertFalse(trace['complete'])

    def test_recovery_requires_real_distinct_calls_and_derives_retry_count(self):
        trace=self.p.extract_trace(self.record())
        result={'events':[{'error_call_id':'c1','retry_call_ids':['c2'],'outcome':'recovered',
                           'reason':'syntax fixed','evidence_quote':'SyntaxError'}]}
        checked=self.p.validate_answer('bash_recovery',result,{'trace':trace})
        self.assertEqual(checked['events'][0]['retries'],1)
        for bad in [dict(result['events'][0],retry_call_ids=['c2','c2']),
                    dict(result['events'][0],retry_call_ids=['made-up']),
                    dict(result['events'][0],retry_call_ids=[])]:
            with self.assertRaises(ValueError):self.p.validate_answer('bash_recovery',{'events':[bad]},{'trace':trace})

    def test_same_command_error_cannot_be_counted_as_two_events(self):
        e={'error_call_id':'c1','retry_call_ids':['c2'],'outcome':'recovered','reason':'fixed','evidence_quote':'SyntaxError'}
        with self.assertRaises(ValueError):
            self.p.validate_answer('bash_recovery',{'events':[e,e]},{'trace':self.p.extract_trace(self.record())})

    def test_hallucination_cannot_infer_from_syntax_error_or_incomplete_logs(self):
        trace=self.p.extract_trace(self.record())
        with self.assertRaises(ValueError):
            self.p.validate_answer('tool_hallucination',{'evaluable':True,'call_ids':['c1'],'reason':'syntax error'},{'trace':trace})
        trace['complete']=False
        with self.assertRaises(ValueError):
            self.p.validate_answer('tool_hallucination',{'evaluable':True,'call_ids':[],'reason':'none'},{'trace':trace})

    def test_explicit_runtime_unknown_tool_is_valid_evidence(self):
        trace=self.p.extract_trace(self.record())
        trace['calls'][0].update(tool='invalid',input={'tool':'made_up'},output='Unknown tool: made_up')
        answer=self.p.validate_answer('tool_hallucination',{'evaluable':True,'call_ids':['c1'],'reason':'runtime rejection'},{'trace':trace})
        self.assertEqual(answer['call_ids'],['c1'])

    def test_reasons_require_both_first_runs_and_exact_verdict(self):
        battle=dict(uid='b',task_id='t',model_a='A',model_b='B',outcome='A比B好',decided_by='judge',
                    rubric_draft=False,judge_model='j',prompt_sha256='a'*64,criteria_mode='task_rubric')
        selected={'A':{'t':{'file':'first-a','sha256':'1'}},'B':{'t':{'file':'first-b','sha256':'2'}}}
        full={**battle,'reason':'B failed','run_choice':{'a':{'file':'first-a'},'b':{'file':'first-b'}}}
        self.assertTrue(self.p.reason_matches(battle,full,selected))
        full['run_choice']['a']['file']='retry-a'
        self.assertFalse(self.p.reason_matches(battle,full,selected))
        full['run_choice']['a']['file']='first-a';full['outcome']='B比A好'
        self.assertFalse(self.p.reason_matches(battle,full,selected))

    def test_reason_category_evidence_must_be_verbatim_and_valid(self):
        payload={'reason':'B did not finish. A used tools correctly.','loser_side':'b'}
        answer={'valid':True,'mentions':[{'category':'task_incomplete','quote':'B did not finish.'}], 'reason':'B is the loser'}
        self.assertEqual(len(self.p.validate_answer('loss_reasons',answer,payload)['mentions']),1)
        answer['mentions'][0]['quote']='A invented something'
        with self.assertRaises(ValueError):self.p.validate_answer('loss_reasons',answer,payload)

    def test_fixed_correction_denominator_survives_unreached_and_unknown(self):
        jobs=[self.job('steerability',suffix=str(i)) for i in range(3)]
        results={jobs[0]['id']:{'outcome':'implemented','reason':'yes'},
                 jobs[1]['id']:{'outcome':'unreached','reason':'timeout'},
                 jobs[2]['id']:{'outcome':'unassessable','reason':'image unavailable'}}
        out=self.p.aggregate(['A'],jobs,results,{'A':0})['models']['A']['metrics']['steerability']
        self.assertEqual(out['denominator'],3);self.assertEqual(out['count'],1)
        self.assertAlmostEqual(out['rate'],1/3)
        self.assertEqual(out['outcomes']['unassessable'],1)

    def test_pending_is_not_zero_or_na_and_rank_waits_for_all_models(self):
        jobs=[self.job('steerability',m) for m in ['A','B']]
        out=self.p.aggregate(['A','B'],jobs,{jobs[0]['id']:{'outcome':'implemented','reason':'yes'}},{'A':0,'B':0})
        a=out['models']['A']['metrics']['steerability'];b=out['models']['B']['metrics']['steerability']
        self.assertEqual(a['rate'],1);self.assertIsNone(a['rank'])
        self.assertEqual(b['status'],'pending');self.assertIsNone(b['rate'])

    def test_recovery_median_and_zero_sample(self):
        jobs=[self.job('bash_recovery',m) for m in ['A','B']]
        results={jobs[0]['id']:{'events':[{'outcome':'recovered','retries':1},{'outcome':'recovered','retries':3},{'outcome':'unrecovered','retries':2}]},jobs[1]['id']:{'events':[]}}
        out=self.p.aggregate(['A','B'],jobs,results,{'A':0,'B':0})
        a=out['models']['A']['metrics']['bash_recovery'];b=out['models']['B']['metrics']['bash_recovery']
        self.assertAlmostEqual(a['rate'],2/3);self.assertEqual(a['median_retries'],2)
        self.assertEqual(b['status'],'na');self.assertIsNone(b['rate'])

    def test_loss_baseline_is_pooled_not_mean_and_category_duplicates_count_once(self):
        jobs=[self.job('loss_reasons','A')]+[self.job('loss_reasons','B',str(i)) for i in range(3)]
        results={j['id']:{'valid':True,'mentions':[]} for j in jobs}
        results[jobs[0]['id']]['mentions']=[{'category':'task_incomplete','quote':'x'}]*2
        out=self.p.aggregate(['A','B'],jobs,results,{'A':2,'B':3})
        a=out['models']['A']['loss_reasons'];cat=a['categories']['task_incomplete']
        self.assertEqual(a['coverage'],.5);self.assertEqual(cat['count'],1)
        self.assertEqual(cat['baseline'],.25);self.assertEqual(cat['lift'],4)
        self.assertIsNone(a['categories']['content_error']['lift'])

    def judged(self,job):
        calls=[]
        def judge(prompt):calls.append(prompt);return {'content':json.dumps({'outcome':'implemented','reason':'fixed'}),'usage':{}}
        return calls,judge

    def steer_job(self,model='A',sha='p'):
        job=self.job('steerability',model=model,payload={'user_message':'correct it'});job['prompt']='judge';job['prompt_sha256']=sha
        return job

    def test_cache_reuses_success_and_survives_signature_drift(self):
        job=self.steer_job();calls,judge=self.judged(job)
        first=self.p.execute_jobs([job],self.root,signature='s',judge=judge,judge_model='m')
        self.p.execute_jobs([job],self.root,signature='s',judge=judge,judge_model='m')
        again=self.p.execute_jobs([job],self.root,signature='different',judge=judge,judge_model='m')
        self.assertEqual(len(calls),1);self.assertEqual(first[job['id']]['outcome'],'implemented')
        self.assertEqual(again[job['id']]['outcome'],'implemented')

    def test_prompt_hash_change_recomputes_only_that_job(self):
        a=self.steer_job('A');b=self.steer_job('B');calls,judge=self.judged(a)
        self.p.execute_jobs([a,b],self.root,signature='s',judge=judge,judge_model='m');self.assertEqual(len(calls),2)
        b2=self.steer_job('B',sha='changed')
        self.p.execute_jobs([a,b2],self.root,signature='s2',judge=judge,judge_model='m');self.assertEqual(len(calls),3)

    def test_other_judge_model_does_not_reuse_cache(self):
        job=self.steer_job();calls,judge=self.judged(job)
        self.p.execute_jobs([job],self.root,signature='s',judge=judge,judge_model='m1')
        self.p.execute_jobs([job],self.root,signature='s',judge=judge,judge_model='m2')
        self.assertEqual(len(calls),2)

    def test_legacy_rows_without_judge_model_are_reused_only_when_declared(self):
        job=self.steer_job();calls,judge=self.judged(job)
        row=dict(signature='old',job_id=job['id'],prompt_sha256='p',status='ok',result={'outcome':'implemented','reason':'fixed'})
        (self.root/'judgments.jsonl').write_text(json.dumps(row)+'\n')
        self.p.execute_jobs([job],self.root,signature='s',judge=judge,judge_model='m');self.assertEqual(len(calls),1)
        calls.clear()
        (self.root/'judgments.jsonl').write_text(json.dumps(row)+'\n')
        result=self.p.execute_jobs([job],self.root,signature='s',judge=judge,judge_model='m',legacy_judge_model='m')
        self.assertEqual(calls,[]);self.assertEqual(result[job['id']]['outcome'],'implemented')

    def test_new_model_only_judges_its_own_jobs(self):
        a=self.steer_job('A');calls,judge=self.judged(a)
        self.p.execute_jobs([a],self.root,signature='s1',judge=judge,judge_model='m')
        new=self.steer_job('NEW')
        result=self.p.execute_jobs([a,new],self.root,signature='s2',judge=judge,judge_model='m')
        self.assertEqual(len(calls),2);self.assertEqual(set(result),{a['id'],new['id']})

    def test_run_failures_are_reported_separately_and_extend_coverage(self):
        jobs=[self.job('loss_reasons',suffix='1'),self.job('loss_reasons',suffix='2')]
        results={jobs[0]['id']:{'valid':True,'mentions':[{'category':'task_incomplete','quote':'q'}],'reason':'r'},
                 jobs[1]['id']:{'valid':True,'mentions':[],'reason':'r'}}
        failed={'A':[dict(battle_uid='u1',task_id='t',opponent='B',stage='turn_1',error_type='TurnTimeoutError',loser_run='f.json'),
                     dict(battle_uid='u2',task_id='t',opponent='B',stage='turn_2',error_type='TurnTimeoutError',loser_run='g.json')]}
        out=self.p.aggregate(['A'],jobs,results,{'A':5},failed)['models']['A']['loss_reasons']
        self.assertEqual(out['valid_reasons'],2);self.assertEqual(out['categories']['task_incomplete']['rate'],.5)
        self.assertEqual(out['run_failures']['count'],2);self.assertEqual(out['run_failures']['rate'],.4)
        self.assertEqual(out['run_failures']['stages'],{'turn_1':1,'turn_2':1})
        self.assertEqual(out['judge_reason_coverage'],.4);self.assertEqual(out['coverage'],.8)
        without=self.p.aggregate(['A'],jobs,results,{'A':5})['models']['A']['loss_reasons']
        self.assertEqual(without['run_failures']['count'],0);self.assertEqual(without['coverage'],.4)

    def test_secrets_are_removed_before_archive_and_errors_do_not_leak(self):
        job=self.job('steerability');job['prompt']='safe';job['prompt_sha256']='p'
        secret='opaque-test-credential-123456789'
        def judge(prompt):raise RuntimeError(secret)
        with patch.dict(os.environ,{'ARENA_JUDGE_API_KEY':secret}):
            self.p.execute_jobs([job],self.root,signature='s',judge=judge)
            self.assertNotIn(secret,(self.root/'judgments.jsonl').read_text())
            self.assertEqual(self.p.safe({'apiKey':secret})['apiKey'],'[REDACTED]')

    def test_html_attachment_rejects_different_pool_or_roster(self):
        from export_html import attach_behavior_metrics
        data={'models':[{'model':'A'}], 'metadata':{'battle_pool_sha256':'pool'}}
        behavior={'schema_version':'agent_arena_behavior.v1','battle_pool_sha256':'wrong','models':{'A':{}}}
        with self.assertRaises(ValueError):attach_behavior_metrics(data,behavior)
        behavior['battle_pool_sha256']='pool';behavior['models']={'B':{}}
        with self.assertRaises(ValueError):attach_behavior_metrics(data,behavior)
        behavior['models']={'A':{}}
        attach_behavior_metrics(data,behavior)
        self.assertEqual(data['behavior_metrics'],behavior)

    def test_error_attempt_is_retried_on_resume(self):
        job=self.job('steerability');job['prompt']='safe';job['prompt_sha256']='p'
        def fails(prompt):raise TimeoutError('offline fixture')
        self.p.execute_jobs([job],self.root,signature='s',judge=fails)
        def succeeds(prompt):return {'content':json.dumps({'outcome':'partial','reason':'one requirement missed'}),'usage':{}}
        result=self.p.execute_jobs([job],self.root,signature='s',judge=succeeds)
        self.assertEqual(result[job['id']]['outcome'],'partial')
        self.assertEqual(len((self.root/'judgments.jsonl').read_text().splitlines()),2)

    def fixture_spec(self):
        tasks=self.root/'tasks.jsonl'
        task={'task_id':'t','turns':[{'idx':1,'user_message':'write it','attachments':[]},
                                  {'idx':2,'user_message':'correct it','attachments':[]}]}
        tasks.write_text(json.dumps(task)+'\n')
        selected={}
        for model in ['A','B']:
            record=self.record();record['task']=task
            record['turn_logs'].append(dict(idx=2,assistant_text=['corrected'],tools=[],finishes=[{'finish':'stop'}]))
            record['messages'] += [{'info':{'role':'user','id':'u2'},'parts':[]},
                                   {'info':{'role':'assistant','id':'a2','finish':'stop'},'parts':[{'type':'text','text':'corrected'}]}]
            path=self.root/f'{model}.trajectory.json';path.write_text(json.dumps(record))
            selected[model]={'t':dict(file=path.name,path=str(path),sha256=self.p.digest(path.read_bytes()),attempt=0,budget=300)}
        run_manifest=self.root/'run_manifest.json'
        run_manifest.write_text(json.dumps(dict(selected=selected,sources=[{'path':str(tasks),'sha256':self.p.digest(tasks.read_bytes())}])))
        labels=self.root/'labels';labels.mkdir()
        label=dict(event_id='t::turn_2',task_id='t',turn_idx=2,include_in_denominator=True,
                   user_message_sha256=self.p.digest(b'correct it'),correction_requirements=['correct it'])
        (labels/'correction_events.jsonl').write_text(json.dumps(label)+'\n')
        (labels/'manifest.json').write_text(json.dumps(dict(source_sha256=self.p.digest(tasks.read_bytes()),
            files={'correction_events.jsonl':self.p.digest((labels/'correction_events.jsonl').read_bytes())},
            excluded_tasks={},task_count=1,fixed_denominator_candidate=1)))
        battle=dict(uid='b',task_id='t',model_a='A',model_b='B',outcome='A比B好',decided_by='judge',
                    rubric_draft=False,judge_model='j',prompt_sha256='a'*64,criteria_mode='task_rubric',
                    reason='B did not finish.',run_choice={'a':selected['A']['t'],'b':selected['B']['t']})
        battles=self.root/'battles.jsonl';battles.write_text(json.dumps(battle)+'\n')
        from build_leaderboard import load_pool
        pool=load_pool([battles])
        report=dict(schema_version='agent_arena_leaderboard.v1',metadata=dict(
            battle_pool_sha256=self.p.digest(json.dumps(pool.records,sort_keys=True).encode()),models=['A','B'],
            battle_count=1,task_count=1,ruler=pool.ruler,engine_config={'significance_level':.05},fit_warnings=[]),
            rows_fit=[dict(model=m,r_i=rating,rawRank_i=i,N_vote_i=1,r_lower_i=None,r_upper_i=None,
                           CIWidth_i=None,rankSpread_i=None,status_i='observing',listing_reasons=[]) for i,(m,rating) in enumerate([('A',1050),('B',950)],1)],
            publication={'ready':False,'reasons':[]})
        (self.root/'leaderboard.json').write_text(json.dumps(report))
        (self.root/'config.json').write_text(json.dumps({'judge':{'model':'offline-judge','api_key_env':'METRIC_TEST_API_KEY',
            'base_url_env':'METRIC_TEST_BASE_URL','timeout':2,'max_retries':1}}))
        spec=dict(leaderboard='leaderboard.json',battles=['battles.jsonl'],run_manifest='run_manifest.json',
                  tasks='tasks.jsonl',correction_labels='labels',judge_config='config.json',max_input_chars=90000,workers=2)
        path=self.root/'spec.json';path.write_text(json.dumps(spec));return path

    def test_offline_cli_and_local_http_judge_resume_end_to_end(self):
        import threading
        from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
        spec=self.fixture_spec();calls=[];module=self.p
        class Handler(BaseHTTPRequestHandler):
            def log_message(self,*args):pass
            def do_POST(self):
                body=json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                content=body['messages'][0]['content']; payload=json.loads(content[content.rfind('\n\n')+2:])
                kind=payload['kind'];calls.append(kind)
                answer=({'outcome':'implemented','reason':'all corrected'} if kind=='steerability' else
                        {'events':[{'error_call_id':'c1','retry_call_ids':['c2'],'outcome':'recovered','reason':'syntax fixed','evidence_quote':'SyntaxError'}]} if kind=='bash_recovery' else
                        {'evaluable':True,'call_ids':[],'reason':'real tools'} if kind=='tool_hallucination' else
                        {'valid':True,'mentions':[{'category':'task_incomplete','quote':'B did not finish.'}],'reason':'negative statement about B'})
                data=json.dumps({'choices':[{'message':{'content':json.dumps(answer)}}],'usage':{'total_tokens':100}}).encode()
                self.send_response(200);self.end_headers();self.wfile.write(data)
        server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
        thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
        self.addCleanup(server.server_close);self.addCleanup(server.shutdown)
        out=self.root/'out';html=self.root/'report.html'
        env={'METRIC_TEST_API_KEY':'opaque-offline-credential','METRIC_TEST_BASE_URL':f'http://127.0.0.1:{server.server_port}/v1', 'NO_PROXY':'127.0.0.1', 'no_proxy':'127.0.0.1'}
        args=['--spec',str(spec),'--out',str(out),'--export-html',str(html)]
        with patch.dict(os.environ,env):
            self.assertEqual(self.p.main(args),0);self.assertEqual(calls,[])
            self.assertEqual(self.p.main(args+['--run']),0);self.assertEqual(len(calls),5)
            self.assertEqual(self.p.main(args+['--run']),0);self.assertEqual(len(calls),5)
        data=json.loads((out/'behavior_metrics.json').read_text())
        self.assertEqual(data['models']['A']['metrics']['steerability']['rate'],1)
        self.assertEqual(data['models']['A']['metrics']['bash_recovery']['median_retries'],1)
        self.assertEqual(data['models']['B']['loss_reasons']['categories']['task_incomplete']['rate'],1)
        self.assertIn('behavior_metrics',html.read_text())

    def test_three_metric_scope_rejects_battle_from_other_run(self):
        spec=self.fixture_spec()
        path=self.root/'battles.jsonl'
        battle=json.loads(path.read_text())
        battle['run_choice']['a']['file']='retry.trajectory.json'
        path.write_text(json.dumps(battle)+'\n')
        # run_choice is not part of the normalized ranking row, so the board
        # hash alone cannot bind diagnostics to the run used in each battle.
        with self.assertRaisesRegex(ValueError,'matching first-run provenance'):
            self.p.build_plan(spec,kinds=list(self.p.LABELS))

    def test_plan_rejects_retry_or_modified_trajectory_before_any_request(self):
        spec=self.fixture_spec();path=self.root/'run_manifest.json';m=json.loads(path.read_text())
        m['selected']['A']['t']['attempt']=1;path.write_text(json.dumps(m))
        with self.assertRaisesRegex(ValueError,'first 300s'):self.p.build_plan(spec)
        m['selected']['A']['t']['attempt']=0;path.write_text(json.dumps(m))
        (self.root/'A.trajectory.json').write_text('{}')
        with self.assertRaisesRegex(ValueError,'hash mismatch'):self.p.build_plan(spec)

    def test_invalid_tool_arguments_are_not_nonexistent_tool_names(self):
        trace=self.p.extract_trace(self.record())
        trace['calls'][0].update(tool='invalid',input={'tool':'bash','error':'Invalid tool input: missing command'},output='Invalid tool input: missing command')
        with self.assertRaises(ValueError):
            self.p.validate_answer('tool_hallucination',{'evaluable':True,'call_ids':['c1'],'reason':'invalid arguments'},{'trace':trace})

    def test_runtime_unavailable_tool_rejection_is_supported(self):
        trace=self.p.extract_trace(self.record())
        trace['calls'][0].update(tool='invalid',input={'tool':'imaginary'},output="Model tried to call unavailable tool 'imaginary'. Available tools: bash, read")
        result=self.p.validate_answer('tool_hallucination',{'evaluable':True,'call_ids':['c1'],'reason':'unavailable tool rejected'},{'trace':trace})
        self.assertEqual(result['call_ids'],['c1'])

    def test_bash_error_text_cannot_masquerade_as_tool_namespace_error(self):
        trace=self.p.extract_trace(self.record())
        trace['calls'][0].update(status='error',error='tool helper not found')
        with self.assertRaises(ValueError):
            self.p.validate_answer('tool_hallucination',{'evaluable':True,'call_ids':['c1'],'reason':'tool not found in shell'},{'trace':trace})

    def test_successful_recovery_cannot_end_in_running_or_error_call(self):
        trace=self.p.extract_trace(self.record());trace['calls'][1]['status']='running'
        e={'error_call_id':'c1','retry_call_ids':['c2'],'outcome':'recovered','reason':'fixed','evidence_quote':'SyntaxError'}
        with self.assertRaises(ValueError):self.p.validate_answer('bash_recovery',{'events':[e]},{'trace':trace})

    def test_html_output_cannot_overwrite_source_or_cache(self):
        spec=self.fixture_spec();out=self.root/'out'
        original=spec.read_bytes()
        self.assertEqual(self.p.main(['--spec',str(spec),'--out',str(out),'--export-html',str(spec)]),2)
        self.assertEqual(spec.read_bytes(),original)
        self.assertFalse((out/'signature.json').exists())
        self.assertEqual(self.p.main(['--spec',str(spec),'--out',str(out),'--export-html',str(out/'behavior_metrics.json')]),2)
