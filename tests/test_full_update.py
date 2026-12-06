"""内容正确性回归：分层、反证、人工核验、工作副本及真实IPC。全部使用虚构数据。"""
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from anli.insurance import calculate, parse_context
from anli.intake import build_profile, extract_expectation
from anli.materials import parse_material, load_facts
from anli.models import Role, TaskState, CriticFinding, Severity, AgentResult
from anli.orchestrator import Orchestrator
from anli.reasoning import audit_profile
from anli.state import StateStore
from anli.stores import LawStore, CaseStore
from anli.web import build_view
from anli.workspace import WorkStore, action_id, changes_between
from anli.case_search import search
from anli.case_review import CaseReviewService
from anli.external_sources import ExternalSources
from anli.collection import CollectionService, write_json
from tools.mcp_server import Server

ROOT = Path(__file__).resolve().parents[1]
CTX = {'事故日期':'2026-06-10', '事故范围':'单车单受害人', '受害人身份':'车外第三者',
       '交强险':'有效', '被保险机动车有责':'是', '特殊争议':'无', '交强险外赔偿比例':'30',
       '同范围已付金额':'0', '商业险合同已核对':'否'}


def block(ctx=CTX):
    return '【保险信息】\n'+'\n'.join(k+'：'+v for k, v in ctx.items())


def engine():
    return Orchestrator(LawStore.load(ROOT/'data/laws.seed.json'), CaseStore.load(ROOT/'data/cases.seed.json'), StateStore())


class InsuranceTest(unittest.TestCase):
    def test_compulsory_first_avoids_multiplying_all_loss(self):
        result = calculate({'医疗费':40000}, CTX, .3)
        self.assertEqual(result['compulsory'], 18000)
        self.assertEqual(result['residual_liability'], 6600)
        self.assertEqual(result['outstanding'], 24600)
        self.assertNotEqual(result['outstanding'], 40000*.3)

    def test_each_limit_is_separate(self):
        result = calculate({'医疗费':20000, '营养费':1000, '护理费':100000, '财产损失':5000}, CTX, .3)
        self.assertEqual(result['compulsory'], 120000)
        self.assertEqual(result['residual_liability'], 1800)

    def test_no_fault_is_not_no_insurance_payment(self):
        ctx = dict(CTX, **{'被保险机动车有责':'否', '交强险外赔偿比例':'0'})
        result = calculate({'医疗费':3200}, ctx, 0)
        self.assertEqual(result['outstanding'], 1800)
        self.assertEqual(result['residual_liability'], 0)

    def test_commercial_contract_and_paid_amount_are_separate(self):
        ctx = dict(CTX, **{'商业险合同已核对':'是', '商业险本次可用限额':'4000', '同范围已付金额':'2000'})
        result = calculate({'医疗费':40000}, ctx, .3)
        self.assertEqual(result['commercial'], 4000)
        self.assertEqual(result['tortfeasor'], 2600)
        self.assertEqual(result['outstanding'], 22600)

    def test_unknown_contract_does_not_assign_insurer_amount(self):
        result = calculate({'医疗费':40000}, CTX, .3)
        self.assertIsNone(result['commercial'])
        self.assertIsNone(result['tortfeasor'])

    def test_invalid_or_unresolved_conditions_stop(self):
        changes = [{'事故日期':'2019-01-01'}, {'事故日期':'2099-01-01'}, {'事故范围':'多车或多人'},
                   {'受害人身份':'本车人员'}, {'交强险':'未知'}, {'特殊争议':'有'},
                   {'交强险外赔偿比例':'NaN'}, {'同范围已付金额':'-1'}, {'被保险机动车有责':'否'}]
        for change in changes:
            with self.subTest(change=change):
                result = calculate({'医疗费':40000}, dict(CTX, **change), .3)
                self.assertEqual(result['status'], 'pending')
                self.assertNotIn('outstanding', result)
                self.assertTrue(result['questions'])

    def test_zero_fault_pipeline_lifts_guard_only_when_context_complete(self):
        ctx = dict(CTX, **{'被保险机动车有责':'否', '交强险外赔偿比例':'0'})
        profile = build_profile('交通事故我骑电动车被撞，我全责，对方无责任。医疗费3200元，有医疗费票据。'+block(ctx), role='claimant')
        record = engine().run('zero-layered', Role.CLAIMANT, profile, 3200)
        self.assertNotEqual(record.state, TaskState.NEEDS_INFO)
        self.assertEqual(record.assessment.legal_cap, 1800)
        self.assertNotIn('本案不产生赔偿责任', engine().render_report(record))

    def test_pipeline_total_summary_and_document_use_same_layered_estimate(self):
        text = '交通事故对方次要责任，明确被告承担30%，我承担70%。医疗费40000元，有医疗费票据。'+block()
        profile = build_profile(text, role='claimant')
        record = engine().run('insurance-e2e', Role.CLAIMANT, profile, 30000, approved=True)
        self.assertEqual(record.assessment.legal_cap, 24600)
        self.assertFalse(record.assessment.calculation_pending)
        report = engine().render_report(record)
        self.assertIn('24600', report)
        self.assertNotIn('当前版本未完成交强险', report)

    def test_insurance_numbers_are_not_user_expectation(self):
        self.assertEqual(extract_expectation('交通事故。'+block()), 0)
        self.assertEqual(extract_expectation('对方赔偿比例30%。'), 0)


class FactTest(unittest.TestCase):
    def test_fraud_requires_elements_not_just_two_files(self):
        profile = build_profile('网购自用，手机价款99元，我有订单截图、聊天记录、商品宣传页面，要求退一赔三。购买前已告知是翻新机。')
        audit_profile(profile)
        self.assertNotIn('惩罚性赔偿', profile.claim_items)
        self.assertEqual(profile.extra['fraud_review']['conditional_punitive'], 500)
        self.assertTrue(profile.extra['fraud_review']['counter_evidence'])
        self.assertTrue(any(e['status'] == '未说明' for e in profile.extra['fraud_review']['elements']))

    def test_same_item_total_conflict_stops_item_not_other_invoice(self):
        with tempfile.TemporaryDirectory() as directory:
            p = Path(directory)/'费用.txt'
            p.write_text('医疗费合计3200元。', encoding='utf-8')
            facts = parse_material(p)
            profile = build_profile('交通事故对方全责，医疗费5000元，有医疗费票据。', material_facts=[facts])
            audit_profile(profile)
            self.assertNotIn('医疗费', profile.claim_items)
            self.assertEqual(profile.extra['contradictions'][0]['material_amount'], 3200)
            self.assertIn('第1段', profile.extra['contradictions'][0]['locator'])
            p.write_text('本张医疗费3200元。', encoding='utf-8')
            profile = build_profile('交通事故对方全责，医疗费5000元，有医疗费票据。', material_facts=[parse_material(p)])
            audit_profile(profile)
            self.assertFalse(profile.extra['contradictions'])

    def test_material_responsibility_conflict_cannot_be_approved_away(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'认定.txt'
            path.write_text('事故责任认定书：被告承担20%，原告承担80%。', encoding='utf-8')
            profile = build_profile('交通事故对方全责，医疗费3200元，有医疗费票据。', material_facts=[parse_material(path)], role='claimant')
            record = engine().run('contradicted-responsibility', Role.CLAIMANT, profile, 3200, approved=True)
            self.assertEqual(record.state, TaskState.NEEDS_INFO)
            self.assertIsNone(record.assessment)
            self.assertIn('材料', record.extra['summary'])

    def test_source_excerpt_is_redacted_and_roundtrips(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'note.txt'
            path.write_text('手机号13812345678。医疗费合计3200元。', encoding='utf-8')
            fact = parse_material(path)
            loaded = load_facts([fact.to_dict()])[0]
            self.assertTrue(loaded.snippets)
            self.assertNotIn('13812345678', json.dumps(loaded.to_dict()))
            self.assertEqual(loaded.amounts, fact.amounts)

    def test_local_chinese_ocr_real_fixture(self):
        if sys.platform != 'win32':
            self.skipTest('Windows OCR only')
        from PIL import Image, ImageDraw, ImageFont
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)/'ocr.png'
            im = Image.new('RGB', (1100,260), 'white')
            ImageDraw.Draw(im).text((30,45), '医疗费合计3200元，事故日期2026年6月10日',
                                   font=ImageFont.truetype('C:/Windows/Fonts/msyh.ttc', 42), fill='black')
            im.save(path)
            fact = parse_material(path)
            self.assertTrue(fact.parsed, fact.reason)
            self.assertIn(3200, fact.amounts)
            self.assertTrue(any('图片1' in s['locator'] for s in fact.snippets))


class RevisionTest(unittest.TestCase):
    def test_model_fixed_claim_cannot_resolve_multiple_findings(self):
        findings = [CriticFinding('同类别', Severity.HIGH, '缺原件A', '来源'), CriticFinding('同类别', Severity.HIGH, '缺原件B', '来源')]
        changes = [{'category':'同类别', 'action':'fixed', 'verified':True, 'detail':'已经解决'}]
        Orchestrator._apply_changes(findings, changes)
        self.assertFalse(any(f.resolved for f in findings))
        self.assertFalse(changes[0]['verified'])

    def test_detected_again_reopens_previously_resolved_issue(self):
        old = CriticFinding('证据', Severity.HIGH, '原件不明', '原文', resolved=True)
        merged = Orchestrator._merge_findings([old], [CriticFinding('证据', Severity.HIGH, '原件不明', '原文')])
        self.assertEqual(len(merged), 1)
        self.assertFalse(merged[0].resolved)


class WorkTest(unittest.TestCase):
    def test_persists_status_versions_and_prevents_stale_overwrite(self):
        with tempfile.TemporaryDirectory() as directory:
            store = WorkStore(Path(directory))
            actions = [{'action':'申请病历'}]
            key = action_id(actions[0])
            saved = store.save('case1', {'version':0, 'draft':'工作稿13812345678', 'actions':{key:{'status':'doing', 'note':'已申请'}}}, '原报告', actions)
            self.assertEqual(saved['version'], 1)
            self.assertEqual(saved['original_report'], '原报告')
            self.assertNotIn('13812345678', saved['draft'])
            self.assertEqual(WorkStore(Path(directory)).load('case1')['actions'][key]['status'], 'doing')
            with self.assertRaises(FileExistsError):
                store.save('case1', {'version':0, 'draft':'不能覆盖'}, '原报告', actions)
            second = store.save('case1', {'version':1, 'draft':'修订二'}, '原报告', actions)
            self.assertEqual(second['history'][-1]['draft'], saved['draft'])

    def test_unknown_action_and_path_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            store = WorkStore(Path(directory))
            with self.assertRaises(ValueError):
                store.load('../escape')
            with self.assertRaises(ValueError):
                store.save('case1', {'version':0, 'actions':{'fake':{'status':'done'}}})

    def test_supplement_diff_gives_changed_item_and_reason(self):
        before = {'state':'NEEDS_EVIDENCE', 'item_findings':[{'item':'医疗费', 'status':'unsupported', 'counted':0}]}
        after = {'state':'DELIVERED', 'item_findings':[{'item':'医疗费', 'status':'supported', 'counted':3200, 'basis':'已补票据'}]}
        diff = changes_between(before, after)
        self.assertEqual(diff['items'][0]['after_amount'], 3200)
        self.assertEqual(diff['items'][0]['reason'], '已补票据')


class RetrievalTest(unittest.TestCase):
    def test_issue_query_matches_topic_and_explains_difference(self):
        records = [{'case_id':'one', 'cause':'交通事故人身损害赔偿', 'facts':'交强险先赔', 'holding':'机动车承担责任'},
                   {'case_id':'two', 'cause':'消费维权', 'facts':'退款', 'holding':'合同解除'}]
        result = search(records, '保险赔付 误工损失', '交通事故人身损害赔偿')
        self.assertEqual(len(result), 1)
        self.assertIn('保险赔付', result[0]['comparison']['shared_topics'])
        self.assertTrue(result[0]['comparison']['different'])
        self.assertFalse(search(records, '保险赔付', '交通事故人身损害赔偿', '浙江省'))

    def test_interrupted_job_resumes_only_incomplete_source(self):
        with tempfile.TemporaryDirectory() as directory:
            service = CollectionService(Path(directory), ROOT)
            selected = service.sources()[:2]
            job = 'a'*12
            write_json(service.jobs/job/'job.json', {'id':job, 'state':'RUNNING', 'mode':'auto'})
            write_json(service.jobs/job/'sources.json', selected)
            write_json(service.jobs/job/'collection.json', {'results':[{'url':selected[0]['url'], 'status':'ok'}, {'url':selected[1]['url'], 'status':'timeout'}]})
            write_json(service.jobs/job/'quality.json', {'articles':[{'url':selected[0]['url'], 'quality':'count_matched'}]})
            with patch.object(service, 'start', return_value={'id':'new'}) as start:
                service.resume(job)
                start.assert_called_once_with([selected[1]['id']], 'auto', False)


class CaseReviewTest(unittest.TestCase):
    def record(self):
        return {'case_id':'（2025）浙0101民初999号', 'court':'虚构区人民法院', 'year':2025, 'region':'浙江省',
                'case_type':'交通事故人身损害赔偿', 'injury_level':'无伤残', 'total_amount':3200,
                'responsibility_ratio':1, 'court_level':'基层人民法院', 'disability_auth':False,
                'lost_wage_method':'未涉及', 'key_evidence_tags':['医疗费票据'],
                'judge_reasoning_summary':'双方认可医疗费用与本案事故有关，按已核对票据认定金额。',
                'source_url':'https://court.example/fictional-judgment'}

    def text(self):
        return ('本测试完全虚构，不是真实判决。虚构区人民法院，（2025）浙0101民初999号。'
                '被告承担全部责任。判决被告赔偿合计3200元。双方认可医疗费用与本案事故有关，按已核对票据认定金额。'
                '原告提交费用票据、病历，被告认可上述费用。本例用于测试本地软件的人工核验流程和字段原文校对，不得录入真实实证库。')

    def quotes(self):
        return {'case_id':'（2025）浙0101民初999号', 'court':'虚构区人民法院', 'total_amount':'判决被告赔偿合计3200元',
                'responsibility_ratio':'被告承担全部责任', 'judge_reasoning_summary':'双方认可医疗费用与本案事故有关，按已核对票据认定金额。'}

    def test_import_cannot_assert_human_verified(self):
        with tempfile.TemporaryDirectory() as directory:
            service = CaseReviewService(Path(directory))
            draft = service.submit({'record':dict(self.record(), verification='human_verified'), 'source_text':self.text()})
            self.assertEqual(draft['status'], 'imported_pending')
            self.assertFalse((Path(directory)/'real_cases.json').exists())

    def test_confirmation_and_source_exact_quotes_required(self):
        with tempfile.TemporaryDirectory() as directory:
            service = CaseReviewService(Path(directory))
            draft = service.submit({'record':self.record(), 'source_text':self.text()})
            for payload in [{'reviewer':'测试员', 'confirmed_full_judgment':False, 'quotes':self.quotes()},
                            {'reviewer':'测试员', 'confirmed_full_judgment':True, 'quotes':dict(self.quotes(), total_amount='金额9000元')},
                            {'reviewer':'', 'confirmed_full_judgment':True, 'quotes':self.quotes()}]:
                with self.subTest(payload=payload), self.assertRaises(ValueError):
                    service.verify(draft['id'], payload)
            verified = service.verify(draft['id'], {'reviewer':'虚构流程测试员', 'confirmed_full_judgment':True, 'quotes':self.quotes()})
            self.assertEqual(verified['status'], 'human_verified')
            saved = json.loads((Path(directory)/'real_cases.json').read_text(encoding='utf-8'))
            # 2026-10-18 修复「实证库遮蔽」后：本机核验库 = 内置实证全量 + 本次核验条目。
            # 断言本条在库且为已核验，同时内置实证（如中山案 2381.4）不被挤掉。
            mine = [r for r in saved if r['total_amount'] == 3200 and r.get('verification') == 'human_verified']
            self.assertTrue(mine, '本次核验条目应在库且为 human_verified')
            self.assertTrue(any(r['total_amount'] == 2381.4 for r in saved), '内置实证不应被本机核验挤出')

    def test_infinite_amount_is_not_imported(self):
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(ValueError):
            CaseReviewService(Path(directory)).submit({'record':dict(self.record(), total_amount=float('inf')), 'source_text':self.text()})


class ExternalTest(unittest.TestCase):
    def service(self, directory, kind, opener):
        write_json(Path(directory)/'external_sources.json', [{'enabled':True, 'name':'测试数据源', 'kind':kind,
                   'endpoint':'https://supplier.example/mcp', 'token_env':'ANLI_TEST_SOURCE_TOKEN', 'search_tool':'case_search'}])
        return ExternalSources(Path(directory), opener)

    def test_mcp_handshake_tool_listing_and_session_headers(self):
        requests = []
        class Response:
            def __init__(self, data):
                self.data = data
                self.headers = {'Content-Type':'application/json', 'Mcp-Session-Id':'session-test'}
            def __enter__(self): return self
            def __exit__(self, *args): pass
            def read(self, limit): return json.dumps(self.data).encode('utf-8')
        def opener(req, timeout):
            payload = json.loads(req.data)
            requests.append((payload, dict(req.header_items())))
            method = payload['method']
            if method == 'initialize': return Response({'result':{'protocolVersion':'2025-11-25'}})
            if method == 'tools/list': return Response({'result':{'tools':[{'name':'case_search'}]}})
            if method == 'tools/call': return Response({'result':{'content':[{'type':'text','text':'取得测试案例；来源待核对'}]}})
            return Response({})
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'ANLI_TEST_SOURCE_TOKEN':'fictional-token'}):
            service = self.service(directory, 'mcp', opener)
            result = service.search('交通事故，手机号13812345678')
            self.assertEqual(result[0]['status'], 'received')
            self.assertFalse(result[0]['verified'])
            self.assertEqual([r[0]['method'] for r in requests], ['initialize','notifications/initialized','tools/list','tools/call'])
            self.assertNotIn('13812345678', json.dumps(requests[-1][0]))
            self.assertEqual(requests[-1][1]['Mcp-session-id'], 'session-test')
            self.assertNotIn('fictional-token', json.dumps(service.status()))

    def test_failure_falls_back_without_leaking_secret(self):
        def fail(req, timeout): raise RuntimeError('secret fictional-token')
        with tempfile.TemporaryDirectory() as directory, patch.dict(os.environ, {'ANLI_TEST_SOURCE_TOKEN':'fictional-token'}):
            result = self.service(directory, 'api', fail).search('合同')
            self.assertEqual(result[0]['status'], 'unavailable')
            self.assertNotIn('fictional-token', json.dumps(result))


class MCPTest(unittest.TestCase):
    def test_lifecycle_list_error_and_scope(self):
        server = Server()
        self.assertIn('error', server.handle({'jsonrpc':'2.0','id':1,'method':'tools/list'}))
        server.handle({'jsonrpc':'2.0','id':2,'method':'initialize','params':{'protocolVersion':'2025-11-25'}})
        server.handle({'jsonrpc':'2.0','method':'notifications/initialized'})
        listing = server.handle({'jsonrpc':'2.0','id':3,'method':'tools/list'})
        self.assertEqual(len(listing['result']['tools']), 3)
        result = server.handle({'jsonrpc':'2.0','id':4,'method':'tools/call','params':{'name':'anli_analyze_case','arguments':{'description':'涉嫌盗窃被刑事拘留，需要辩护。'}}})
        view = json.loads(result['result']['content'][0]['text'])
        self.assertIsNone(view['assessment'])
        self.assertTrue(view['out_of_scope'])
        bad = server.handle({'jsonrpc':'2.0','id':5,'method':'tools/call','params':{'name':'anli_analyze_case','arguments':{'description':'文本','expectation':float('nan')}}})
        self.assertTrue(bad['result']['isError'])

    def test_real_stdio_process_has_only_protocol_on_stdout(self):
        messages = [{'jsonrpc':'2.0','id':1,'method':'initialize','params':{'protocolVersion':'2025-11-25'}},
                    {'jsonrpc':'2.0','method':'notifications/initialized'}, {'jsonrpc':'2.0','id':2,'method':'tools/list'},
                    {'jsonrpc':'2.0','id':3,'method':'tools/call','params':{'name':'anli_search_cases','arguments':{'query':'交强险'}}}]
        result = subprocess.run([sys.executable, str(ROOT/'tools/mcp_server.py')], input='\n'.join(json.dumps(m) for m in messages)+'\n', text=True, encoding='utf-8', capture_output=True, timeout=20)
        self.assertEqual(result.returncode, 0)
        responses = [json.loads(line) for line in result.stdout.splitlines()]
        self.assertEqual([r['id'] for r in responses], [1,2,3])
        cases = json.loads(responses[-1]['result']['content'][0]['text'])['cases']
        self.assertTrue(cases)
        self.assertTrue(all(c['human_verified'] is False for c in cases))
