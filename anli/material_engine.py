"""可选本地引擎；EXE 仍可无依赖处理文本/Word。"""
import json
import os
from pathlib import Path
import subprocess
import sys


def extract(path):
    resources = Path(getattr(sys, '_MEIPASS', Path(__file__).resolve().parent.parent))
    root = Path(sys.executable).parent if getattr(sys, 'frozen', False) else resources
    choices = [Path(os.environ['ANLI_MATERIAL_PYTHON'])] if os.environ.get('ANLI_MATERIAL_PYTHON') else []
    choices += [root/'.venv-crawler/Scripts/python.exe', root.parent/'.venv-crawler/Scripts/python.exe',
                Path.home()/'.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe']
    if not getattr(sys, 'frozen', False):
        choices.append(Path(sys.executable))
    runtime = next((p for p in choices if p.is_file()), None)
    if not runtime:
        return {'pages': [], 'error': '本地 PDF/OCR 需要独立 Python 环境，未找到；请参阅材料识别说明。'}
    try:
        result = subprocess.run([str(runtime), str(resources/'tools/material_worker.py'), str(path.resolve())],
                                capture_output=True, timeout=100, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        return json.loads(result.stdout) if result.returncode == 0 else {'pages': [], 'error': '本地识别进程失败，未将文件发送至外部。'}
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return {'pages': [], 'error': '本地识别超时或运行时异常，未将文件发送至外部。'}
