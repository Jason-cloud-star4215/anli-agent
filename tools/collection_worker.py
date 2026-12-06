"""应用公开资料采集进程：复用现有采集、切分与原文校验。"""
from pathlib import Path
import argparse
import json
import sys
import zipfile

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from tools.browser_fetch import HybridFetchClient
from tools.collect_sources import collect
from tools.run_case_field_trial import export_candidates


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--sources', type=Path, required=True)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--cache', type=Path, required=True)
    parser.add_argument('--mode', choices=['auto', 'http', 'browser'], default='auto')
    parser.add_argument('--channel', choices=['msedge', 'chrome', 'chromium'], default='msedge')
    parser.add_argument('--refresh', action='store_true')
    args = parser.parse_args()
    sources = json.loads(args.sources.read_text(encoding='utf-8'))
    # 沿用已经实测的 #zoom 配置；HTTP 模式用于无需浏览器的可访问页面。
    for source in sources:
        source['mode'] = source.get('mode', 'auto') if args.mode == 'auto' else args.mode
    with HybridFetchClient(args.cache, browser_channel=args.channel, timeout=12,
                           retries=1, delay=.8, max_wait=15) as client:
        retrieval = collect(sources, client, args.output / 'collection.json', refresh=args.refresh)
    summary = export_candidates(sources, retrieval, args.output)
    with zipfile.ZipFile(args.output / 'sources.zip', 'w', zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(args.output.rglob('*')):
            if path.is_file() and path.name not in {'sources.zip', 'job.json', 'worker.log'}:
                archive.write(path, path.relative_to(args.output))
    if not summary['candidates']:
        raise SystemExit('没有取得符合字段检查的民事案例；请查看逐来源诊断')


if __name__ == '__main__':
    main()
