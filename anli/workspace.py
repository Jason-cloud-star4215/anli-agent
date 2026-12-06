"""用户工作副本与乐观版本锁。原报告不被用户编辑覆盖。"""
from datetime import datetime, timezone
import hashlib
import re
import threading
from .collection import read_json, write_json
from .state import _redact_deep


def action_id(item):
    return hashlib.sha256(str(item.get('action', '')).encode('utf-8')).hexdigest()[:16]


def changes_between(before, after):
    old = {x['item']: x for x in before.get('item_findings', [])}
    new = {x['item']: x for x in after.get('item_findings', [])}
    changes = []
    for name in dict.fromkeys([*old, *new]):
        prev, row = old.get(name, {}), new.get(name, {})
        if (prev.get('status'), prev.get('counted'), prev.get('basis')) != (row.get('status'), row.get('counted'), row.get('basis')):
            changes.append({'item': name, 'before_status': prev.get('status', '未列入'),
                            'after_status': row.get('status', '本轮未列入'), 'before_amount': prev.get('counted', 0),
                            'after_amount': row.get('counted', 0), 'reason': row.get('basis', '本轮未列入；请核对修改后的请求范围')})
    return {'before_state': before.get('state'), 'after_state': after.get('state'), 'items': changes,
            'before_estimate': (before.get('assessment') or {}).get('legal_cap'),
            'after_estimate': (after.get('assessment') or {}).get('legal_cap'),
            'notice': '仅比较本程序本轮与前轮口径，变化不等于材料已核验或实际赔付增加。'}


class WorkStore:
    _lock = threading.Lock()
    def __init__(self, root):
        self.root = root
        self.lock = self._lock

    def path(self, task_id):
        if not re.fullmatch(r'[\w-]{1,120}', task_id):
            raise ValueError('非法任务号')
        return self.root/(task_id+'.json')

    def load(self, task_id, report='', actions=None):
        saved = read_json(self.path(task_id), {'version': 0, 'draft': '', 'actions': {}, 'history': []})
        saved['original_report'] = report
        saved['available_actions'] = [dict(row, id=action_id(row)) for row in actions or []]
        return saved

    def save(self, task_id, payload, report='', actions=None):
        if not isinstance(payload, dict) or type(payload.get('version')) is not int:
            raise ValueError('缺少工作副本版本')
        with self.lock:
            current = self.load(task_id, report, actions)
            if payload['version'] != current['version']:
                raise FileExistsError('工作副本已更新，请刷新后再修改，避免覆盖另一个窗口的内容')
            statuses = payload.get('actions', current['actions'])
            allowed = {row['id'] for row in current['available_actions']} | set(current['actions'])
            if not isinstance(statuses, dict) or len(statuses)>100:
                raise ValueError('行动状态无效')
            for key, row in statuses.items():
                if key not in allowed or not isinstance(row, dict) or row.get('status') not in ('todo', 'doing', 'done') or not isinstance(row.get('note', ''), str) or len(row.get('note', ''))>2000:
                    raise ValueError('行动记录无效')
            draft = payload.get('draft', current['draft'])
            if not isinstance(draft, str) or len(draft)>150000:
                raise ValueError('文稿过长或类型错误')
            at = datetime.now(timezone.utc).isoformat()
            history = current['history'] + [{'version': current['version'], 'draft': current['draft'],
                                             'actions': current['actions'], 'at': at}]
            saved = _redact_deep({'version': current['version']+1, 'draft': draft,
                                 'draft_saved': current.get('draft_saved', bool(current['draft'])) or 'draft' in payload,
                                 'actions': statuses, 'history': history[-10:], 'updated_at': at})
            write_json(self.path(task_id), saved)
            return self.load(task_id, report, actions)
