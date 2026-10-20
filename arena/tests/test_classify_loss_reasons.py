"""Versioned reason classification, evidence attribution and metric preservation."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import classify_loss_reasons as cr
import postprocess_leaderboard as pp


class ClassifyLossReasonsTests(unittest.TestCase):
    def setUp(self):
        self.taxonomy=cr.load_taxonomy(cr.TAXONOMY)
        self.battle=dict(uid='b1',task_id='t1',model_a='A',model_b='B',outcome='A比B好',decided_by='judge')
        self.reason={k:v for k,v in self.battle.items() if k!='decided_by'}
        self.reason.update(loser_side='b',loser_model='B',reason='A完成了。B没有交付文件，且回复夹杂内部状态。')
        self.pool=SimpleNamespace(records=[self.battle])

    def jobs(self, identity='version1'):
        return cr.make_jobs([self.reason],self.pool,self.taxonomy,cr.PROMPT.read_text(),identity)

    def test_request_contains_full_reason_definitions_and_no_legacy_labels(self):
        job=self.jobs()[0]
        self.assertEqual(job['payload']['reason'],self.reason['reason'])
        self.assertEqual(len(job['payload']['category_labels']),16)
        self.assertIn('交付物不完整或不可用',job['prompt'])
        self.assertIn('不确定',job['prompt'])
        self.assertNotIn('task_incomplete',job['prompt'])
        self.assertNotIn('steerability',job['prompt'])

    def test_duplicate_unranked_tie_and_wrong_loser_rejected(self):
        with self.assertRaisesRegex(ValueError,'duplicate reason'):
            cr.make_jobs([self.reason,self.reason],self.pool,self.taxonomy,'p','v')
        for field,value in [('uid','missing'),('loser_side','a'),('loser_model','A'),('outcome','A和B都好')]:
            with self.subTest(field=field):
                r={**self.reason,field:value}
                with self.assertRaises(ValueError):cr.make_jobs([r],self.pool,self.taxonomy,'p','v')
        self.battle['decided_by']='failure_routing'
        with self.assertRaisesRegex(ValueError,'decisive judge'):
            self.jobs()

    def test_only_new_categories_and_verbatim_quotes_accepted(self):
        payload=self.jobs()[0]['payload']
        answer=dict(valid=True,mentions=[dict(category='F01',quote='B没有交付文件')],reason='败方未交付')
        self.assertEqual(pp.validate_answer('loss_reasons',answer,payload)['mentions'],answer['mentions'])
        for category,quote in [('task_incomplete','B没有交付文件'),('F17','B没有交付文件'),('F01','凭空捏造的引文'),('F01',' ')]:
            answer['mentions']=[dict(category=category,quote=quote)]
            with self.assertRaises(ValueError):pp.validate_answer('loss_reasons',answer,payload)

    def test_new_taxonomy_cache_cannot_reuse_legacy_or_other_endpoint(self):
        with tempfile.TemporaryDirectory() as folder:
            calls=[]
            def judge(prompt):
                calls.append(prompt)
                return {'content':json.dumps(dict(valid=True,mentions=[],reason='有分析但无确定类别'))}
            for identity in ['v1','v1','other_endpoint']:
                pp.execute_jobs(self.jobs(identity),folder,signature='s',judge=judge,judge_model='same')
            self.assertEqual(len(calls),2)

    def test_nested_reasons_are_preserved_without_changing_mentions(self):
        original=dict(valid=True,mentions=[dict(category='F01',quote='B没有交付文件',reason='依据：B未交付。')])
        normalized,changed=pp.normalize_loss_reason_answer(original)
        self.assertTrue(changed)
        self.assertEqual(normalized['mentions'],original['mentions'])
        self.assertEqual(normalized['reason'],'依据：B未交付。')
        self.assertNotIn('reason',original)
        with tempfile.TemporaryDirectory() as folder:
            results=pp.execute_jobs(self.jobs(),folder,signature='s',judge_model='same',
                judge=lambda prompt:{'content':json.dumps(original)})
            self.assertEqual(results[self.jobs()[0]['id']]['reason'],'依据：B未交付。')
            row=json.loads((Path(folder)/'judgments.jsonl').read_text())
            self.assertEqual(row['original_result'],original)
            self.assertEqual(row['response_normalization'],'promote_per_mention_reasons')

    def test_nested_reason_repair_does_not_invent_or_bypass_validation(self):
        for original in [dict(valid=True,mentions=[]),dict(valid=True,mentions=[{'category':'F01'}])]:
            normalized,changed=pp.normalize_loss_reason_answer(original)
            self.assertFalse(changed)
            with self.assertRaises(ValueError):pp.validate_answer('loss_reasons',normalized,self.jobs()[0]['payload'])
        original=dict(valid=True,mentions=[dict(category='F17',quote='B没有交付文件',reason='已有依据')])
        normalized,_=pp.normalize_loss_reason_answer(original)
        with self.assertRaisesRegex(ValueError,'invalid category'):
            pp.validate_answer('loss_reasons',normalized,self.jobs()[0]['payload'])

    def test_aggregation_deduplicates_category_preserves_empty_valid_and_other_metrics(self):
        jobs=self.jobs()
        second=copy.deepcopy(jobs[0]);second['id']='b2';jobs.append(second)
        existing={'models':{m:{'metrics':{'steerability':{'rate':0.4,'denominator':45}},
                             'loss_reasons':{'run_failures':{'evidence':[]}}} for m in ['A','B']},
                  'medians':{'steerability':0.5},'provenance':{'judge_model':'old'},'category_labels':pp.CATEGORIES}
        before=copy.deepcopy(existing)
        results={jobs[0]['id']:dict(valid=True,mentions=[dict(category='F01',quote='q')]*2,reason='x'),
                 'b2':dict(valid=True,mentions=[],reason='不确定描述略过')}
        result=cr.combine_metrics(existing,jobs,results,self.taxonomy,{'A':0,'B':2},{'judge_model':'new'})
        self.assertEqual(existing,before)
        self.assertEqual(result['medians'],existing['medians'])
        self.assertEqual(result['models']['B']['metrics'],existing['models']['B']['metrics'])
        lr=result['models']['B']['loss_reasons']
        self.assertEqual(lr['valid_reasons'],2)
        self.assertEqual(lr['valid_without_mentions'],1)
        self.assertEqual(lr['categories']['F01']['count'],1)
        self.assertEqual(lr['categories']['F01']['rate'],0.5)
        self.assertEqual(lr['categories']['F01']['baseline'],0.5)
        self.assertEqual(len(lr['categories']),16)
        pending=cr.combine_metrics(existing,jobs,{},self.taxonomy,{'A':0,'B':2},{})
        self.assertIsNone(pending['models']['B']['loss_reasons']['categories']['F01']['rate'])

    def test_taxonomy_change_changes_prompt_cache_hash(self):
        first=self.jobs()[0]
        self.taxonomy['categories'][0]['definition']+=' 新边界'
        self.assertNotEqual(first['prompt_sha256'],self.jobs()[0]['prompt_sha256'])

    def test_repeated_html_publication_preserves_original_backup_and_ranking(self):
        data=dict(metadata={'battle_pool_sha256':'pool'},models=[{'model':'B','r_i':1000}],
                  matrix=[[[0,0,0,0]]],diagnostics={'preserved':True},label='original label')
        metrics=dict(schema_version='agent_arena_behavior.v1',battle_pool_sha256='pool',
                     models={'B':{}},category_labels={'F01':'new'})
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);path=root/'nested'/'board.html';backups=root/'backups'
            cr.publish_html(path,metrics,data,backups)
            original=path.read_text()
            changed=copy.deepcopy(metrics);changed['category_labels']['F02']='another'
            cr.publish_html(path,changed,{},backups)
            cr.publish_html(path,metrics,{},backups)
            self.assertEqual(len(list(backups.iterdir())),1)
            self.assertEqual(next(backups.iterdir()).read_text(),original)
            import re
            final=json.loads(re.search(r'<script id="data" type="application/json">(.*?)</script>',path.read_text(),re.S)[1])
            for key in ('models','matrix','diagnostics','label'):
                self.assertEqual(final[key],data[key])

    def test_javascript_syntax_and_dynamic_category_copy(self):
        import shutil
        node=shutil.which('node')
        if not node:self.skipTest('Node unavailable')
        text=(cr.ARENA/'report_template.html').read_text()
        script=text.split('<script>')[-1].split('</script>')[0]
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)/'page.js';path.write_text(script)
            run=subprocess.run([node,'--check',str(path)],capture_output=True,text=True)
            self.assertEqual(run.returncode,0,run.stderr)
        self.assertNotIn('七类',text)
        self.assertIn('查看 ${categoryCount} 类定义与边界',text)


if __name__=='__main__':unittest.main()
