"""事实撤回、OCR纠错、反证、法律时点与交叉论证的行为验收，使用虚构数据。"""
import copy
from pathlib import Path
import unittest
from unittest.mock import patch
from anli.intake import build_profile
from anli.materials import MaterialFacts
from anli.reasoning import audit_profile, build_issues
from anli.fact_review import fact_id, validate_reviews
from anli.models import Role, Citation, LegalProvision
from anli.stores import LawStore, CaseStore
from anli.orchestrator import Orchestrator
from anli.agents import AdvocacyAgent, AgentContext, JudgeAgent
from anli.issue_debate import ground_positions
from anli.case_search import search
from anli.published_cases import case_from_dict
from anli import web

ROOT = Path(__file__).resolve().parents[1]


class FactWorkflowTest(unittest.TestCase):
    def profile(self, text='交通事故，对方全责。医疗费3200元，有医疗费票据。', materials=None):
        return audit_profile(build_profile(text, material_facts=materials or []))

    def test_only_requested_items_require_evidence(self):
        p=self.profile()
        self.assertNotIn('伤残鉴定',p.missing_evidence)
        self.assertNotIn('误工证明',p.missing_evidence)

    def test_id_stays_with_source_when_paragraphs_inserted(self):
        q='医疗费3200元'
        self.assertEqual(fact_id('bill.txt','第1页第2段',q), fact_id('bill.txt','第1页第2段',q))
        self.assertNotEqual(fact_id('bill.txt','第1页第2段',q), fact_id('bill.txt','第1页第2段','医疗费320元'))

    def test_confirmation_is_not_legal_verification(self):
        p=self.profile(); f=next(f for f in p.extra['facts'] if '医疗费3200' in f['quote'])
        p.extra['fact_reviews']={f['id']:{'state':'confirmed'}}
        audit_profile(p)
        row=next(r for r in p.extra['facts'] if r['id']==f['id'])
        self.assertIn('未作司法认定',row['status'])
        self.assertEqual(row['original_quote'],f['quote'])

    def test_disputed_medical_fact_removes_money_not_other_item(self):
        p=self.profile('交通事故，对方全责。医疗费3200元，有医疗费票据。交通费200元，有交通费票据。')
        f=next(f for f in p.extra['facts'] if '医疗费3200' in f['quote'])
        p.extra['fact_reviews']={f['id']:{'state':'disputed'}}; audit_profile(p)
        self.assertNotIn('医疗费',p.claim_items)
        self.assertEqual(p.claim_items['交通费'],200)
        self.assertLess(p.extra['sufficiency'], 1.0)

    def test_responsibility_withdrawal_requests_clarification(self):
        p=self.profile(); f=next(f for f in p.extra['facts'] if '全责' in f['quote'])
        p.extra['fact_reviews']={f['id']:{'state':'excluded'}}; audit_profile(p)
        self.assertIsNone(p.extra['responsibility_review']['ratio'])
        self.assertEqual(p.extra['responsibility_review']['status'],'conflict')

    def test_ocr_correction_retains_original_and_removes_conflict(self):
        m=MaterialFacts('bill.txt','txt',True,snippets=[{'locator':'第1段','quote':'医疗费合计320元'}])
        p=self.profile(materials=[m]); self.assertTrue(p.extra['contradictions'])
        f=next(f for f in p.extra['facts'] if f['source']=='bill.txt')
        fresh=build_profile(p.description,material_facts=[m]); fresh.extra['fact_reviews']={f['id']:{'state':'corrected','quote':'医疗费合计3200元','note':'OCR漏字，待核原件'}}
        audit_profile(fresh)
        self.assertFalse(fresh.extra['contradictions'])
        row=next(r for r in fresh.extra['facts'] if r['source']=='bill.txt')
        self.assertIn('320元',row['original_quote']); self.assertIn('3200元',row['quote'])
        self.assertIn('用户纠正',row['status'])

    def test_income_not_reduced_is_not_awarded(self):
        p=self.profile('交通事故，对方全责，误工费6000元，有误工证明和工资流水。误工期间工资照发，收入没有减少。')
        self.assertNotIn('误工费',p.claim_items)
        self.assertTrue(p.extra['fact_guards'])

    def test_unrelated_medical_expense_counter_is_not_counted(self):
        p=self.profile('交通事故，对方全责。医疗费3200元，有医疗费票据。医疗费与本案无关，是以前的治疗。')
        self.assertNotIn('医疗费',p.claim_items)

    def test_invalid_and_stale_reviews_rejected(self):
        for choice in ({'x':{'state':'confirmed'}}, {'f':{'state':'human_verified'}}, {'f':{'state':'corrected','quote':''}}, {'f':{'state':'confirmed','verified':True}}):
            with self.assertRaises(ValueError): validate_reviews(choice, {'f'})

    def test_applicability_checks_event_and_law_versions_separately(self):
        p=self.profile('交通事故，事故日期：2021-01-01，对方全责。医疗费3200元，有医疗费票据。')
        law=LegalProvision(provision_id='test-law', law_name='人身损害赔偿解释',article='第六条',text='医疗费以相关证据确定',effective='2022-05-01',verified=True,timeliness='现行有效')
        c=Citation('law','test-law','人身损害赔偿解释第六条','医疗费',True,'authoritative')
        row=build_issues(p,[c],LawStore([law]))[0]
        self.assertIn('早于',row['authorities'][0]['time_check'])
        self.assertIn('引文',row['authorities'][0]['quote_check'])
        self.assertTrue(row['elements']); self.assertNotIn('已成立',str(row['elements']))

    def test_hallucinated_issue_refs_rejected_and_supported_downgraded(self):
        issues=build_issues(self.profile(),[]); row=issues[0]
        grounded,bad=ground_positions(issues,[{'issue_id':row['id'],'position':'supported','fact_ids':[],'authority_ids':[]}],'claimant')
        self.assertEqual(grounded[0]['position'],'conditional'); self.assertTrue(grounded[0]['adjustment'])
        grounded,bad=ground_positions(issues,[{'issue_id':row['id'],'fact_ids':['other-case-fact']}],'defendant')
        self.assertFalse(grounded); self.assertTrue(bad)

    def test_defendant_and_judge_receive_actual_arguments(self):
        p=self.profile(); engine=Orchestrator(LawStore.load(ROOT/'data/laws.seed.json'),CaseStore.load(ROOT/'data/cases.seed.json'))
        r=engine.run('cross-proof',Role.CLAIMANT,p,5000,approved=True)
        claimant=next(x for x in r.agent_results if x.agent=='claimant')
        defendant=next(x for x in r.agent_results if x.agent=='defendant')
        self.assertFalse(claimant.payload['opponent_seen']); self.assertTrue(defendant.payload['opponent_seen'])
        self.assertTrue(r.extra['issue_debate'][0]['positions'])

    def test_model_certain_statement_changes_actual_text(self):
        p=self.profile(); issues=build_issues(p,[])
        context=AgentContext('grounding',p,extra={'issues':issues})
        engine=Orchestrator(LawStore.load(ROOT/'data/laws.seed.json'),CaseStore())
        agent=AdvocacyAgent(Role.CLAIMANT,router=engine.router,bus=engine.bus,budget=engine.budget)
        with patch.object(agent,'ask_json',return_value={'summary':'一定胜诉','bullets':['【可主张项目】医疗费应当全额支持']}):
            r=agent.act(context)
        self.assertNotIn('一定胜诉',r.summary); self.assertNotIn('应当全额支持',' '.join(r.bullets))
        self.assertTrue(r.payload['grounding_edits'])

    def test_trademark_punitive_case_not_consumer_reference(self):
        raw={'case_id':'ip','title':'商标权惩罚性赔偿','case_name':'公司诉公司侵害商标权纠纷案','cause':'消费维权','facts':'欺诈，三倍赔偿'}
        self.assertFalse(search([raw],'欺诈',cause='消费维权'))
        self.assertEqual(case_from_dict(raw).cause,'知识产权纠纷')

    def test_publication_date_not_judgment_year(self):
        raw={'case_id':'c','title':'预付退款','cause':'消费维权','published_date':'2026-01-01','court':'某中院','region':'浙江'}
        self.assertFalse(search([raw],'退款',year_from=2026))
        self.assertTrue(search([dict(raw,judgment_year=2025)],'退款',year_from=2024,year_to=2025,court='中院',region='浙江'))
        with self.assertRaises(ValueError): search([raw],year_from=2026,year_to=2020)

    def test_restart_can_continue_saved_case_and_keep_comparison(self):
        p=self.profile(); engine=Orchestrator(LawStore.load(ROOT/'data/laws.seed.json'),CaseStore())
        r=engine.run('restoredcase',Role.CLAIMANT,p,0,approved=True)
        view=web.build_view(r); view['rounds']=[{'round':1}]
        request={'description':p.description,'evidence_names':[],'role':'claimant','expectation':0}
        handler=object.__new__(web.Handler)
        with patch.dict(web.TASKS,{},clear=True), patch.object(web,'_load_checkpoint_payload',return_value={'view':view,'request':request}), patch.object(web.Handler,'_read_json_body',return_value={'replacement_description':p.description}), patch.object(web.Handler,'_save_uploads',return_value={'names':[],'facts':[]}), patch.object(web.Handler,'_json') as response, patch.object(web,'_start_task') as start:
            handler._continue_with_evidence('restoredcase')
            self.assertTrue(start.called); self.assertEqual(response.call_args.args[0]['code'],0)
            self.assertEqual(web.TASKS['restoredcase']['previous_view']['state'],r.state.value)
            self.assertTrue(web.TASKS['restoredcase']['rounds'][-1]['previous_description'])

    def test_running_case_not_overwritten(self):
        handler=object.__new__(web.Handler)
        with patch.dict(web.TASKS,{'running':{'record':None,'request':{}}},clear=True),patch.object(web.Handler,'_json') as reply:
            handler._continue_with_evidence('running')
        self.assertEqual(reply.call_args.kwargs['status'],409)

    def test_mcp_reanalysis_honors_dispute_without_other_case_ids(self):
        from tools.mcp_server import Server
        server=Server()
        args={'description':'交通事故，对方全责。医疗费3200元。','confirmed_evidence':['医疗费票据']}
        before=server.call('anli_analyze_case',args)
        fact=next(f for f in before['facts'] if '医疗费3200' in f['quote'])
        after=server.call('anli_analyze_case',dict(args,fact_reviews={fact['id']:{'state':'disputed'}}))
        self.assertEqual(after['item_findings'][0]['counted'],0)
        self.assertLess(after['assessment']['sufficiency'],1)
        with self.assertRaises(ValueError): server.call('anli_analyze_case',dict(args,fact_reviews={'other-case':{'state':'confirmed'}}))
