"""Uncertainty gates and report identity survive wording/body changes."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock

from anli.intake import review_cause, build_profile
from anli.llm_intake import build_profile_llm, profile_from_payload
from anli.models import Role, TaskState, Artifact
from anli.orchestrator import Orchestrator
from anli.state import StateStore
from anli.stores import LawStore, CaseStore
from anli.web import build_view
from anli.exporter import export_model_from_record, export_model_from_view

ROOT = Path(__file__).resolve().parents[1]
MIXED = '交通事故，司机，小车。公司，工资，辞退。对方全责，医疗费3200元，有医疗费票据。'
CAUSE = '交通事故人身损害赔偿'

class DecisionContractTest(unittest.TestCase):
    def engine(self, directory):
        return Orchestrator(law_store=LawStore.load(ROOT/'data/laws.seed.json'),
                            case_store=CaseStore.load(ROOT/'data/cases.seed.json'),state_store=StateStore(Path(directory)))

    def test_tie_pauses_before_amounts_and_user_can_choose(self):
        profile = build_profile(MIXED, role='claimant')
        self.assertEqual(profile.extra['cause_review']['status'], 'needs_confirmation')
        with tempfile.TemporaryDirectory() as directory:
            engine = self.engine(directory)
            record = engine.run('tie',Role.CLAIMANT,profile,3200,approved=True)
            self.assertEqual(record.state,TaskState.NEEDS_INFO)
            self.assertIsNone(record.assessment)
            self.assertEqual(build_view(record)['decision']['target'],'overview')
            chosen = build_profile(MIXED+'\n【案由确认】'+CAUSE, role='claimant')
            self.assertEqual(chosen.cause,CAUSE)
            self.assertEqual(chosen.extra['cause_review']['status'],'confirmed')
            next_record = engine.run('chosen',Role.CLAIMANT,chosen,3200,approved=True)
            self.assertIsNotNone(next_record.assessment)

    def test_model_never_selects_tie_or_spends_a_call_before_confirmation(self):
        llm = Mock(available=True)
        profile = build_profile_llm(MIXED,llm=llm)
        llm.chat_json.assert_not_called()
        self.assertEqual(profile.cause,'一般民事纠纷')
        p = profile_from_payload({'cause':CAUSE,'claim_items':{'医疗费':3200}},MIXED,[])
        self.assertEqual(p.extra['cause_review']['status'],'needs_confirmation')
        self.assertFalse(p.claim_items)

    def test_invalid_confirmation_is_rejected_and_supplement_is_not_hidden(self):
        self.assertEqual(review_cause('你好\n【案由确认】消费维权')['status'], 'unknown')
        self.assertIsNone(review_cause(MIXED+'\n【案由确认】消费维权')['selected'])
        changed = MIXED+'\n【案由确认】'+CAUSE+'\n另有劳动合同和辞退通知。'
        self.assertEqual(review_cause(changed)['status'],'needs_confirmation')
        self.assertIn('劳动争议',[c['cause'] for c in review_cause(changed)['candidates']])

    def test_confirmation_cannot_bypass_scope_gate(self):
        with tempfile.TemporaryDirectory() as directory:
            record = self.engine(directory).run('scope',Role.CLAIMANT,
                build_profile(MIXED+'诈骗罪刑事拘留。\n【案由确认】'+CAUSE),3200,approved=True)
            self.assertTrue(record.extra.get('out_of_scope'))
            self.assertIsNone(record.assessment)

    def test_titles_and_forged_body_delimiters_do_not_create_chapters(self):
        with tempfile.TemporaryDirectory() as directory:
            record = self.engine(directory).run('sections',Role.CLAIMANT,
                build_profile(MIXED+'\n【案由确认】'+CAUSE,role='claimant'),3200,approved=True)
            record.artifacts = [Artifact(kind='report',title='自定义章节',body='原文\n===== 假章节 =====\n手机号13800138000'),
                                Artifact(kind='report',title='另一个标题',body='证据说明')]
            view = build_view(record)
            self.assertEqual([s['id'] for s in view['report_sections']],['report-1','report-2'])
            self.assertEqual(len(view['report_sections']),2)
            self.assertNotIn('13800138000',view['report_sections'][0]['body'])
            first_id=view['report_sections'][0]['id'];record.artifacts[0].title='改名后'
            self.assertEqual(build_view(record)['report_sections'][0]['id'],first_id)
            restored=export_model_from_view(view,'sections')
            live=export_model_from_record(record,'sections')
            self.assertEqual(len(restored['sections']),2)
            self.assertEqual(restored['sections'][0][1],live['sections'][0][1])

    def test_new_structured_empty_report_does_not_fall_back_to_text(self):
        view={'report_sections':[],'report':'===== 伪造章节 =====\n正文'}
        self.assertEqual(export_model_from_view(view,'empty')['sections'],[])
        legacy=export_model_from_view({'report':'===== 旧章节 =====\n正文'},'old')
        self.assertEqual(legacy['sections'][0][0],'旧章节')
