"""采集故障恢复与错误页面隔离：不依赖外网，可重复验收。"""
from email.message import Message
import json
from pathlib import Path
import ssl
import tempfile
import unittest
import urllib.error
from unittest.mock import patch

from tools.collect_sources import collect
from tools.web_fetch import FetchClient, FetchError, content_problem, retry_after

URL = "https://example.org/case/1"
HTML = "<html><title>法院典型案例</title><article>这是具有来源的正文。</article></html>"


class Response:
    status = 200
    def __init__(self, body=HTML.encode(), content_type="text/html; charset=utf-8"):
        self.body = body
        self.headers = Message()
        self.headers["Content-Type"] = content_type
    def read(self, limit):
        return self.body[:limit]
    def geturl(self):
        return URL
    def __enter__(self):
        return self
    def __exit__(self, *args):
        pass


class FetchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.now = 1000.0
        self.sleeps = []
        self.calls = []
        self.sequence = []
        self.client = FetchClient(self.tmp.name, opener=self.open, sleep=self.sleep,
                                  clock=lambda: self.now, delay=.5, ttl=60)
    def sleep(self, duration):
        self.sleeps.append(duration)
        self.now += duration
    def open(self, request, timeout):
        self.calls.append(request.full_url)
        item = self.sequence.pop(0)
        if isinstance(item, Exception):
            raise item
        return item
    def error(self, code, after=None):
        headers = Message()
        if after is not None:
            headers["Retry-After"] = after
        return urllib.error.HTTPError(URL, code, "test", headers, None)

    def test_success_cache_and_expiration(self):
        self.sequence = [Response(), Response()]
        self.assertTrue(self.client.fetch(URL).ok)
        hit = self.client.fetch(URL)
        self.assertTrue(hit.cached)
        self.assertEqual(hit.attempts, 0)
        self.now += 61
        self.assertFalse(self.client.fetch(URL).cached)
        self.assertEqual(len(self.calls), 2)

    def test_refresh_bypasses_success_cache(self):
        self.sequence = [Response(), Response()]
        self.client.fetch(URL)
        self.assertFalse(self.client.fetch(URL, refresh=True).cached)
        self.assertEqual(len(self.calls), 2)

    def test_429_honors_retry_after_and_recovers(self):
        self.sequence = [self.error(429, "7"), Response()]
        result = self.client.fetch(URL)
        self.assertTrue(result.ok)
        self.assertEqual(result.attempts, 2)
        self.assertEqual(self.sleeps, [7])

    def test_long_cooldown_applies_to_next_url_without_request(self):
        self.sequence = [self.error(429, "120")]
        self.assertEqual(self.client.fetch(URL).status, "rate_limited")
        self.assertEqual(self.client.fetch(URL + "other").status, "cooldown")
        self.assertEqual(len(self.calls), 1)

    def test_transient_errors_stop_at_budget(self):
        self.sequence = [self.error(503)] * 3
        result = self.client.fetch(URL)
        self.assertEqual(result.status, "http_error")
        self.assertEqual(result.attempts, 3)
        self.assertEqual(self.sleeps, [2, 4])

    def test_permanent_errors_are_not_retried(self):
        for code, expected in [(401, "login_required"), (403, "forbidden"), (404, "not_found")]:
            with self.subTest(code=code):
                self.sequence = [self.error(code)]
                self.assertEqual(self.client.fetch(URL).status, expected)
                self.assertFalse(self.client._path(URL).exists())
        self.assertEqual(len(self.calls), 3)

    def test_verification_page_200_never_cached(self):
        self.sequence = [Response(b"<title>Just a moment...</title>"), Response()]
        self.assertEqual(self.client.fetch(URL).status, "challenge")
        self.assertFalse(self.client._path(URL).exists())
        self.assertTrue(self.client.fetch(URL).ok)

    def test_invalid_old_cache_is_not_trusted(self):
        self.sequence = [Response()]
        self.client.fetch(URL)
        path = self.client._path(URL)
        record = json.loads(path.read_text(encoding="utf-8"))
        record["result"]["text"] = "<title>安全验证</title>"
        path.write_text(json.dumps(record), encoding="utf-8")
        self.sequence = [Response()]
        self.assertFalse(self.client.fetch(URL).cached)

    def test_browser_shell_and_login_are_classified(self):
        self.assertEqual(content_problem('<div id="app"></div><script src="app.js"></script>')[0], "render_required")
        self.assertEqual(content_problem('<title>用户登录</title><input type="password">')[0], "login_required")
        self.assertIsNone(content_problem(HTML))

    def test_gb18030_response_preserves_chinese(self):
        self.sequence = [Response(HTML.encode("gb18030"), "text/html")]
        self.assertEqual(self.client.fetch(URL).text, HTML)

    def test_soft_404_and_empty_html_are_not_success(self):
        self.assertEqual(content_problem('<title>页面不存在</title>')[0], "not_found")
        self.assertEqual(content_problem('<html><body></body></html>')[0], "empty")

    def test_attachments_and_truncation_are_not_cached(self):
        self.sequence = [Response(b"%PDF-1.5", "application/pdf")]
        self.assertEqual(self.client.fetch(URL).status, "attachment")
        self.client.max_bytes = 8
        self.sequence = [Response()]
        self.assertEqual(self.client.fetch(URL).status, "too_large")
        self.assertFalse(self.client._path(URL).exists())

    def test_timeout_recovery_and_tls_no_retry(self):
        self.sequence = [urllib.error.URLError(TimeoutError()), Response()]
        self.assertTrue(self.client.fetch(URL).ok)
        self.sequence = [urllib.error.URLError(ssl.SSLError("certificate"))]
        self.assertEqual(self.client.fetch(URL, refresh=True).status, "tls_error")
        self.assertEqual(len(self.calls), 3)

    def test_bad_url_returns_diagnostic(self):
        for url in ["file:///case", "https://[bad", "https://example.org:bad", "https://user:pass@example.org"]:
            self.assertEqual(self.client.fetch(url).status, "invalid_url")
        self.assertEqual(self.calls, [])

    def test_text_contract_exposes_error_reason(self):
        self.sequence = [self.error(403)]
        with self.assertRaises(FetchError) as raised:
            self.client.text(URL)
        self.assertEqual(raised.exception.result.status, "forbidden")

    def test_cache_write_failure_keeps_successful_text(self):
        self.sequence = [Response()]
        with patch.object(Path, "mkdir", side_effect=OSError("disk")):
            result = self.client.fetch(URL)
        self.assertTrue(result.ok)
        self.assertEqual(result.text, HTML)
        self.assertIn("缓存写入失败", result.detail)

    def test_report_records_mixed_results_and_reruns_from_cache(self):
        other = "https://another.example/case"
        self.sequence = [Response(), self.error(404)]
        path = Path(self.tmp.name) / "report.json"
        report = collect([{"name": "法院原文", "url": URL}, {"url": other}], self.client, path)
        self.assertEqual(report["counts"], {"ok": 1, "not_found": 1})
        self.assertNotIn("text", report["results"][0])
        self.assertIn("not_found", path.with_suffix(".md").read_text(encoding="utf-8"))
        self.sequence = [Response()]
        rerun = collect([{"url": URL}, {"url": other}], self.client, path)
        self.assertTrue(rerun["results"][0]["cached"])
        self.assertEqual(len(self.calls), 3)

    def test_retry_after_http_date(self):
        self.assertEqual(retry_after("Thu, 01 Jan 1970 00:17:00 GMT", 1000), 20)
        self.assertIsNone(retry_after("bad", 1000))


if __name__ == "__main__":
    unittest.main()
