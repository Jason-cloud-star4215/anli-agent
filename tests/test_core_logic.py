"""Regression cases for factual uncertainty and limits of sample statistics."""
import tempfile
import unittest
from pathlib import Path

from anli.intake import build_profile, review_responsibility, extract_amounts
from anli.llm_intake import profile_from_payload
from anli.models import Role, CaseRecord, TaskState
from anli.orchestrator import Orchestrator
from anli.feasibility import build_assessment
from anli.strategy import build_strategies, render_summary
from anli.state import StateStore
from anli.stores import LawStore, CaseStore
from anli.web import build_view

DATA = Path(__file__).resolve().parents[1] / 'data'
CAUSE = '交通事故人身损害赔偿'


class CoreLogicTest(unittest.TestCase):
    def engine(self, directory):
        return Orchestrator(law_store=LawStore.load(DATA/'laws.seed.json'),
                            case_store=CaseStore.load(DATA/'cases.seed.json', DATA/'cases.official.json'),
                            state_store=StateStore(Path(directory)))

    def test_uncertain_responsibility_stops_before_estimate_even_if_approved(self):
        cases = ['发生交通事故，责任尚未认定', '交警认定全责，但未说明谁承担',
                 '对方不是全责', '对方没有全部责任',
                 '对方全责。我也全责', '我认为对方全责',
                 '如果对方全责', '三车碰撞，对方全责',
                 '对方主要责任，但被告承担20%', '交警没有认定对方全责',
                 '对方是否全责？', '如果对方承担70%', '对方不承担70%',
                 '对方不是无责', '对方全责只是我的猜测']
        with tempfile.TemporaryDirectory() as directory:
            for index, desc in enumerate(cases):
                with self.subTest(desc=desc):
                    profile = build_profile('发生交通事故。'+desc+'。医疗费3200元，有医疗费票据。', role='claimant')
                    record = self.engine(directory).run('pending-'+str(index), Role.CLAIMANT, profile, 3200, approved=True)
                    self.assertEqual(record.state, TaskState.NEEDS_INFO)
                    self.assertIsNone(record.assessment)
                    self.assertEqual([a.kind for a in record.artifacts], ['need_info'])
                    view = build_view(record)
                    self.assertIsNone(view['understanding']['responsibility_ratio'])
                    self.assertTrue(view['understanding']['responsibility_review']['questions'])

    def test_consistent_descriptions_and_explicit_percent(self):
        for text, role, ratio in [
            ('被告全责，原告无责任', 'judge', 1),
            ('我主要责任，对方次要责任', 'claimant', .3),
            ('对方主要责任，我次要责任', 'claimant', .7),
            ('双方同等责任', 'judge', .5),
            ('被告主要责任，明确被告承担80%', 'judge', .8),
            ('我承担80%的责任', 'defendant', .8),
            ('我承担20%的责任', 'claimant', .8),
        ]:
            with self.subTest(text=text):
                review = review_responsibility(text, CAUSE, role)
                self.assertAlmostEqual(review['ratio'], ratio)
                self.assertTrue(review['snippets'])
                self.assertIn('尚未核对', review['basis'])

    def test_clarification_replaces_old_conflict_only_when_marked(self):
        text = '对方全责。我全责。'
        self.assertIsNone(review_responsibility(text, CAUSE, 'claimant')['ratio'])
        review = review_responsibility(text+'【责任澄清】被告承担80%，原告承担20%。', CAUSE, 'claimant')
        self.assertEqual(review['ratio'], .8)

    def test_zero_fault_is_not_automatically_zero_compensation(self):
        with tempfile.TemporaryDirectory() as directory:
            profile = build_profile('交通事故，我骑电动车，对方开车。我全责，对方无责任，医疗费3200元，有医疗费票据。', role='claimant')
            self.assertFalse(profile.extra['claim_has_no_basis'])
            record = self.engine(directory).run('zero-fault', Role.CLAIMANT, profile, 3200, approved=True)
            self.assertEqual(record.state, TaskState.NEEDS_INFO)
            self.assertIsNone(record.assessment)
            self.assertIn('零过错不能直接推定零赔偿', record.extra['summary'])
            self.assertFalse(any(a.kind == 'document' for a in record.artifacts))

    def test_denial_and_numeric_statement_cannot_silently_override_each_other(self):
        self.assertIsNone(review_responsibility('被告全责，被告承担70%', CAUSE, 'judge')['ratio'])
        self.assertIsNone(review_responsibility('被告承担120%', CAUSE, 'judge')['ratio'])

    def test_model_cannot_fill_missing_responsibility_or_proof(self):
        payload = dict(cause=CAUSE, responsibility_ratio=1,
                       claim_items={'医疗费': 3200}, evidence=[{'name': '医疗费票据', 'have_material': True}])
        profile = profile_from_payload(payload, '发生交通事故，医疗费3200元，还没有医疗费票据。', [])
        self.assertIsNone(profile.extra['responsibility_review']['ratio'])
        self.assertNotIn('医疗费票据', profile.extra['held_evidence'])
        self.assertIn('医疗费票据', profile.missing_evidence)
        self.assertNotIn('医疗费', profile.claim_items)

    def test_model_amounts_are_finite_and_located(self):
        for wrong in [float('nan'), float('inf'), -100, True, 999999]:
            profile = profile_from_payload(dict(cause=CAUSE, claim_items={'误工费': wrong}),
                                           '交通事故发生于2026年，误工费待确认。', [])
            self.assertNotIn('误工费', profile.claim_items)
            self.assertIn('误工费', profile.extra['rejected_model_amounts'])
        profile = profile_from_payload(dict(cause=CAUSE, claim_items={'医疗费': 9999}),
                                       '对方全责，医疗费3200元，有医疗费票据。', [])
        self.assertEqual(profile.claim_items['医疗费'], 3200)

    def test_amount_does_not_borrow_another_item_or_date(self):
        self.assertNotIn('医疗费', extract_amounts('医疗费' + '9' * 400 + '元。', CAUSE))
        for desc in ['医疗费待确认，护理费900元。', '医疗费发生于2026年。', '医疗费按30天计算。']:
            self.assertNotIn('医疗费', extract_amounts(desc, CAUSE))
            profile = profile_from_payload(dict(cause=CAUSE, claim_items={'医疗费': 900}), desc, [])
            self.assertNotIn('医疗费', profile.claim_items)

    def test_conflicting_amounts_stop_and_can_be_clarified(self):
        desc = '交通事故，对方全责，医疗费3200元。医疗费5000元。有医疗费票据。'
        with tempfile.TemporaryDirectory() as directory:
            engine = self.engine(directory)
            record = engine.run('amount-conflict', Role.CLAIMANT, build_profile(desc, role='claimant'), 5000)
            self.assertEqual(record.state, TaskState.NEEDS_INFO)
            self.assertIsNone(record.assessment)
            clarified = build_profile(desc+'【金额澄清】医疗费合计5000元。', role='claimant')
            self.assertEqual(clarified.claim_items['医疗费'], 5000)
            self.assertFalse(clarified.extra['amount_conflicts'])

    def test_unsupported_project_is_retained_in_model_path(self):
        profile = profile_from_payload(dict(cause=CAUSE, claim_items={'医疗费': 3200}),
                                       '对方全责，医疗费3200元，有医疗费票据，后续治疗费5000元没有医嘱。', [])
        self.assertIn('后续治疗费', profile.extra['unrecognized_claims'])
        self.assertIn('医疗费票据', profile.extra['held_evidence'])

    def test_synthetic_samples_cannot_justify_individual_outcome_or_negotiation_cap(self):
        profile = build_profile('对方全责，交通事故医疗费3200元，有医疗费票据。', role='claimant')
        cases = [CaseRecord(case_id=str(i), court='演示法院', year=2025, region='浙江省',
                            case_type=CAUSE, dispute='测试', holding='测试', amounts={'合计': v}, synthetic=True)
                 for i, v in enumerate([2000, 2400, 2800, 3000])]
        assessment = build_assessment(2500, 3200, cases)
        self.assertFalse(assessment.expectation_supported)
        for role in (Role.CLAIMANT, Role.DEFENDANT, Role.JUDGE):
            strategies = build_strategies(profile, assessment, {}, role=role)
            self.assertFalse(any('锚定' in s.action or '参照上限' in s.action for s in strategies))
            summary = render_summary(profile, assessment, strategies, role=role)
            first = summary.splitlines()[0]
            self.assertNotIn('诉求偏高', first)
            self.assertNotIn('合理范围', first)
            self.assertIn('仅展示检索和统计流程', summary)

    def test_scaled_estimate_review_and_partial_claim(self):
        with tempfile.TemporaryDirectory() as directory:
            engine = self.engine(directory)
            desc = '交通事故，被告承担50%，医疗费3200元，有医疗费票据。'
            record = engine.run('scaled', Role.CLAIMANT, build_profile(desc, role='claimant'), 2000)
            matches = [f for f in record.findings if f.category == '诉求超过当前已覆盖估算']
            self.assertTrue(matches)
            self.assertIn('1600', matches[0].detail)
            report = '\n'.join(a.body for a in record.artifacts)
            self.assertNotIn('元为底线', report)
            self.assertNotIn('元为可接受上限', report)
            record = engine.run('partial', Role.CLAIMANT, build_profile(desc+'后续治疗费5000元。', role='claimant'), 7000)
            self.assertFalse(any(f.category == '诉求超过当前已覆盖估算' for f in record.findings))
            self.assertIn('整体金额', record.extra['summary'])


if __name__ == '__main__':
    unittest.main()
