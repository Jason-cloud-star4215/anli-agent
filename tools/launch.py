"""启动或复用经健康检查确认的本项目服务，打开实际监听地址。"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request
from urllib.parse import urlparse
import webbrowser

ROOT = Path(__file__).resolve().parents[1]


def healthy(url, root=ROOT):
    try:
        parsed = urlparse(url)
        if parsed.scheme != 'http' or parsed.hostname not in ('127.0.0.1', 'localhost') or parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('', '/'):
            return False
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(url.rstrip('/') + '/api/health', timeout=.7) as response:
            payload = json.loads(response.read(16384))
        return payload.get('code') == 0 and Path(payload.get('data_dir', '')).resolve() == root.resolve() and bool(payload.get('version'))
    except (OSError, ValueError, TypeError, AttributeError):
        return False


def discover(root=ROOT, port=8765):
    try:
        saved = json.loads((root/'state/service.json').read_text(encoding='utf-8'))
        url = saved.get('url', '')
        if healthy(url, root):
            return url
    except (OSError, ValueError, AttributeError):
        pass
    for candidate in range(port, min(port+10, 65536)):
        url = f'http://127.0.0.1:{candidate}'
        if healthy(url, root):
            return url
    return None


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--no-browser', action='store_true')
    parser.add_argument('--port', type=int, default=int(os.environ.get('ANLI_PORT', '8765')))
    args = parser.parse_args()
    if not 1 <= args.port <= 65526:
        parser.error('port must be between 1 and 65526')
    url = discover(port=args.port)
    if not url:
        state = ROOT/'state'
        state.mkdir(exist_ok=True)
        env = dict(os.environ, ANLI_PORT=str(args.port), ANLI_NO_BROWSER='1', PYTHONIOENCODING='utf-8')
        with (state/'server.stdout.log').open('ab') as output, (state/'server.stderr.log').open('ab') as errors:
            child = subprocess.Popen([sys.executable, '-u', str(ROOT/'app.py')], cwd=ROOT, env=env,
                                     stdout=output, stderr=errors, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        deadline = time.monotonic()+30
        while time.monotonic() < deadline:
            url = discover(port=args.port)
            if url:
                break
            if child.poll() is not None:
                break
            time.sleep(.2)
        if not url:
            print('Startup did not finish. Check state/server.stderr.log and try again.')
            return 1
    print('Anli: '+url)
    if not args.no_browser:
        webbrowser.open(url)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
