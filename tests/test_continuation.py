"""端口恢复、条件金额、修订留痕及工作副本回归；只用虚构数据。"""
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import queue
import tempfile
import threading
import unittest
from unittest.mock import patch, Mock

from anli import web
from anli.insurance import calculate, render
from anli.intake import build_profile
from anli.models import Role, CriticFinding, Severity, AgentResult
from anli.orchestrator import Orchestrator
from anli.state import StateStore
from anli.stores import LawStore, CaseStore
from anli.workspace import WorkStore, changes_between
from anli.reasoning import build_issues
from anli.models import Citation
from tools.launch import healthy, discover
from anli.atomic import replace
from anli.models import TaskState
from anli import atomic

ROOT = Path(__file__).resolve().parents[1]
CTX = {'事故日期':'2026-06-10', '事故范围':'单车单受害人', '受害人身份':'车外第三者',
       '交强险':'有效', '被保险机动车有责':'是', '特殊争议':'无',
       '交强险外赔偿比例':'30', '同范围已付金额':'0', '商业险合同已核对':'否'}


class ContinuationTest(unittest.TestCase):
    def test_windows_sharing_error_retries_and_keeps_valid_checkpoint(self):
        error = PermissionError('文件正被读取')
        error.winerror = 32
        with tempfile.TemporaryDirectory() as directory:
            store = StateStore(Path(directory))
            store.save('test', TaskState.RECEIVED, {'value':1})
            original = atomic.os.replace
            with patch.object(atomic.os, 'replace', side_effect=[error, error, None]) as operation, patch.object(atomic.time, 'sleep'):
                def retry_then_replace(source, target):
                    if operation.call_count < 3:
                        raise error
                    original(source, target)
                operation.side_effect = retry_then_replace
                store.save('test', TaskState.DELIVERED, {'value':2})
                self.assertEqual(operation.call_count, 3)
            self.assertEqual(StateStore(Path(directory)).load('test')['payload']['value'], 2)
            self.assertFalse(list(Path(directory).glob('*.tmp')))

    def test_persistent_write_failure_is_bounded_and_preserves_old_checkpoint(self):
        error = PermissionError('文件一直被占用')
        error.winerror = 5
        with tempfile.TemporaryDirectory() as directory:
            store = StateStore(Path(directory))
            store.save('test', TaskState.RECEIVED, {'value':1})
            with patch.object(atomic.os, 'replace', side_effect=error) as operation, patch.object(atomic.time, 'sleep'):
                with self.assertRaises(PermissionError):
                    store.save('test', TaskState.DELIVERED, {'value':2})
                self.assertEqual(operation.call_count, 6)
            self.assertEqual(StateStore(Path(directory)).load('test')['payload']['value'], 1)
            self.assertFalse(list(Path(directory).glob('*.tmp')))

    def test_launcher_uses_recorded_port_and_rejects_other_project(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            class Handler(BaseHTTPRequestHandler):
                def do_GET(self):
                    body = json.dumps({'code':0, 'data_dir':str(root), 'version':'0.7.0'}).encode()
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(body)
                def log_message(self, *args):
                    pass
            server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                url = f'http://127.0.0.1:{server.server_port}'
                (root/'state').mkdir()
                (root/'state/service.json').write_text(json.dumps({'url':url, 'pid':99999}), encoding='utf-8')
                self.assertEqual(discover(root, 8765), url)
                self.assertFalse(healthy(url, root/'other-project'))
            finally:
                server.shutdown()
                server.server_close()
                thread.join()

    def test_launcher_never_probes_external_or_credential_urls(self):
        for url in ['https://example.org', 'http://example.org', 'http://user:secret@127.0.0.1:8765', 'http://127.0.0.1:8765?token=secret', None]:
            self.assertFalse(healthy(url))

    def test_empty_negative_nonfinite_loss_does_not_become_zero_payment(self):
        for items in [{}, {'医疗费':-1}, {'医疗费':float('nan')}, {'医疗费':float('inf')}, {'医疗费':True}]:
            result = calculate(items, CTX, .3)
            self.assertEqual(result['status'], 'pending')
            self.assertNotIn('outstanding', result)

    def test_fault_ratio_must_be_valid_even_for_direct_call(self):
        for ratio in [float('nan'), float('inf'), -1, 2, True]:
            self.assertEqual(calculate({'医疗费':40000}, CTX, ratio)['status'], 'pending')

    def test_formula_and_paid_scope_are_visible(self):
        result = calculate({'医疗费':40000}, dict(CTX, **{'商业险合同已核对':'是', '商业险本次可用限额':'4000', '同范围已付金额':'2000'}), .3)
        text = render(result)
        self.assertIn('22000 元 × 已确认赔偿比例 30% = 6600 元', text)
        self.assertIn('扣除既付前', text)
        self.assertIn('22600', text)

    def test_order_alone_is_not_refund_entitlement(self):
        profile = build_profile('【虚构测试】网购自用手机价款2999元，我有订单截图，要求退款。')
        engine = Orchestrator(LawStore.load(ROOT/'data/laws.seed.json'), CaseStore.load(ROOT/'data/cases.seed.json'), StateStore())
        record = engine.run('refund-pending-test', Role.CLAIMANT, profile, 2999)
        self.assertTrue(record.assessment.provisional)
        self.assertFalse(record.assessment.conclusion_ready)
        self.assertIn('不能直接认定应退款', record.assessment.pending_reason)
        self.assertNotIn('保险条件尚未核对', engine.render_report(record))

    def test_layered_report_does_not_revert_to_total_times_fault(self):
        block = '【保险信息】\n'+'\n'.join(k+'：'+v for k, v in CTX.items())
        profile = build_profile('虚构测试：交通事故对方次要责任，被告承担30%，原告承担70%。医疗费40000元，有医疗费票据。'+block)
        self.assertNotIn('书面合同', profile.available_evidence)
        engine = Orchestrator(LawStore.load(ROOT/'data/laws.seed.json'), CaseStore.load(ROOT/'data/cases.seed.json'), StateStore())
        record = engine.run('layered-report-calc-test', Role.CLAIMANT, profile, 30000, approved=True)
        calc = next(a.body for a in record.artifacts if a.kind == 'calculation')
        self.assertIn('24600', calc)
        self.assertNotIn('12,000', calc)
        self.assertNotIn('再乘以责任比例', calc)

    def test_demo_case_is_never_authority_in_issue_table(self):
        profile = build_profile('交通事故对方全责。医疗费3200元，有医疗费票据。')
        citations = [Citation('case', 'demo', '演示案', '医疗费', True, 'synthetic'),
                     Citation('law', 'law', '已核对条文', '医疗费', True, 'authoritative')]
        issues = build_issues(profile, citations)
        self.assertEqual([a['id'] for a in issues[0]['authorities']], ['law'])

    def test_wrong_revision_id_cannot_apply_to_similar_issue(self):
        finding = CriticFinding('诉求超过当前已覆盖估算', Severity.MEDIUM, '金额差额尚待解释', '规则')
        changes = [{'target':'wrong-id', 'category':finding.category, 'action':'fixed', 'verified':True, 'applied':True, 'edits':[{}]}]
        debate = [AgentResult(agent='claimant', status='ok', summary='原观点', bullets=['谈判锚点'])]
        Orchestrator._apply_changes([finding], changes, debate, Mock())
        self.assertFalse(changes[0]['applied'])
        self.assertFalse(changes[0]['verified'])
        self.assertNotIn('edits', changes[0])
        self.assertEqual(debate[0].bullets, ['谈判锚点'])

    def test_revision_id_maps_one_issue_and_repeated_proposal_is_not_new_edit(self):
        finding = CriticFinding('诉求超过当前已覆盖估算', Severity.MEDIUM, '金额差额尚待解释', '规则')
        debate = [AgentResult(agent='claimant', status='ok', summary='原观点', bullets=['谈判锚点'])]
        def proposal():
            return [{'target':finding.finding_id, 'category':finding.category, 'action':'fixed'}]
        first = proposal()
        Orchestrator._apply_changes([finding], first, debate, Mock())
        self.assertTrue(first[0]['applied'])
        self.assertEqual(first[0]['edits'][0]['before'], ['谈判锚点'])
        second = proposal()
        Orchestrator._apply_changes([finding], second, debate, Mock())
        self.assertFalse(second[0]['applied'])
        self.assertFalse(finding.resolved)

    def test_removed_item_remains_in_supplement_diff(self):
        before = {'item_findings':[{'item':'护理费', 'status':'supported', 'counted':900, 'basis':'有材料'}]}
        result = changes_between(before, {'item_findings':[]})
        self.assertEqual(result['items'][0]['after_status'], '本轮未列入')
        self.assertEqual(result['items'][0]['before_amount'], 900)

    def test_empty_draft_is_saved_explicitly(self):
        with tempfile.TemporaryDirectory() as directory:
            store = WorkStore(Path(directory))
            first = store.save('fictional', {'version':0, 'actions':{}}, '原报告')
            self.assertFalse(first['draft_saved'])
            second = store.save('fictional', {'version':1, 'draft':''}, '原报告')
            self.assertTrue(second['draft_saved'])
            self.assertEqual(store.load('fictional')['draft'], '')

    def test_offline_run_never_announces_model_call(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(web, 'ROOT', Path(directory)), patch.dict(web.os.environ, {'ANLI_DISABLE_LLM':'1', 'ANLI_DISABLE_WEB':'1'}):
            task = 'offline-announcement-test'
            events = queue.Queue()
            web.TASKS[task] = {'events':events, 'record':None}
            try:
                web._run_task(task_id=task, description='虚构测试：交通事故对方全责。医疗费3200元，有医疗费票据。', role='claimant', expectation=3200, evidence_names=[])
                self.assertIsNotNone(web.TASKS[task]['record'])
                states = []
                while not events.empty():
                    event = events.get_nowait()
                    if event and event.type == 'llm_state':
                        states.append(event.payload['status'])
                self.assertNotIn('calling', states)
            finally:
                web.TASKS.pop(task, None)


if __name__ == '__main__':
    unittest.main()
