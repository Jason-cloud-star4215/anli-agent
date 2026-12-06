"""有界、可观察的公开资料采集；候选只进入发布稿文字参照。"""
from __future__ import annotations

from datetime import datetime, timezone
import json
import os
from pathlib import Path
from .atomic import replace
import re
import shutil
import subprocess
import sys
import threading
import uuid


def read_json(path, default):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')
    try:
        replace(temporary, path)
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


class CollectionService:
    def __init__(self, root: Path, resources: Path):
        self.root, self.resources = Path(root), Path(resources)
        self.jobs = self.root / 'artifacts' / 'collection_jobs'
        self.index = self.root / 'state' / 'collected_cases.json'
        self.lock = threading.Lock()
        self.active = None
        self.pending = []

    def sources(self):
        raw = read_json(self.resources / 'data' / 'collection_field_trial_sources.json', [])
        return [dict(source, id=str(i)) for i, source in enumerate(raw)]

    def runtime(self):
        choices = [self.root / '.venv-crawler' / 'Scripts' / 'python.exe',
                   self.root.parent / '.venv-crawler' / 'Scripts' / 'python.exe']
        if os.environ.get('ANLI_CRAWLER_PYTHON'):
            choices.insert(0, Path(os.environ['ANLI_CRAWLER_PYTHON']))
        if not getattr(sys, 'frozen', False):
            choices.append(Path(sys.executable))
        system_python = shutil.which('python')
        if system_python:
            choices.append(Path(system_python))
        return next((path for path in choices if path.is_file()), None)

    def overview(self):
        paths = sorted(self.jobs.glob('*/job.json'), key=lambda p: p.stat().st_mtime, reverse=True)
        recent = self.job(paths[0].parent.name) if paths else None
        return {'sources': self.sources(), 'runtime_available': self.runtime() is not None,
                'latest': recent, 'library_count': len(self.records()),
                'active': self.active}

    def records(self):
        seed = read_json(self.resources / 'data' / 'cases.collected.seed.json', [])
        combined = {c['case_id']: c for c in seed}
        combined.update({c['case_id']: c for c in read_json(self.index, [])})
        return list(combined.values())

    def start(self, selected, mode='auto', refresh=False):
        if mode not in {'auto', 'http', 'browser'}:
            raise ValueError('采集方式无效')
        if not isinstance(selected, list) or not selected or len(selected) > 4:
            raise ValueError('请选择一至四个公开来源')
        allowed = {source['id']: source for source in self.sources()}
        if any(not isinstance(i, str) or i not in allowed for i in selected):
            raise ValueError('来源无效')
        python = self.runtime()
        if not python:
            raise ValueError('采集需要 Python；请按浏览器采集说明准备独立环境')
        with self.lock:
            task_id = uuid.uuid4().hex[:12]
            output = self.jobs / task_id
            output.mkdir(parents=True)
            sources = [allowed[i] for i in dict.fromkeys(selected)]
            write_json(output / 'sources.json', sources)
            queued = bool(self.active)
            write_json(output / 'job.json', {'id': task_id, 'state': 'QUEUED' if queued else 'RUNNING',
                'started_at': datetime.now(timezone.utc).isoformat(), 'source_count': len(sources),
                'mode': mode, 'refresh': bool(refresh), 'selected': list(dict.fromkeys(selected)),
                'message': '已入队，等待当前任务完成' if queued else '正在获取公开原文', 'added': 0})
            if queued:
                self.pending.append((task_id, python, mode, bool(refresh)))
            else:
                self.active = task_id
                threading.Thread(target=self._run, args=(task_id, python, mode, bool(refresh)), daemon=True).start()
        return self.job(task_id)

    def job(self, task_id):
        if not re.fullmatch(r'[0-9a-f]{12}', task_id or ''):
            return None
        output = self.jobs / task_id
        job = read_json(output / 'job.json', None)
        if not job:
            return None
        if job['state'] in ('RUNNING', 'QUEUED') and self.active != task_id and not any(t[0] == task_id for t in self.pending):
            job['state'], job['message'] = 'INTERRUPTED', '应用已重启，任务中断；重新采集将复用有效缓存'
        report = read_json(output / 'collection.json', {'results': []})
        # 前端只取得来源诊断，不公开机器本地路径。
        job['results'] = [{k: v for k, v in row.items() if k != 'cache_path'} for row in report['results']]
        job['completed'] = len(job['results'])
        job['quality'] = read_json(output / 'quality.json', {})
        qualities = {a['url']: a.get('quality') for a in job['quality'].get('articles', [])}
        for row in job['results']:
            row['quality'] = qualities.get(row['url'])
        job['download_available'] = (output / 'sources.zip').is_file()
        job['can_resume'] = job['state'] in ('FAILED', 'PARTIAL', 'INTERRUPTED')
        return job

    def resume(self, task_id):
        job = self.job(task_id)
        if not job or not job.get('can_resume'):
            raise ValueError('该采集任务无需续跑')
        sources = read_json(self.jobs/task_id/'sources.json', [])
        failed = {r['url'] for r in job['results'] if r.get('status') != 'ok' or r.get('quality') != 'count_matched'}
        selected = [s['id'] for s in sources if not job['results'] or s['url'] in failed or not any(r['url'] == s['url'] for r in job['results'])]
        return self.start(selected or [s['id'] for s in sources], job['mode'], False)

    def _run(self, task_id, python, mode, refresh):
        output = self.jobs / task_id
        command = [str(python), '-u', str(self.resources / 'tools' / 'collection_worker.py'),
                   '--sources', str(output / 'sources.json'), '--output', str(output),
                   '--cache', str(self.root / 'cache' / 'collection'), '--mode', mode,
                   '--channel', os.environ.get('ANLI_CRAWLER_CHANNEL', 'msedge')]
        if refresh:
            command.append('--refresh')
        job = read_json(output / 'job.json', {})
        job.update(state='RUNNING', message='正在获取公开原文')
        write_json(output/'job.json', job)
        env = dict(os.environ, PYTHONIOENCODING='utf-8', ANLI_DISABLE_LLM='1')
        env.pop('PYTHONHOME', None)
        env.pop('PYTHONPATH', None)
        try:
            with (output / 'worker.log').open('w', encoding='utf-8') as log:
                process = subprocess.Popen(command, cwd=self.resources, env=env,
                    stdout=log, stderr=subprocess.STDOUT,
                    creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
                try:
                    code = process.wait(timeout=240)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    raise RuntimeError('采集超过四分钟预算，已停止；可重新运行复用缓存')
            candidates = read_json(output / 'cases.candidates.json', [])
            quality = read_json(output / 'quality.json', {})
            if code != 0 or not candidates:
                job.update(state='FAILED', message='没有完成可用资料采集，请查看下方来源状态与处理建议')
            else:
                added = self._merge(candidates, task_id)
                partial = any(a['fetch_status'] != 'ok' or a.get('quality') != 'count_matched'
                              for a in quality.get('articles', []))
                job.update(state='PARTIAL' if partial else 'COMPLETED', added=added,
                    message=f'取得 {len(candidates)} 件发布稿案例，新增 {added} 件文字参照；字段待人工核对')
        except Exception as error:
            job.update(state='FAILED', message=str(error)[:200])
        finally:
            job['finished_at'] = datetime.now(timezone.utc).isoformat()
            write_json(output / 'job.json', job)
            with self.lock:
                self.active = None
                if self.pending:
                    next_job = self.pending.pop(0)
                    self.active = next_job[0]
                    threading.Thread(target=self._run, args=next_job, daemon=True).start()

    def _merge(self, candidates, task_id):
        current = self.records()
        before = len(current)
        indexed = {c['case_id']: c for c in current}
        allowed = {s['url'] for s in self.sources()}
        for candidate in candidates:
            if (candidate.get('source_url') not in allowed or not candidate.get('parsed_fields_in_source')
                or candidate.get('human_verified') is not False
                or any(not isinstance(candidate.get(k), str) or not candidate[k] for k in
                       ('case_id', 'case_name', 'facts', 'holding', 'source_case_text'))):
                continue
            candidate = dict(candidate, job_id=task_id)
            indexed[candidate['case_id']] = candidate
        write_json(self.index, list(indexed.values()))
        return len(indexed) - before

    def library(self, query=''):
        from .case_search import search
        return search(self.records(), query)

    def published_store(self, base):
        from .published_cases import PublishedCaseStore, case_from_dict
        records = list(base.records)
        seen = {(c.source_url, c.case_name or c.title) for c in records}
        for c in self.library():
            key = (c['source_url'], c['case_name'] or c['title'])
            if key in seen:
                continue
            seen.add(key)
            records.append(case_from_dict(dict(c, amounts=[str(a) for a in c.get('amount_mentions', [])],
                case_no='、'.join(c.get('case_numbers', [])), review_pending=True)))
        return PublishedCaseStore(records)
