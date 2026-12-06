"""可复跑的公共来源采集与诊断，不把 HTTP 成功等同于案例入库。"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import json
from pathlib import Path

try:
    from tools.web_fetch import FetchClient
    from tools.browser_fetch import HybridFetchClient
except ModuleNotFoundError:
    from web_fetch import FetchClient
    from browser_fetch import HybridFetchClient

ROOT = Path(__file__).resolve().parent.parent
NEXT_ACTION = {
    "ok": "进入正文解析与法律字段核对，不能自动视为已核验判决",
    "render_required": "使用 auto/browser 模式获取渲染正文",
    "render_timeout": "检查正文选择器、等待预算或来源加载状态",
    "browser_unavailable": "安装独立采集环境与 Chromium 后复跑",
    "browser_error": "检查页面选择器、浏览器运行环境与网络",
    "pagination_stalled": "分页重复或未变化，检查下一页选择器",
    "pagination_invalid": "检查分页控件或跨站跳转，核对来源配置",
    "challenge": "需要用户完成验证，或改用已授权的数据入口",
    "login_required": "接入有效授权会话或供应商 API/MCP",
    "forbidden": "检查来源访问条件和替代权威入口，不重复轰炸该地址",
    "not_found": "重新发现栏目入口或核对原文地址",
    "rate_limited": "尊重来源冷却时间，稍后复跑",
    "cooldown": "等待来源冷却后复跑",
    "attachment": "转 PDF/文档解析流程（本工具不解析附件）",
    "too_large": "评估内容类型后调整响应上限",
    "tls_error": "检查本机时间、证书和来源 TLS 配置",
    "invalid_url": "修正来源 URL",
}


def collect(sources: list[dict], client: FetchClient, report_path: Path, *, refresh=False) -> dict:
    """每个 URL 完成即保存进度；复跑依靠有效缓存跳过已取得正文。"""
    report = {"generated_at": datetime.now(timezone.utc).isoformat(), "results": []}
    report_path.parent.mkdir(parents=True, exist_ok=True)
    for source in sources:
        result = client.fetch_source(source, refresh=refresh) if hasattr(client, "fetch_source") else client.fetch(source["url"], refresh=refresh)
        row = {"name": source.get("name", source["url"]), **result.summary()}
        row["next_action"] = NEXT_ACTION.get(result.status, "临时故障有限重试后仍失败，检查网络或稍后复跑")
        cache_path = client.last_cache_path if hasattr(client, "last_cache_path") else client._path(source["url"])
        if result.ok and cache_path and cache_path.exists():
            row["cache_path"] = str(cache_path)
        report["results"].append(row)
        report["counts"] = dict(Counter(r["status"] for r in report["results"]))
        temp = report_path.with_suffix(".tmp")
        temp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        temp.replace(report_path)
        report_path.with_suffix(".md").write_text(render(report), encoding="utf-8")
        print(f"{row['name']}: {result.status} · {result.attempts} 次请求 · {row['text_chars']} 字符", flush=True)
    return report


def render(report: dict) -> str:
    lines = ["# 权威来源采集诊断", "", f"时间：{report['generated_at']}", "",
             "成功仅表示取得通过基础页面检查的文本，不代表完整判决或法律字段已核验。", "",
             "主页面请求数不包含浏览器加载的脚本、图片与接口请求。", "",
             "| 来源 | 方式 | 状态 / HTTP | 主页面请求数 | 缓存命中 | 字符数 | 后续处理 |",
             "| --- | --- | --- | --- | --- | --- | --- |"]
    def cell(value):
        return str(value).replace("|", "\\|").replace("\n", " ").replace("\r", " ")
    for row in report["results"]:
        lines.append("| " + " | ".join(map(cell, [row["name"], row.get("method", "http"), f"{row['status']} / {row['http_status']}",
            row["attempts"], "是" if row["cached"] else "否", row["text_chars"], row["next_action"]])) + " |")
    for row in report["results"]:
        lines += ["", f"## {cell(row['name'])}", "", f"来源：{row['url']}", "", row["detail"]]
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, default=ROOT / "data" / "collection_sources.json")
    parser.add_argument("--url", action="append", help="可重复指定，覆盖默认清单")
    parser.add_argument("--report", type=Path, default=ROOT / "artifacts" / "collection_report.json")
    parser.add_argument("--refresh", action="store_true", help="忽略成功缓存重新请求")
    parser.add_argument("--timeout", type=float, default=12)
    parser.add_argument("--retries", type=int, default=2)
    parser.add_argument("--max-wait", type=float, default=20)
    parser.add_argument("--mode", choices=("auto", "http", "browser"), default="auto")
    parser.add_argument("--browser-channel", choices=("chromium", "chrome", "msedge"), help="可使用本机已安装的 Chrome/Edge")
    parser.add_argument("--content-selector", help="正文 CSS 选择器，指定时强制 browser 模式")
    parser.add_argument("--next-selector", help="下一页链接/控件的选择器，指定时强制 browser 模式")
    parser.add_argument("--max-pages", type=int, help="浏览器最多读取页数（1–50）")
    parser.add_argument("--min-chars", type=int, help="正文至少可读字符数")
    args = parser.parse_args()
    if args.timeout <= 0 or args.retries < 0 or args.max_wait < 0:
        parser.error("timeout 必须大于零，retries 和 max-wait 不能小于零")
    sources = [{"url": url} for url in args.url] if args.url else json.loads(args.sources.read_text(encoding="utf-8"))
    if not isinstance(sources, list) or not sources or any(not isinstance(s, dict) or not isinstance(s.get("url"), str) for s in sources):
        parser.error("来源清单须为非空数组，每项包含字符串 url，可选 name")
    for source in sources:
        for key in ("content_selector", "next_selector", "max_pages", "min_chars"):
            value = getattr(args, key)
            if value is not None:
                source[key] = value
        if args.content_selector or args.next_selector:
            source["mode"] = "browser"
        if source.get("mode", args.mode) not in {"auto", "http", "browser"}:
            parser.error("来源 mode 须为 auto/http/browser")
        pages, chars = source.get("max_pages", 1), source.get("min_chars", 160)
        if not isinstance(pages, int) or not 1 <= pages <= 50 or not isinstance(chars, int) or chars < 1:
            parser.error("来源 max_pages 须为 1–50，min_chars 须大于零")
    with HybridFetchClient(ROOT / "cache" / "collection", mode=args.mode, timeout=args.timeout,
                           retries=args.retries, max_wait=args.max_wait, browser_channel=args.browser_channel) as client:
        collect(sources, client, args.report, refresh=args.refresh)
    print(f"诊断报告：{args.report.with_suffix('.md')}")


if __name__ == "__main__":
    main()
