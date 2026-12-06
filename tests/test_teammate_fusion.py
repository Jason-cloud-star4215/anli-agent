"""Regression coverage for the selective teammate merge and uncertainty."""
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest

from anli.intake import extract_amounts, extract_amount_candidates, build_profile
from anli.models import Role, TaskState
from anli.orchestrator import Orchestrator
from anli.state import StateStore
from anli.stores import LawStore, CaseStore
from anli.tools_builtin import infer_case_date, _calc_limitation

ROOT = Path(__file__).resolve().parents[1]
CAUSE = '交通事故人身损害赔偿'

class SelectiveMergeTest(unittest.TestCase):
    def test_spaced_collision_date_is_reference_only(self):
        text = '2026年6月10号我骑电动车被一辆小轿车撞了。'
        self.assertEqual(infer_case_date(text, date(2026,10,7)), '2026-06-10')
        result = _calc_limitation(CAUSE, description=text, today=date(2026,10,7))
        self.assertFalse(result['confirmed'])
        self.assertIsNone(result['remaining_days'])

    def test_uncertain_or_unrelated_date_is_not_guessed(self):
        for text in ['6月10号被一辆车撞了。', '如果2026年6月10日被车撞了。',
                     '2026年6月10日没有被车撞。', '2026年6月10日并未发生事故。',
                     '2026年6月10日购车，后来被撞了。', '2026年6月10日买车后被车撞了。',
                     '2026年6月10日被撞，2026年7月10日又被撞。', '2027年6月10日被撞。',
                     '2026年2月30日被撞。']:
            with self.subTest(text=text):
                self.assertIsNone(infer_case_date(text, date(2026,10,7)))

    def test_chinese_and_financial_numbers(self):
        for raw, expected in [('三千二百',3200),('叁仟贰佰',3200),('两万三千二百',23200),
                              ('一千零二',1002),('十二',12),('二百五十',250),('三点二',3.2)]:
            with self.subTest(raw=raw):
                self.assertEqual(extract_amounts('医疗费'+raw+'元，交通费二百元。', CAUSE), {'医疗费':expected,'交通费':200})

    def test_chinese_units_dates_negation_and_other_item_are_not_borrowed(self):
        for text in ['医疗费三千二元。', '医疗费三二百元。', '医疗费按三十天计算。',
                     '医疗费三十%。', '医疗费待确认，护理费九百元。',
                     '医疗费不是三千二百元。', '假设医疗费三千二百元。']:
            with self.subTest(text=text):
                self.assertNotIn('医疗费', extract_amounts(text, CAUSE))

    def test_mixed_number_conflict_still_stops_and_can_be_clarified(self):
        text = '交通事故，对方全责，医疗费三千二百元。医疗费5000元。有医疗费票据。'
        self.assertEqual(extract_amount_candidates(text, CAUSE)['医疗费'], [5000,3200])
        with tempfile.TemporaryDirectory() as directory:
            engine = Orchestrator(law_store=LawStore.load(ROOT/'data/laws.seed.json'),
                                  case_store=CaseStore.load(ROOT/'data/cases.seed.json'), state_store=StateStore(Path(directory)))
            record = engine.run('cn-conflict', Role.CLAIMANT, build_profile(text, role='claimant'), 5000)
            self.assertEqual(record.state, TaskState.NEEDS_INFO)
            self.assertIsNone(record.assessment)
        self.assertEqual(extract_amounts(text+'【金额澄清】医疗费合计五千元。', CAUSE)['医疗费'], 5000)

    def test_administrative_complete_articles_remain_outside_civil_search(self):
        store = LawStore.load(ROOT/'data/laws.seed.json')
        for identity, phrase in [('xzfy-1','最长不得超过一年'), ('xzcf-1','有权依法提出赔偿要求')]:
            row = store.get(identity)
            self.assertTrue(row.verified)
            self.assertIn(phrase, row.text)
            self.assertEqual(row.domain, 'administrative')
        self.assertFalse(any(r.domain == 'administrative' for r in store.search(['行政复议','行政处罚'], limit=30)))
