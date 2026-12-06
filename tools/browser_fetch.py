"""可选浏览器采集：等待渲染正文，有限翻页，接入 HTTP 诊断契约。"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import html
import json
import os
from pathlib import Path
import urllib.parse

try:
    from tools.web_fetch import FetchClient, FetchResult, content_problem, retry_after
except ModuleNotFoundError:
    from web_fetch import FetchClient, FetchResult, content_problem, retry_after

READY = """({selector, minChars}) => {
    const el = document.querySelector(selector);
    const text = el ? el.innerText.trim() : '';
    return text.length >= minChars || /安全验证|人机验证|Just a moment|用户登录/i.test(document.title);
}"""
CHANGED = """({selector, previous, minChars}) => {
    const el = document.querySelector(selector);
    const text = el ? el.innerText.trim() : '';
    return (text.length >= minChars && text !== previous) ||
        /安全验证|人机验证|Just a moment|用户登录/i.test(document.title);
}"""


def valid_url(url: str) -> bool:
    try:
        parsed = urllib.parse.urlsplit(url)
        parsed.port
        return parsed.scheme in {"http", "https"} and bool(parsed.hostname) and not parsed.username
    except ValueError:
        return False


class BrowserFetchClient(FetchClient):
    def __init__(self, cache_dir, *, content_selector="body", next_selector=None,
                 max_pages=1, min_chars=160, browser_channel=None, **kwargs):
        super().__init__(cache_dir, **kwargs)
        if not isinstance(max_pages, int) or not 1 <= max_pages <= 50 or min_chars < 1:
            raise ValueError("max_pages 须为 1–50，min_chars 须大于零")
        if not content_selector or not isinstance(content_selector, str):
            raise ValueError("正文选择器不能为空")
        self.selector, self.next_selector = content_selector, next_selector
        self.max_pages, self.min_chars = max_pages, min_chars
        self.channel = browser_channel or os.environ.get("ANLI_CRAWLER_CHANNEL") or None
        if self.channel not in {None, "chromium", "chrome", "msedge"}:
            raise ValueError("浏览器 channel 须为 chromium/chrome/msedge")
        self._runtime = self._browser = self._context = None
        self._playwright_error = self._timeout_error = None

    def _path(self, url):
        key = json.dumps(["rendered-v2", url, self.selector, self.next_selector, self.max_pages, self.min_chars], ensure_ascii=False)
        return self.cache_dir / ("browser-" + hashlib.sha256(key.encode()).hexdigest() + ".json")

    def close(self):
        try:
            if self._context:
                self._context.close()
        finally:
            try:
                if self._browser:
                    self._browser.close()
            finally:
                if self._runtime:
                    self._runtime.stop()
                self._runtime = self._browser = self._context = None

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    def _start(self):
        if self._context:
            return
        from playwright.sync_api import sync_playwright, Error, TimeoutError
        self._playwright_error, self._timeout_error = Error, TimeoutError
        self._runtime = sync_playwright().start()
        try:
            self._browser = self._runtime.chromium.launch(headless=True, channel=self.channel)
        except Error as error:
            # Keep the optional runtime usable on Windows without downloading another browser.
            edge_installed = any(
                (Path(os.environ.get(name, "")) / "Microsoft/Edge/Application/msedge.exe").is_file()
                for name in ("PROGRAMFILES(X86)", "PROGRAMFILES", "LOCALAPPDATA")
                if os.environ.get(name)
            )
            if self.channel is None and os.name == "nt" and edge_installed and "Executable doesn't exist" in str(error):
                self._browser = self._runtime.chromium.launch(headless=True, channel="msedge")
            else:
                raise
        self._context = self._browser.new_context(locale="zh-CN", accept_downloads=False)

    def fetch(self, url: str, *, refresh=False) -> FetchResult:
        if not valid_url(url):
            return FetchResult(url, "invalid_url", "只支持有效且不含账号口令的 HTTP(S) URL", method="browser")
        cached = None if refresh else self._cached(url)
        if cached:
            return cached
        try:
            self._start()
        except (ImportError, OSError):
            return FetchResult(url, "browser_unavailable", "浏览器依赖不可用，请安装 tools/requirements-crawler.txt 与 Chromium", method="browser")
        except Exception as exc:
            if self._playwright_error and isinstance(exc, self._playwright_error):
                self.close()
                return FetchResult(url, "browser_unavailable", "Chromium 启动失败，请检查浏览器安装和运行环境", method="browser")
            raise
        try:
            page = self._context.new_page()
            page.set_default_timeout(self.timeout * 1000)
            page.set_default_navigation_timeout(self.timeout * 1000)
        except self._playwright_error:
            return FetchResult(url, "browser_error", "无法创建采集页面，请检查浏览器运行状态", method="browser")
        attempts, urls, parts, seen = 0, [], [], set()
        first_title = ""
        current, status, total_bytes = url, 0, 0
        result = FetchResult(url, "render_timeout", "正文未在时间预算内出现", method="browser")

        def failure(state, detail):
            prefix = f"已读取 {len(urls)} 页，但后续未完成；" if urls else ""
            return FetchResult(url, state, prefix + detail, http_status=status, attempts=attempts,
                               final_url=page.url, page_urls=list(urls), method="browser")

        def pace(target):
            host = urllib.parse.urlsplit(target).netloc
            wait = max(0, self.next_request.get(host, 0) - self.clock())
            if wait > self.max_wait:
                return False
            if wait:
                self.sleep(wait)
            self.next_request[host] = self.clock() + self.delay
            return True

        try:
            navigate = True
            for number in range(self.max_pages):
                if navigate:
                    if not pace(current):
                        result = failure("cooldown", "来源仍在冷却，稍后复跑")
                        break
                    attempts += 1
                    response = page.goto(current, wait_until="domcontentloaded")
                    if response is None:
                        result = failure("network_error", "没有取得主页面响应")
                        break
                    status = response.status
                    if status >= 400:
                        state = {401: "login_required", 403: "forbidden", 404: "not_found", 429: "rate_limited"}.get(status, "http_error")
                        if status == 429:
                            backoff = retry_after(response.headers.get("retry-after"), self.clock())
                            host = urllib.parse.urlsplit(page.url).netloc
                            self.next_request[host] = self.clock() + (backoff if backoff is not None else 30)
                        result = failure(state, f"主页面返回 HTTP {status}")
                        break
                    if "html" not in response.headers.get("content-type", "text/html").lower():
                        result = failure("attachment", "浏览器入口不是 HTML，请使用附件解析流程")
                        break
                initial_problem = content_problem(page.content())
                if initial_problem and initial_problem[0] in {"challenge", "login_required", "not_found"}:
                    result = failure(*initial_problem)
                    break
                try:
                    page.wait_for_function(READY, arg={"selector": self.selector, "minChars": self.min_chars})
                except self._timeout_error:
                    problem = content_problem(page.content())
                    result = failure(*(problem if problem and problem[0] in {"challenge", "login_required", "not_found"}
                                       else ("render_timeout", "正文未在时间预算内出现；检查正文选择器或来源")))
                    break
                rendered = page.content()
                problem = content_problem(rendered)
                if problem:
                    result = failure(*problem)
                    break
                node = page.locator(self.selector).first
                body = node.inner_text().strip()
                fingerprint = hashlib.sha256(body.encode()).hexdigest()
                if fingerprint in seen:
                    result = failure("pagination_stalled", "分页得到重复正文，停止以防循环")
                    break
                seen.add(fingerprint)
                fragment = node.evaluate("element => element.outerHTML")
                total_bytes += len(fragment.encode("utf-8"))
                if total_bytes > self.max_bytes:
                    result = failure("too_large", "渲染正文累计超过大小预算，未缓存截断内容")
                    break
                urls.append(page.url)
                title = page.title()
                if len(urls) == 1:
                    first_title = title
                parts.append(f'<section data-source-url="{html.escape(page.url, quote=True)}" data-source-title="{html.escape(title, quote=True)}">{fragment}</section>')
                result = FetchResult(url, "ok", f"已读取 {len(urls)} 页渲染正文；法律字段仍须核对",
                    "<!doctype html><html><head><meta charset='utf-8'><title>" + html.escape(first_title) + "</title></head><body>" + "\n".join(parts) + "</body></html>",
                    status, attempts, final_url=page.url, method="browser", page_urls=list(urls))
                if not self.next_selector or number + 1 == self.max_pages:
                    if self.next_selector and number + 1 == self.max_pages:
                        result.detail += "；已达配置页数上限，未声称抓完整站"
                    break
                next_item = page.locator(self.next_selector).first
                if not next_item.count() or not next_item.is_visible() or not next_item.is_enabled() or next_item.get_attribute("aria-disabled") == "true":
                    result.detail += "；未发现可用下一页"
                    break
                href = next_item.get_attribute("href")
                if href and not href.startswith(("javascript:", "#")):
                    target = urllib.parse.urljoin(page.url, href)
                    if not valid_url(target) or urllib.parse.urlsplit(target).netloc != urllib.parse.urlsplit(url).netloc:
                        result = failure("pagination_invalid", "下一页不是同站有效链接，需要核对配置")
                        break
                    current, navigate = target, True
                else:
                    tag = next_item.evaluate("element => element.tagName.toLowerCase()")
                    if tag not in {"a", "button"} or (tag == "button" and next_item.evaluate("element => !!element.form && element.type === 'submit'")):
                        result = failure("pagination_invalid", "下一页控件不符合只读分页条件")
                        break
                    if not pace(page.url):
                        result = failure("cooldown", "来源仍在冷却，稍后复跑")
                        break
                    next_item.click()
                    try:
                        page.wait_for_function(CHANGED, arg={"selector": self.selector, "previous": body, "minChars": self.min_chars})
                    except self._timeout_error:
                        result = failure("pagination_stalled", "点击下一页后正文没有变化")
                        break
                    if urllib.parse.urlsplit(page.url).netloc != urllib.parse.urlsplit(url).netloc:
                        result = failure("pagination_invalid", "分页跳转到其他站点，需要核对配置")
                        break
                    navigate = False
            result.fetched_at = datetime.fromtimestamp(self.clock(), timezone.utc).isoformat()
            if result.ok:
                self._store(result)
            return result
        except self._timeout_error:
            return failure("timeout", "浏览器导航或页面操作超时")
        except self._playwright_error:
            return failure("browser_error", "浏览器操作失败；检查网络、页面选择器和运行环境")
        finally:
            page.close()


class HybridFetchClient(FetchClient):
    """auto 只升级动态空壳；权限拒绝和限流保留原诊断。"""
    def __init__(self, cache_dir, *, mode="auto", browser_channel=None, browser_factory=BrowserFetchClient, **kwargs):
        super().__init__(cache_dir, **kwargs)
        if mode not in {"auto", "http", "browser"}:
            raise ValueError("mode 须为 auto/http/browser")
        self.mode, self.browser_factory = mode, browser_factory
        self.browser_channel = browser_channel
        self._renderers = {}
        self.last_cache_path = None

    def fetch(self, url, *, refresh=False, mode=None, content_selector="body",
              next_selector=None, max_pages=1, min_chars=160):
        mode = mode or self.mode
        if mode not in {"auto", "http", "browser"}:
            raise ValueError("mode 须为 auto/http/browser")
        self.last_cache_path = None
        initial = None
        if mode != "browser":
            initial = super().fetch(url, refresh=refresh)
            if mode == "http" or initial.status != "render_required":
                if initial.ok and self._path(url).exists():
                    self.last_cache_path = self._path(url)
                return initial
        key = (content_selector, next_selector, max_pages, min_chars)
        renderer = self._renderers.get(key)
        if renderer is None:
            renderer = self.browser_factory(self.cache_dir, content_selector=content_selector, next_selector=next_selector,
                max_pages=max_pages, min_chars=min_chars, timeout=self.timeout, delay=self.delay, ttl=self.ttl,
                browser_channel=self.browser_channel,
                max_wait=self.max_wait, max_bytes=self.max_bytes, sleep=self.sleep, clock=self.clock)
            renderer.next_request = self.next_request
            self._renderers[key] = renderer
        renderer.timeout, renderer.delay, renderer.cache_dir = self.timeout, self.delay, self.cache_dir
        # 同步 Playwright 驱动不能在一个线程中嵌套启动；切换配置先关闭前一实例。
        for other in self._renderers.values():
            if other is not renderer:
                other.close()
        result = renderer.fetch(url, refresh=refresh)
        if initial:
            result.attempts += initial.attempts
            result.fallback_from = initial.status
        if result.ok and renderer._path(url).exists():
            self.last_cache_path = renderer._path(url)
        return result

    def fetch_source(self, source, *, refresh=False):
        options = {key: source[key] for key in ("mode", "content_selector", "next_selector", "max_pages", "min_chars") if key in source}
        return self.fetch(source["url"], refresh=refresh, **options)

    def close(self):
        for renderer in self._renderers.values():
            renderer.close()
        self._renderers.clear()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()
