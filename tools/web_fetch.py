"""公共网页采集：可诊断错误、有效缓存、限速和有界恢复。"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
from pathlib import Path
import re
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request


@dataclass
class FetchResult:
    url: str
    status: str
    detail: str
    text: str = ""
    http_status: int = 0
    attempts: int = 0
    cached: bool = False
    final_url: str = ""
    fetched_at: str = ""
    method: str = "http"
    page_urls: list[str] = field(default_factory=list)
    fallback_from: str = ""

    @property
    def ok(self) -> bool:
        return self.status == "ok"

    def summary(self) -> dict:
        result = asdict(self)
        result["text_chars"] = len(result.pop("text"))
        return result


class FetchError(OSError):
    def __init__(self, result: FetchResult):
        self.result = result
        super().__init__(f"{result.status}: {result.detail}")


def content_problem(text: str, content_type: str = "text/html") -> tuple[str, str] | None:
    if not text.strip():
        return "empty", "响应没有正文"
    if "html" not in content_type:
        return None
    title = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
    title_text = re.sub(r"<[^>]+>", "", title.group(1)).strip() if title else ""
    plain = re.sub(r"<(script|style)\b[^>]*>[\s\S]*?</\1>", "", text, flags=re.I)
    plain = re.sub(r"<[^>]+>", " ", plain)
    plain = re.sub(r"\s+", " ", plain).strip()
    if re.search(r"just a moment|attention required|robot check|人机验证|安全验证|访问验证", title_text, re.I):
        return "challenge", "返回验证页面，需要用户验证或改用授权数据入口"
    if len(plain) < 2000 and re.search(r"verify you are human|checking your browser|cf-chl-|请完成.{0,8}验证|请输入验证码", text, re.I):
        return "challenge", "响应包含人机验证，不能作为案例正文"
    if re.search(r"^(登录|用户登录|会员登录|sign in|log in)([\s\-_|—]|$)", title_text, re.I) and len(plain) < 2000:
        return "login_required", "返回登录页面，需要有效授权会话"
    if re.search(r"页面不存在|页面未找到|404|page not found", title_text, re.I) and len(plain) < 2000:
        return "not_found", "虽然返回 HTTP 200，但内容是页面不存在提示"
    if len(plain) < 160 and re.search(r"<script\b", text, re.I) and re.search(r"id=[\"'](?:app|root|__next)[\"']|enable javascript|启用.{0,3}javascript", text, re.I):
        return "render_required", "静态响应只有脚本框架，需要浏览器渲染后采集"
    if not plain:
        return "empty", "HTML 没有可读文本"
    return None


def retry_after(value: str | None, now: float) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            date = parsedate_to_datetime(value)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            return max(0.0, date.timestamp() - now)
        except (ValueError, TypeError, OverflowError):
            return None


class FetchClient:
    def __init__(self, cache_dir: str | Path, *, timeout: float = 15,
                 retries: int = 2, delay: float = .8, ttl: float = 21600,
                 max_wait: float = 20, max_bytes: int = 5_000_000,
                 opener=None, sleep=None, clock=None):
        self.cache_dir = Path(cache_dir)
        self.timeout, self.retries, self.delay, self.ttl = timeout, retries, delay, ttl
        self.max_wait, self.max_bytes = max_wait, max_bytes
        self.opener = opener or urllib.request.urlopen
        self.sleep, self.clock = sleep or time.sleep, clock or time.time
        self.next_request: dict[str, float] = {}

    def _path(self, url: str) -> Path:
        return self.cache_dir / (hashlib.sha256(url.encode()).hexdigest() + ".json")

    def _cached(self, url: str) -> FetchResult | None:
        try:
            record = json.loads(self._path(url).read_text(encoding="utf-8"))
            age = self.clock() - record["saved_at"]
            result = FetchResult(**record["result"])
            if result.url != url or not 0 <= age < self.ttl or not result.ok:
                return None
            if not isinstance(result.text, str) or content_problem(result.text, record["content_type"]):
                return None
            result.cached, result.attempts = True, 0
            return result
        except (OSError, ValueError, KeyError, TypeError):
            return None

    def _store(self, result: FetchResult, content_type="text/html") -> None:
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            path = self._path(result.url)
            temp = path.with_suffix(".tmp")
            temp.write_text(json.dumps({"saved_at": self.clock(), "content_type": content_type,
                "result": asdict(result)}, ensure_ascii=False), encoding="utf-8")
            temp.replace(path)
        except OSError:
            result.detail += "；磁盘缓存写入失败，本次正文仍可使用"

    def fetch(self, url: str, *, refresh: bool = False) -> FetchResult:
        try:
            parsed = urllib.parse.urlsplit(url)
            valid_host = parsed.hostname
            parsed.port
        except ValueError:
            return FetchResult(url, "invalid_url", "URL 格式无效")
        if parsed.scheme not in {"https", "http"} or not valid_host or parsed.username:
            return FetchResult(url, "invalid_url", "只支持不含账号口令的 HTTP(S) URL")
        cached = None if refresh else self._cached(url)
        if cached:
            return cached
        host = parsed.netloc
        result = FetchResult(url, "network_error", "请求尚未完成")
        for attempt in range(1, self.retries + 2):
            wait = max(0, self.next_request.get(host, 0) - self.clock())
            if wait > self.max_wait:
                return FetchResult(url, "cooldown", "来源仍在冷却，稍后继续采集", attempts=attempt - 1)
            if wait:
                self.sleep(wait)
            started = self.clock()
            request = urllib.request.Request(url, headers={
                "User-Agent": "AnliResearchCollector/1.0",
                "Accept": "text/html,application/json,text/plain;q=0.9,*/*;q=0.5",
                "Accept-Language": "zh-CN,zh;q=0.9",
            })
            content_type = ""
            retry_wait = None
            can_retry = False
            try:
                with self.opener(request, timeout=self.timeout) as response:
                    status = response.status
                    content_type = response.headers.get("Content-Type", "text/html")
                    raw = response.read(self.max_bytes + 1)
                    final_url = response.geturl()
                if len(raw) > self.max_bytes:
                    result = FetchResult(url, "too_large", "响应超过配置上限，未缓存截断内容", http_status=status)
                elif not any(x in content_type.lower() for x in ("text/", "json", "xml", "html")):
                    result = FetchResult(url, "attachment", "响应是附件，需要文档解析流程", http_status=status, final_url=final_url)
                else:
                    match = re.search(r"charset=([\w-]+)", content_type, re.I)
                    encodings = [match.group(1)] if match else []
                    encodings += ["utf-8-sig", "gb18030"]
                    text = None
                    for encoding in encodings:
                        try:
                            text = raw.decode(encoding)
                            break
                        except (UnicodeDecodeError, LookupError):
                            continue
                    if text is None:
                        result = FetchResult(url, "decode_error", "字符编码无法可靠解码，未缓存", http_status=status)
                    else:
                        problem = content_problem(text, content_type)
                        result = FetchResult(url, problem[0] if problem else "ok",
                            problem[1] if problem else "已读取正文；法律字段仍须解析核对",
                            text if not problem else "", status, final_url=final_url)
            except urllib.error.HTTPError as exc:
                code = exc.code
                labels = {401: ("login_required", "需要授权登录"),
                          403: ("forbidden", "服务器拒绝访问，需检查权限或数据入口"),
                          404: ("not_found", "页面不存在，需重新发现入口"),
                          429: ("rate_limited", "服务器限流，已设置来源冷却")}
                state, detail = labels.get(code, ("http_error", f"服务器返回 HTTP {code}"))
                result = FetchResult(url, state, detail, http_status=code)
                can_retry = code in {408, 429, 500, 502, 503, 504}
                retry_wait = retry_after(exc.headers.get("Retry-After") if exc.headers else None, self.clock())
                exc.close()
            except (TimeoutError, urllib.error.URLError, OSError) as exc:
                reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
                if isinstance(reason, ssl.SSLError):
                    result = FetchResult(url, "tls_error", "TLS/证书验证失败，未关闭验证")
                elif isinstance(reason, TimeoutError):
                    result = FetchResult(url, "timeout", "连接或读取超时")
                    can_retry = True
                else:
                    result = FetchResult(url, "network_error", "连接失败或名称解析失败")
                    can_retry = True
            result.attempts = attempt
            result.fetched_at = datetime.fromtimestamp(self.clock(), timezone.utc).isoformat()
            latency = max(0, self.clock() - started)
            self.next_request[host] = self.clock() + max(self.delay, min(5, latency / 2))
            if result.ok:
                self._store(result, content_type)
                return result
            if can_retry:
                backoff = retry_wait if retry_wait is not None else 2 ** attempt
                self.next_request[host] = max(self.next_request[host], self.clock() + backoff)
                if attempt <= self.retries and backoff <= self.max_wait:
                    continue
            return result
        return result

    def text(self, url: str, *, refresh: bool = False) -> str:
        result = self.fetch(url, refresh=refresh)
        if not result.ok:
            raise FetchError(result)
        return result.text
