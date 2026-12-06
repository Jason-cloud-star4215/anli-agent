"""实际抓取公开案例汇编，产出可追溯候选数据包和逐篇质量结果。"""
from __future__ import annotations

import argparse
from collections import Counter
import csv
from datetime import datetime, timezone
import hashlib
from html.parser import HTMLParser
import json
from pathlib import Path
import re
import sys
import time
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tools.browser_fetch import HybridFetchClient
from tools.collect_sources import collect
from tools.fetch_cases import find_amounts, find_case_nos
from tools.fetch_published_cases import cut_cases, looks_criminal, page_title, to_text


def normalized(text):
    return re.sub(r"\s+", " ", text).strip()


def article_body(document: str, selector: str = '#zoom') -> str:
    """只提取已核对的最高法正文模板；缺正文时不拿导航凑案例。"""
    if selector not in {'#zoom', '.txt_txt'}:
        return ''
    class BodyParser(HTMLParser):
        def __init__(self):
            super().__init__(convert_charrefs=False)
            self.depth = 0
            self.parts = []

        def handle_starttag(self, tag, attrs):
            attributes = dict(attrs)
            matches = (attributes.get('id') == 'zoom' if selector == '#zoom'
                       else 'txt_txt' in attributes.get('class', '').split())
            if not self.depth and tag == 'div' and matches:
                self.depth = 1
            elif self.depth:
                if tag == 'div':
                    self.depth += 1
                self.parts.append(self.get_starttag_text())

        def handle_endtag(self, tag):
            if self.depth:
                if tag == 'div':
                    self.depth -= 1
                if self.depth:
                    self.parts.append(f'</{tag}>')

        def handle_data(self, text):
            if self.depth:
                self.parts.append(text)

        def handle_entityref(self, name):
            self.handle_data(f'&{name};')

        def handle_charref(self, name):
            self.handle_data(f'&#{name};')
    parser = BodyParser()
    parser.feed(document)
    return ''.join(parser.parts)


def export_candidates(sources, retrieval, output):
    """只做字段完整性与原文字串核对，保留待人工核验身份。"""
    output = Path(output)
    raw_dir = output / "raw"
    raw_dir.mkdir(parents=True, exist_ok=True)
    candidates, exclusions, articles, seen = [], [], [], set()
    for source, row in zip(sources, retrieval["results"]):
        article = {"name": source["name"], "url": source["url"], "fetch_status": row["status"],
                   "expected_cases": source.get("expected_cases"), "parsed_cases": 0, "accepted": 0, "excluded": 0}
        articles.append(article)
        if row["status"] != "ok" or not row.get("cache_path"):
            article["quality"] = "fetch_failed"
            continue
        doc = json.loads(Path(row["cache_path"]).read_text(encoding="utf-8"))["result"]["text"]
        body = doc
        if row.get('method') == 'http' and source.get('content_selector'):
            body = article_body(doc, source['content_selector'])
            if not body.strip():
                article['quality'] = 'body_not_found'
                continue
        text = to_text(body)
        article_id = hashlib.sha256(source["url"].encode()).hexdigest()[:16]
        raw_html, raw_text = raw_dir / f"{article_id}.html", raw_dir / f"{article_id}.txt"
        raw_html.write_text(doc, encoding="utf-8")
        raw_text.write_text(text, encoding="utf-8")
        article["text_chars"] = len(text)
        article["raw_text"] = str(raw_text.relative_to(output))
        parsed = cut_cases(text)
        article["parsed_cases"] = len(parsed)
        original = normalized(text)
        for index, case in enumerate(parsed, 1):
            reason = ""
            probe = " ".join([case["title"], case["case_name"], case["text"]])
            fingerprint = hashlib.sha256(normalized(probe).encode()).hexdigest()
            if looks_criminal(probe):
                reason = "criminal_or_administrative: 规则识别到刑事/行政内容，排除民事候选"
            elif not case["case_name"] or len(case["facts"]) < 20 or len(case["holding"]) < 20:
                reason = "missing_fields: 缺案名、基本案情或裁判结果"
            elif not all(normalized(case[key]) in original for key in ("title", "case_name", "facts", "holding")):
                reason = "source_mismatch: 字段无法在本次原文定位"
            elif fingerprint in seen:
                reason = "duplicate: 内容重复"
            if reason:
                exclusions.append({"source_url": source["url"], "index": index, "title": case["title"], "reason": reason})
                article["excluded"] += 1
                continue
            seen.add(fingerprint)
            candidates.append({
                "case_id": f"spc-field-{article_id}-{index}", "source_name": "最高人民法院官网·典型案例发布稿",
                "source_url": source["url"], "published_date": source.get("published_date", ""),
                "fetched_at": row["fetched_at"], "article_title": page_title(doc), "index": index,
                "title": case["title"], "case_name": case["case_name"], "cause": source["cause"],
                "facts": case["facts"], "holding": case["holding"], "meaning": case["meaning"],
                "amount_mentions": find_amounts(case["text"], limit=20),
                "case_numbers": find_case_nos(case["text"]), "source_case_text": case["text"],
                "source_text_file": str(raw_text.relative_to(output)), "source_html_file": str(raw_html.relative_to(output)),
                "source_html_sha256": hashlib.sha256(doc.encode()).hexdigest(),
                "content_sha256": fingerprint, "parsed_fields_in_source": True,
                "tier": "published", "human_verified": False,
                "note": "官方发布的典型案例稿，非判决书全文；仅通过字段完整性与原文字串核对，金额表述不自动等同于判赔金额",
            })
            article["accepted"] += 1
        article["quality"] = "count_matched" if article["expected_cases"] == len(parsed) else "count_mismatch"
    (output / "cases.candidates.json").write_text(json.dumps(candidates, ensure_ascii=False, indent=2), encoding="utf-8")
    (output / "excluded.json").write_text(json.dumps(exclusions, ensure_ascii=False, indent=2), encoding="utf-8")
    with (output / "cases.candidates.csv").open("w", encoding="utf-8-sig", newline="") as file:
        columns = ["case_id", "cause", "case_name", "title", "published_date", "facts", "holding", "source_url", "human_verified"]
        writer = csv.DictWriter(file, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(candidates)
    summary = {"generated_at": datetime.now(timezone.utc).isoformat(), "articles": articles,
               "candidates": len(candidates), "excluded": len(exclusions),
               "cause_counts": dict(Counter(c["cause"] for c in candidates)),
               "with_amount_mentions": sum(bool(c["amount_mentions"]) for c in candidates)}
    (output / "quality.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    lines = ["# 爬虫实战结果", "", f"采集时间：{summary['generated_at']}", "",
             f"取得 {sum(a['fetch_status'] == 'ok' for a in articles)}/{len(articles)} 篇网页；拆出 {sum(a['parsed_cases'] for a in articles)} 件，保留 {len(candidates)} 件民事候选，排除 {len(exclusions)} 件。", "",
             "| 来源汇编 | 抓取 | 官方件数 | 拆分件数 | 保留 | 排除 |",
             "| --- | --- | --- | --- | --- | --- |"]
    for article in articles:
        lines.append(f"| [{article['name']}]({article['url']}) | {article['fetch_status']} | {article['expected_cases']} | {article['parsed_cases']} | {article['accepted']} | {article['excluded']} |")
    lines += ["", "## 数据质量", "",
              "保留的候选均有案名、基本案情、裁判结果与来源链接，并逐项检查这些字串能在保存的原文定位。每篇正文保留 HTML、文本与 SHA256；浏览器采集选择 #zoom，排除导航和相关新闻。发布日期来自首轮同 URL 发布头部核对。", "",
              "候选全部 human_verified=false，未写入应用实证金额库。数字字段仅为原文金额表述，不自动当作最终判赔数。", "",
              "本次是四篇精选公开案例的小样本实战，不能证明全站覆盖或受限网站可访问。", "",
              "## 可查看文件", "", "- cases.candidates.csv：表格浏览", "- cases.candidates.json：结构化候选", "- raw/：保存的公开原文", "- excluded.json：排除条目与原因", "- collection.md：采集诊断", "",
              "## 候选目录", ""]
    for case in candidates:
        lines.append(f"- {case['case_name']} · [来源]({case['source_url']})")
    if exclusions:
        lines += ["", "## 排除记录", ""]
        lines += [f"- {item['title']}：{item['reason']}" for item in exclusions]
    (output / "实战结果.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sources", type=Path, default=ROOT / "data" / "collection_field_trial_sources.json")
    parser.add_argument("--output", type=Path, default=ROOT / "artifacts" / "field_trial_20261004")
    parser.add_argument("--refresh", action="store_true")
    parser.add_argument("--browser-channel", default="msedge", choices=("msedge", "chrome", "chromium"))
    args = parser.parse_args()
    sources = json.loads(args.sources.read_text(encoding="utf-8"))
    started = time.perf_counter()
    with HybridFetchClient(ROOT / "cache" / "collection", browser_channel=args.browser_channel,
                           timeout=12, retries=1, delay=.8) as client:
        retrieval = collect(sources, client, args.output / "collection.json", refresh=args.refresh)
    phase = "live" if args.refresh else "rerun"
    for suffix in ("json", "md"):
        (args.output / f"collection.{phase}.{suffix}").write_bytes((args.output / f"collection.{suffix}").read_bytes())
    summary = export_candidates(sources, retrieval, args.output)
    summary["seconds"] = round(time.perf_counter() - started, 2)
    (args.output / "quality.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    package = args.output.parent / "爬虫实战数据包-20261004.zip"
    with zipfile.ZipFile(package, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(args.output.rglob("*")):
            if path.is_file():
                archive.write(path, str(Path("爬虫实战数据包") / path.relative_to(args.output)))
    print(json.dumps({"candidates": summary["candidates"], "excluded": summary["excluded"], "seconds": summary["seconds"], "package": str(package)}, ensure_ascii=True))


if __name__ == "__main__":
    main()
