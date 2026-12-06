"""隔离的本地 PDF/OCR 进程：stdout 只写 JSON，文档不离开本机。"""
import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time


def ocr(path, timeout=30):
    shell = Path(os.environ.get('SystemRoot', r'C:\Windows')) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    if not shell.is_file():
        raise RuntimeError('Windows OCR 运行时不可用')
    result = subprocess.run([str(shell), '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                            '-File', str(Path(__file__).with_name('local_ocr.ps1')), '-ImagePath', str(path.resolve())],
                            capture_output=True, timeout=timeout, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
    if result.returncode:
        raise RuntimeError('本地 OCR 未完成：'+result.stderr.decode('utf-8', errors='replace')[:250])
    return result.stdout.decode('utf-8-sig').strip()


def read(path):
    if path.suffix.lower() != '.pdf':
        text = ocr(path)
        return {'pages': [{'locator': '图片1', 'text': text, 'method': 'Windows中文OCR'}], 'engine': 'Windows中文OCR', 'partial': False}
    from pypdf import PdfReader
    reader = PdfReader(path)
    if reader.is_encrypted and not reader.decrypt(''):
        raise RuntimeError('PDF已加密，请提供可读取副本')
    pages = []
    deadline = time.monotonic()+75
    partial = len(reader.pages)>30
    renderer = os.environ.get('ANLI_PDFTOPPM') or shutil.which('pdftoppm')
    for i, page in enumerate(reader.pages[:30], 1):
        method = 'PDF文本层'
        if time.monotonic()>=deadline:
            partial=True
            break
        try:
            text = page.extract_text() or ''
            if len(text.strip()) < 12 and renderer:
                with tempfile.TemporaryDirectory() as directory:
                    target = Path(directory)/'page'
                    subprocess.run([renderer, '-f', str(i), '-l', str(i), '-singlefile', '-scale-to', '2400',
                                    '-png', str(path), str(target)], check=True, capture_output=True, timeout=max(.1,min(20,deadline-time.monotonic())),
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                    text, method = ocr(target.with_suffix('.png'),timeout=max(.1,min(30,deadline-time.monotonic()))), 'PDF本地OCR'
        except Exception as error:
            partial=True
            pages.append({'locator':f'第{i}页','text':'','method':method,'error':'本页抽取失败：'+str(error)[:160]})
            continue
        partial = partial or len(text)>12000
        pages.append({'locator': f'第{i}页', 'text': text[:12000], 'method': method})
    return {'pages': pages, 'engine': 'pypdf/Windows中文OCR',
            'partial': partial or any(not p['text'].strip() for p in pages), 'page_count': len(reader.pages),
            'processed_pages':len(pages), 'notice':'每次最多30页、75秒；失败页和预算之外的页未解析，已成功页面保留。'}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('path', type=Path)
    args = parser.parse_args()
    try:
        result = read(args.path)
        result['error'] = '' if any(p['text'].strip() for p in result['pages']) else '未读到正文；扫描PDF需要本地pdftoppm及中文OCR语言包。'
    except Exception as error:
        result = {'pages': [], 'error': str(error)[:350]}
    print(json.dumps(result, ensure_ascii=True))


if __name__ == '__main__':
    main()
