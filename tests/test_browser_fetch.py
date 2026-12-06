"""浏览器路由策略及真实 JavaScript 渲染/分页集成验收。"""
import importlib.util
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
import urllib.parse
from unittest.mock import patch

from tools.browser_fetch import BrowserFetchClient, HybridFetchClient
from tools.collect_sources import collect
from tools.web_fetch import FetchResult
from tools.fetch_cases import list_pages, next_list_url

TEXT = "法院公开案例的基本案情、裁判理由及结果。" * 20


class RouteTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.client = HybridFetchClient(self.tmp.name)
        self.addCleanup(self.client.close)

    def test_auto_only_upgrades_dynamic_shell(self):
        for status in ("ok", "forbidden", "challenge", "login_required", "rate_limited", "not_found"):
            with self.subTest(status=status), patch("tools.web_fetch.FetchClient.fetch", return_value=FetchResult("https://example.org", status, "test")), patch.object(BrowserFetchClient, "fetch") as browser:
                self.assertEqual(self.client.fetch("https://example.org").status, status)
                browser.assert_not_called()

    def test_auto_records_fallback_and_combines_main_navigation_count(self):
        with patch("tools.web_fetch.FetchClient.fetch", return_value=FetchResult("https://example.org", "render_required", "test", attempts=1)), patch.object(BrowserFetchClient, "fetch", return_value=FetchResult("https://example.org", "ok", "test", TEXT, attempts=1, method="browser")):
            result = self.client.fetch("https://example.org")
        self.assertEqual(result.fallback_from, "render_required")
        self.assertEqual(result.attempts, 2)
        self.assertEqual(result.method, "browser")

    def test_explicit_browser_skips_http(self):
        with patch("tools.web_fetch.FetchClient.fetch") as http, patch.object(BrowserFetchClient, "fetch", return_value=FetchResult("https://example.org", "ok", "test", method="browser")):
            self.client.fetch("https://example.org", mode="browser")
            http.assert_not_called()

    def test_browser_dependency_missing_is_reported(self):
        client = BrowserFetchClient(self.tmp.name)
        with patch.object(client, "_start", side_effect=ModuleNotFoundError("playwright")):
            self.assertEqual(client.fetch("https://example.org").status, "browser_unavailable")

    def test_cache_configuration_isolation(self):
        url = "https://example.org"
        clients = [BrowserFetchClient(self.tmp.name, content_selector="#main"),
                   BrowserFetchClient(self.tmp.name, content_selector="#other"),
                   BrowserFetchClient(self.tmp.name, content_selector="#main", max_pages=2)]
        self.assertEqual(len({client._path(url) for client in clients} | {self.client._path(url)}), 4)

    def test_bad_paging_budget_rejected(self):
        for pages in (0, 51, -1, "2"):
            with self.assertRaises(ValueError):
                BrowserFetchClient(self.tmp.name, max_pages=pages)

    def test_next_page_is_discovered_in_same_column(self):
        start = "https://www.court.gov.cn/shenpan/gengduo/77.html"
        self.assertEqual(next_list_url("<a href='77_2.html'><span>下一页</span></a>", start),
                         "https://www.court.gov.cn/shenpan/gengduo/77_2.html")

    def test_next_page_rejects_other_site_and_other_column(self):
        start = "https://www.court.gov.cn/shenpan/gengduo/77.html"
        for href in ("https://other.example/shenpan/gengduo/77_2.html", "76.html", "javascript:next()"):
            self.assertIsNone(next_list_url(f'<a href="{href}">下一页</a>', start))

    def test_following_real_pagination_never_decrements_column_number(self):
        start = "https://www.court.gov.cn/shenpan/gengduo/77.html"
        with patch("tools.fetch_cases.fetch", side_effect=["<a href='77_2.html'>下一页</a>", "尾页"]) as fetch:
            pages = list(list_pages(start, 3, 0))
        self.assertEqual([call.args[0] for call in fetch.call_args_list], [start, start.replace("77.html", "77_2.html")])
        self.assertEqual(len(pages), 2)

    def test_cyclic_pagination_is_stopped(self):
        start = "https://www.court.gov.cn/shenpan/gengduo/77.html"
        with patch("tools.fetch_cases.fetch", side_effect=["<a href='77_2.html'>下一页</a>", "<a href='77.html'>下一页</a>"]) as fetch:
            pages = list(list_pages(start, 5, 0))
        self.assertEqual(len(pages), 2)
        self.assertEqual(fetch.call_count, 2)


class FixtureHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        parsed = urllib.parse.urlsplit(self.path)
        params = urllib.parse.parse_qs(parsed.query)
        number = int(params.get("page", ["1"])[0])
        code = 200
        if parsed.path == "/dynamic":
            body = f'<div id="root"></div><script>setTimeout(() => document.getElementById("root").innerHTML = "<article>{TEXT}</article>", 150)</script>'
        elif parsed.path in {"/links", "/repeat", "/broken"}:
            text = TEXT + (str(number) if parsed.path != "/repeat" else "")
            href = "/missing" if parsed.path == "/broken" else f"{parsed.path}?page={number+1}"
            link = f'<a id="next" href="{href}">下一页</a>' if number < 3 else ""
            body = f'<article id="content">{text}</article>{link}'
        elif parsed.path == "/buttons":
            body = f'''<article id="content">{TEXT}1</article><button id="next" type="button">下一页</button>
                <script>let n=1;document.querySelector('#next').onclick=()=>{{n++;document.querySelector('#content').innerText={json.dumps(TEXT)}+n;if(n===3)document.querySelector('#next').remove();}};</script>'''
        elif parsed.path == "/challenge":
            body = '<title>安全验证</title><p>请输入验证码</p>'
        elif parsed.path == "/late-login":
            body = '<div id="root"></div><script>setTimeout(()=>{document.title="用户登录";document.body.innerHTML="请登录"},150)</script>'
        elif parsed.path == "/blank":
            body = '<div id="root"></div><script>void 0</script>'
        else:
            code, body = 404, '<title>页面不存在</title>'
        raw = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


@unittest.skipUnless(importlib.util.find_spec("playwright"), "独立采集环境才运行真实 Chromium 集成验收")
class BrowserIntegrationTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), FixtureHandler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.client = HybridFetchClient(self.tmp.name, timeout=2, delay=0, retries=0)
        self.addCleanup(self.client.close)

    def test_real_javascript_auto_fallback_and_browser_cache(self):
        url = self.base + "/dynamic"
        result = self.client.fetch(url)
        self.assertTrue(result.ok, result.summary())
        self.assertEqual(result.method, "browser")
        self.assertEqual(result.fallback_from, "render_required")
        self.assertIn(TEXT, result.text)
        path = self.client.last_cache_path
        self.assertTrue(path.name.startswith("browser-"))
        rerun = self.client.fetch(url)
        self.assertTrue(rerun.cached)
        self.assertEqual(rerun.method, "browser")

    def test_real_link_paging_stops_at_budget(self):
        result = self.client.fetch(self.base + "/links", mode="browser", content_selector="#content", next_selector="#next", max_pages=2)
        self.assertTrue(result.ok, result.summary())
        self.assertEqual(len(result.page_urls), 2)
        self.assertEqual(result.attempts, 2)
        self.assertIn("页数上限", result.detail)

    def test_real_button_paging_without_url_change(self):
        result = self.client.fetch(self.base + "/buttons", mode="browser", content_selector="#content", next_selector="#next", max_pages=5)
        self.assertTrue(result.ok, result.summary())
        self.assertEqual(len(result.page_urls), 3)
        self.assertIn(TEXT + "3", result.text)
        self.assertIn("未发现可用下一页", result.detail)

    def test_repeated_next_page_is_failure_not_cached(self):
        result = self.client.fetch(self.base + "/repeat", mode="browser", content_selector="#content", next_selector="#next", max_pages=3)
        self.assertEqual(result.status, "pagination_stalled")
        self.assertEqual(len(result.page_urls), 1)
        self.assertIsNone(self.client.last_cache_path)
        self.assertEqual(result.text, "")

    def test_failed_second_page_never_claims_complete_success(self):
        result = self.client.fetch(self.base + "/broken", mode="browser", content_selector="#content", next_selector="#next", max_pages=3)
        self.assertEqual(result.status, "not_found")
        self.assertEqual(len(result.page_urls), 1)
        self.assertIn("后续未完成", result.detail)
        self.assertIsNone(self.client.last_cache_path)

    def test_challenge_and_delayed_login_never_cached(self):
        for path, expected in [("/challenge", "challenge"), ("/late-login", "login_required")]:
            with self.subTest(path=path):
                result = self.client.fetch(self.base + path, mode="browser")
                self.assertEqual(result.status, expected)
                self.assertIsNone(self.client.last_cache_path)

    def test_empty_dynamic_page_times_out_with_no_success(self):
        self.client.timeout = .3
        result = self.client.fetch(self.base + "/blank", mode="browser")
        self.assertEqual(result.status, "render_timeout")
        self.assertIsNone(self.client.last_cache_path)

    def test_collect_report_points_to_rendered_cache(self):
        path = Path(self.tmp.name) / "report.json"
        report = collect([{"url": self.base + "/dynamic", "content_selector": "#root"}], self.client, path)
        self.assertEqual(report["results"][0]["method"], "browser")
        self.assertIn(TEXT, json.loads(Path(report["results"][0]["cache_path"]).read_text(encoding="utf-8"))["result"]["text"])

    def test_multiple_browser_source_configurations_in_one_run(self):
        report = collect([
            {"url": self.base + "/dynamic", "mode": "browser", "content_selector": "#root"},
            {"url": self.base + "/links", "mode": "browser", "content_selector": "#content", "next_selector": "#next", "max_pages": 2},
        ], self.client, Path(self.tmp.name) / "report.json", refresh=True)
        self.assertEqual(report["counts"], {"ok": 2})
        self.assertEqual(len(report["results"][1]["page_urls"]), 2)


if __name__ == "__main__":
    unittest.main()
