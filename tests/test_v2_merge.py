"""Regression gates for the review findings, with real local HTTP requests."""
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import time
import unittest
from dataclasses import replace
from http.server import ThreadingHTTPServer
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen
import zipfile

from anli import web
from anli.citation_scan import scan_text, GRADE_UNVERIFIED
from anli.exporter import export_model_from_view, render_markdown
from anli.intake import build_profile
from anli.models import AgentResult, Citation, Role, TaskState
from anli.redact import redact
from anli.state import StateStore
from anli.stores import CaseStore, CitationVerifier, LawStore
from anli.tools_builtin import infer_case_date, _calc_limitation
from datetime import date

class LocalSessionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.env = patch.dict(os.environ, {"ANLI_DISABLE_LLM": "1", "ANLI_DISABLE_WEB": "1"})
        cls.env.start()
        cls.root_patch = patch.object(web, "ROOT", Path(cls.tmp.name))
        cls.root_patch.start()
        cls.old_tasks = dict(web.TASKS)
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"
        status, body, headers = cls.request("/api/health")
        cls.token = json.loads(body)["access_token"]
        cls.cookie = headers["Set-Cookie"].split(";", 1)[0]
        cls.cookie_auth = {"Cookie": cls.cookie}
        cls.task_id = "merge-http-fixture"
        profile = build_profile("2026年6月10日我被汽车撞了，对方全责，要求医疗费3200元。姓名：张三，手机号13812345678。", confirmed_evidence=["事故认定书", "医疗费票据"], region="浙江")
        cls.engine = web._build_orchestrator(lambda event: None, llm=None, llm_configured=False)
        cls.record = cls.engine.run(cls.task_id, Role.CLAIMANT, profile, 3200)
        web.TASKS[cls.task_id] = {"record": cls.record, "report": cls.engine.render_report(cls.record)}

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()
        web.TASKS.clear()
        web.TASKS.update(cls.old_tasks)
        cls.root_patch.stop()
        cls.env.stop()
        cls.tmp.cleanup()

    @classmethod
    def request(cls, path, headers=None, payload=None):
        body = None if payload is None else (payload if isinstance(payload, bytes) else json.dumps(payload).encode())
        h = dict(headers or {})
        if body is not None:
            h["Content-Type"] = "application/json"
        try:
            with urlopen(Request(cls.base + path, data=body, headers=h), timeout=5) as r:
                return r.status, r.read(), r.headers
        except HTTPError as e:
            return e.code, e.read(), e.headers

    def test_page_creates_native_browser_session(self):
        status, body, headers = self.request("/")
        self.assertEqual(status, 200)
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        self.assertIn("SameSite=Strict", headers["Set-Cookie"])
        self.assertIn(f"anli_session_{self.server.server_port}=", headers["Set-Cookie"])
        self.assertNotIn(b"_TOKEN_BOOTSTRAP", body)

    def test_native_navigation_exports_all_formats(self):
        for fmt in ("md", "docx", "csv"):
            with self.subTest(format=fmt):
                status, body, _ = self.request(f"/api/tasks/{self.task_id}/export?format={fmt}", self.cookie_auth)
                self.assertEqual(status, 200)
                if fmt == "docx":
                    with zipfile.ZipFile(io.BytesIO(body)) as z:
                        text = z.read("word/document.xml").decode()
                    self.assertIn("本案处理说明", text)
                else:
                    text = body.decode("utf-8-sig")
                self.assertNotIn("13812345678", text)
                self.assertNotIn("姓名：张三", text)

    def test_missing_session_denies_data_and_download(self):
        for path in ("/api/samples", "/api/library", "/api/collection", "/api/library/download", f"/api/tasks/{self.task_id}", f"/api/tasks/{self.task_id}/export?format=md", f"/api/tasks/{self.task_id}/stream"):
            with self.subTest(path=path):
                self.assertEqual(self.request(path)[0], 403)

    def test_same_origin_accepts_actual_listener_port(self):
        self.assertEqual(self.request("/api/samples", {**self.cookie_auth, "Origin": self.base})[0], 200)
        self.assertTrue(web._origin_allowed("http://127.0.0.1:18765", 18765))

    def test_wrong_origin_and_opaque_origin_denied(self):
        for origin in ("https://example.org", "null", "http://127.0.0.1:1", "http://127.0.0.1:8765/path"):
            with self.subTest(origin=origin):
                self.assertEqual(self.request("/api/samples", {**self.cookie_auth, "Origin": origin})[0], 403)

    def test_header_session_for_cli(self):
        self.assertEqual(self.request("/api/samples", {"X-Anli-Token": self.token})[0], 200)

    def test_library_and_original_download_retained(self):
        self.assertEqual(self.request("/api/library", self.cookie_auth)[0], 200)
        status, body, _ = self.request("/api/library/download", self.cookie_auth)
        self.assertEqual(status, 200)
        self.assertTrue(zipfile.is_zipfile(io.BytesIO(body)))

    def test_reject_bad_json_and_invalid_numbers(self):
        for payload in (b"{", [], {"description": "测试", "expectation": "NaN"}, {"description": "测试", "expectation": "invalid"}, {"description": [], "files": []}):
            with self.subTest(payload=repr(payload)):
                self.assertEqual(self.request("/api/tasks", self.cookie_auth, payload)[0], 400)

    def test_body_limit_before_parse(self):
        with patch.object(web, "MAX_BODY_BYTES", 100):
            self.assertEqual(self.request("/api/tasks", self.cookie_auth, b"x" * 101)[0], 413)

    def test_task_path_traversal_and_extra_segments_denied(self):
        for path in ("/api/tasks/%2e%2e/export", "/api/tasks/good/more/export"):
            self.assertEqual(self.request(path, self.cookie_auth)[0], 400)

    def test_unknown_model_legal_claim_is_quarantined(self):
        bad = "根据《中华人民共和国民法典》第99999条，TEST-UNVERIFIED-CLAIM。"
        fake = AgentResult("claimant", "completed", "测试", bullets=[bad])
        record = replace(self.record, agent_results=[fake])
        artifacts = self.engine._build_artifacts(record, [], [fake], None, [], 3200, [])
        report = "\n".join(a.body for a in artifacts)
        self.assertNotIn("TEST-UNVERIFIED-CLAIM", report)
        self.assertIn("第99999条", report)
        self.assertIn("待人工核验", report)

    def test_known_number_does_not_admit_fabricated_quote(self):
        bad = "《中华人民共和国民法典》第一千一百七十九条规定：TEST-FALSE-QUOTE。"
        fake = AgentResult("claimant", "completed", "测试", bullets=[bad])
        record = replace(self.record, agent_results=[fake])
        report = "\n".join(a.body for a in self.engine._build_artifacts(record, [], [fake], None, [], 3200, []))
        self.assertNotIn("TEST-FALSE-QUOTE", report)
        self.assertNotIn("逐字比对一致", report)
        self.assertIn("条号", report)

    def test_uncovered_items_reach_overview_and_do_not_deny_whole_claim(self):
        profile = build_profile("2026年6月10日发生交通事故，我被小汽车撞了，对方全责，主张医疗费3200元和后续治疗费5000元。", confirmed_evidence=["事故认定书", "医疗费票据"], region="浙江")
        record = self.engine.run("uncovered-view", Role.CLAIMANT, profile, 8200, approved=True)
        view = web.build_view(record)
        self.assertIn("后续治疗费", view["unrecognized_claims"])
        self.assertIn("暂不能判断整体金额", view["summary"])
        self.assertNotIn("诉求偏高", view["summary"])
        self.assertFalse(any("把索赔预期从" in s["action"] for s in view["strategies"]))

class PrivacyAndEvidenceTest(unittest.TestCase):
    def test_numeric_pii_keys_also_masked_on_disk(self):
        with tempfile.TemporaryDirectory() as tmp:
            state = StateStore(tmp)
            payload = {"姓名：张三 手机13812345678": "手机号13812345678，身份证330106199001011234"}
            state.save("pii", TaskState.RECEIVED, payload)
            disk = (Path(tmp) / "pii.json").read_text(encoding="utf-8")
            self.assertNotIn("13812345678", disk)
            self.assertNotIn("330106199001011234", disk)
            self.assertEqual(state.load("pii")["payload"], payload)
            self.assertNotIn("13812345678", json.dumps(StateStore(tmp).load("pii")))

    def test_old_checkpoint_export_redacts_again(self):
        model = export_model_from_view({"report": "===== 一、原话 =====\n手机号13812345678，姓名：张三"}, "legacy")
        self.assertNotIn("13812345678", render_markdown(model))
        self.assertNotIn("姓名：张三", render_markdown(model))

    def test_legal_heading_and_name_suffix_preserved(self):
        self.assertEqual(redact("金额计算说明"), "金额计算说明")
        self.assertIn("被汽车撞了", redact("张三被汽车撞了"))

    def test_missing_evidence_not_held(self):
        profile = build_profile("我被汽车撞了，要求误工费1800元，现在没有误工证明。")
        self.assertNotIn("误工证明", profile.extra["held_evidence"])
        self.assertIn("误工证明", profile.missing_evidence)

    def test_current_date_inference_remains_conservative(self):
        ref = date(2026, 10, 5)
        self.assertIsNone(infer_case_date("6月10号我被撞了", today=ref))
        self.assertEqual(infer_case_date("2026年6月1日就医，2026年6月10日发生事故。", today=ref), "2026-06-10")
        self.assertIsNone(_calc_limitation("交通事故人身损害赔偿", today=ref)["deadline"])

    def test_unsupported_claim_disclosure(self):
        profile = build_profile("我被汽车撞了，要求精神损害抚慰金3万元和后续治疗费5000元。")
        self.assertIn("精神损害抚慰金", profile.extra["unrecognized_claims"])

class LawEligibilityTest(unittest.TestCase):
    def test_stale_law_rejected_in_all_paths(self):
        store = LawStore.load(web.DATA / "laws.seed.json")
        law = replace(store.get("mfd-1179"), timeliness="已被修改")
        laws = LawStore([law])
        self.assertFalse(laws.search(["医疗费"]))
        citation = Citation("law", law.provision_id, law.label, law.text[:40])
        self.assertFalse(CitationVerifier(laws, CaseStore()).verify(citation).verified)
        self.assertEqual(scan_text(law.label, laws)[0].grade, GRADE_UNVERIFIED)

    def test_citation_scan_has_no_false_quote_verification(self):
        laws = LawStore.load(web.DATA / "laws.seed.json")
        result = scan_text("《民法典》第一千一百七十九条：TEST-FALSE-QUOTE", laws)[0]
        self.assertEqual(result.grade, "article_exists")
        self.assertNotIn("逐字", result.note)

    def test_similarly_named_law_is_not_alias(self):
        laws = LawStore.load(web.DATA / "laws.seed.json")
        self.assertEqual(scan_text("《民法典错误解释》第一千一百七十九条", laws)[0].grade, "not_in_library")
