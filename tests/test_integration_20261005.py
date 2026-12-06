"""真实缺口回归：事件日期、文书总额、公开资料与金额计算隔离。"""
from datetime import date
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from anli.collection import CollectionService, write_json
from anli.documents import render_complaint, _claimed_items
from anli.models import Role
from anli.orchestrator import Orchestrator
from anli.published_cases import PublishedCaseStore
from anli.scenarios import car_accident_profile, car_accident_expectation
from anli.state import StateStore
from anli.stores import CaseStore, LawStore
from anli.tools_builtin import _calc_limitation, infer_case_date

ROOT = Path(__file__).resolve().parent.parent
DAY = date(2026, 10, 5)


class DateAndComplaintTest(unittest.TestCase):
    def test_purchase_date_does_not_replace_accident(self):
        text = '2020年5月1日购买电动车，2026年6月10日发生事故，2026年6月20日出院'
        self.assertEqual(infer_case_date(text, DAY), '2026-06-10')

    def test_document_date_is_not_accident(self):
        self.assertIsNone(infer_case_date('2026年6月20日收到事故认定书', DAY))

    def test_ambiguous_year_is_not_guessed(self):
        self.assertIsNone(infer_case_date('6月10号被撞', DAY))
        self.assertIsNone(infer_case_date('2025年5月1日发生事故，2026年6月1日又发生事故', DAY))

    def test_unknown_start_has_no_deadline(self):
        result = _calc_limitation('消费维权', today=DAY)
        self.assertIsNone(result['deadline'])
        self.assertIsNone(result['remaining_days'])

    def test_event_date_needs_legal_start_confirmation(self):
        result = _calc_limitation('交通事故人身损害赔偿', today=DAY, description='2026年6月10日发生事故')
        self.assertEqual(result['deadline'], '2029-06-10')
        self.assertFalse(result['confirmed'])
        self.assertIsNone(result['remaining_days'])

    def test_confirmed_start_advances_calendar_year(self):
        result = _calc_limitation('消费维权', today=DAY, start_date='2024-02-29', start_confirmed=True)
        self.assertEqual(result['deadline'], '2027-02-28')
        self.assertIsInstance(result['remaining_days'], int)

    def test_complaint_does_not_turn_expectation_into_unexplained_total(self):
        profile = car_accident_profile()
        engine = Orchestrator(LawStore.load(ROOT/'data/laws.seed.json'), CaseStore.load(ROOT/'data/cases.seed.json'), StateStore())
        record = engine.run(task_id='sum-check', role=Role.CLAIMANT, profile=profile, expectation=12000)
        body = render_complaint(profile, record.assessment)
        self.assertIn('损失合计 6,600 元', body)
        self.assertIn('期望为 12,000 元', body)
        self.assertEqual(sum(_claimed_items(profile).values()), 6600)


class CollectionIntegrationTest(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.service = CollectionService(Path(self.temporary.name), ROOT)

    def test_seed_is_available_and_filterable_without_running_crawler(self):
        records = self.service.library()
        configured = json.loads((ROOT/'data/cases.collected.seed.json').read_text(encoding='utf-8'))
        self.assertEqual({c['case_id'] for c in records}, {c['case_id'] for c in configured})
        self.assertGreaterEqual(len(records), 20)
        self.assertTrue(all(c['human_verified'] is False for c in records))
        hit = records[0]['case_name']
        self.assertTrue(self.service.library(hit))
        self.assertEqual(self.service.library('不存在的检索内容xyz'), [])

    def test_user_cannot_supply_url_or_local_path_as_source(self):
        for selected in (['http://127.0.0.1/'], ['../secret'], ['999'], [0], []):
            with self.subTest(selected=selected), self.assertRaises(ValueError):
                self.service.start(selected)
        self.assertFalse(self.service.jobs.exists())

    def test_repeat_import_deduplicates_and_refuses_invalid_tier(self):
        before = len(self.service.library())
        original = self.service.library()[0]
        self.assertEqual(self.service._merge([original], 'a'*12), 0)
        malicious = dict(original, case_id='invalid-new', human_verified=True)
        self.assertEqual(self.service._merge([malicious], 'a'*12), 0)
        self.assertEqual(len(self.service.library()), before)

    def test_restart_marks_running_job_interrupted(self):
        task = 'a'*12
        write_json(self.service.jobs/task/'job.json', {'id': task, 'state': 'RUNNING', 'message':'running'})
        self.assertEqual(self.service.job(task)['state'], 'INTERRUPTED')
        self.assertIsNone(self.service.job('../other'))

    def test_second_job_is_queued_while_first_runs(self):
        self.service.active = 'b'*12
        queued = self.service.start(['0'])
        self.assertEqual(queued['state'], 'QUEUED')
        self.assertEqual(len(self.service.pending), 1)
        self.assertEqual(self.service.active, 'b'*12)

    def test_failed_process_cannot_be_reported_as_success(self):
        task = 'a'*12
        output = self.service.jobs/task
        write_json(output/'job.json', {'id':task, 'state':'RUNNING'})
        self.service.active = task
        with patch('anli.collection.subprocess.Popen') as launch:
            launch.return_value.wait.return_value = 1
            self.service._run(task, Path('python'), 'auto', False)
        self.assertEqual(self.service.job(task)['state'], 'FAILED')
        self.assertIsNone(self.service.active)

    def test_new_reference_records_do_not_change_money(self):
        def run(store, identifier):
            engine = Orchestrator(law_store=LawStore.load(ROOT/'data/laws.seed.json'),
                case_store=CaseStore.load(ROOT/'data/cases.seed.json'), state_store=StateStore(), published_store=store)
            record = engine.run(task_id=identifier, role=Role.CLAIMANT,
                profile=car_accident_profile(), expectation=car_accident_expectation())
            return record, engine.render_report(record)
        plain, _ = run(PublishedCaseStore(), 'reference-off')
        with_data, report = run(self.service.published_store(PublishedCaseStore()), 'reference-on')
        self.assertEqual(plain.assessment.legal_cap, with_data.assessment.legal_cap)
        for name in ('case_low', 'case_median', 'case_high', 'sample_size', 'likely_low', 'likely_high'):
            self.assertEqual(getattr(plain.assessment, name), getattr(with_data.assessment, name))
        self.assertIn('字段待人工核对', report)
