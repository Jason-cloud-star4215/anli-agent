"""判决人工核对流程；抓取成功不能设置 human_verified。"""
from datetime import datetime, timezone
import math
import re
import threading
import uuid
from urllib.parse import urlparse
from .collection import read_json, write_json
from .real_cases import validate_record
from .state import _redact_deep


class CaseReviewService:
    _lock = threading.Lock()
    def __init__(self, root):
        self.root = root

    def list(self):
        return read_json(self.root/'case_review.json', [])

    def submit(self, payload):
        record = payload.get('record')
        text = payload.get('source_text')
        if not isinstance(record, dict) or not isinstance(text, str) or not 100 <= len(text) <= 180000:
            raise ValueError('请录入结构化判决字段及可核对的判决正文（100字以上）')
        record = dict(record, verification='imported_pending')
        errors = validate_record(record)
        if errors:
            raise ValueError('；'.join(errors))
        url = urlparse(record['source_url'])
        if url.scheme != 'https' or not url.hostname or url.username or url.password:
            raise ValueError('来源须为不含登录凭据的HTTPS链接')
        if not math.isfinite(float(record['total_amount'])) or isinstance(record['total_amount'], bool):
            raise ValueError('金额须为正有限数值')
        draft = _redact_deep({'id': uuid.uuid4().hex[:12], 'record': record, 'source_text': text,
                             'status': 'imported_pending', 'submitted_at': datetime.now(timezone.utc).isoformat()})
        with self._lock:
            write_json(self.root/'case_review.json', self.list()+[draft])
        return draft

    def verify(self, draft_id, payload):
        if payload.get('confirmed_full_judgment') is not True or not isinstance(payload.get('reviewer'), str) or not payload['reviewer'].strip():
            raise ValueError('请由核对人确认已对照完整判决原文，填写核对人；法院发布稿不能通过此确认')
        quotes = payload.get('quotes')
        if not isinstance(quotes, dict):
            raise ValueError('缺少字段对应原文')
        with self._lock:
            drafts = self.list()
            draft = next((d for d in drafts if d['id'] == draft_id), None)
            if not draft or draft['status'] != 'imported_pending':
                raise ValueError('待核记录不存在或已处理')
            record, text = draft['record'], draft['source_text']
            for field in ('case_id', 'court', 'total_amount', 'responsibility_ratio', 'judge_reasoning_summary'):
                quote = quotes.get(field)
                if not isinstance(quote, str) or len(quote.strip()) < 4 or quote not in text:
                    raise ValueError(field+'对应摘录未定位于保存的判决正文')
            if record['case_id'] not in quotes['case_id'] or record['court'] not in quotes['court']:
                raise ValueError('案号或法院与字段原文不一致')
            number = float(record['total_amount'])
            candidates = re.findall(r'(\d[\d,]*(?:\.\d+)?)\s*(万|元)', quotes['total_amount'])
            if not any(abs(float(n.replace(',', ''))*(10000 if unit == '万' else 1)-number) < .01 for n, unit in candidates):
                raise ValueError('判赔总额与原文不一致，不能将请求金额或单项金额冒充判赔总额')
            if not re.search(r'判决|赔偿合计|应赔|共计赔偿', quotes['total_amount']):
                raise ValueError('金额摘录须包含裁判赔偿语境，不能只填金额数字')
            ratio = record['responsibility_ratio']
            ratio_quote = quotes['responsibility_ratio']
            percentages = re.findall(r'(\d+(?:\.\d+)?)\s*[%％]', ratio_quote)
            if not (any(abs(float(n)/100-ratio)<.001 for n in percentages) or ratio == 1 and '全部责任' in ratio_quote):
                raise ValueError('责任比例与原文不一致')
            final = dict(record, verification='human_verified')
            # 以「内置实证库 + 本机核验库」合并为起点：用户核验自己的录入时，
            # 不能把随应用交付的内置实证从库里挤出去（同 case_id 时以核验结果覆盖）
            from .paths import resource_path
            builtin = read_json(resource_path('data') / 'real_cases.json', [])
            local = read_json(self.root / 'real_cases.json', [])
            ids = {r['case_id'] for r in builtin} | {r['case_id'] for r in local} | {final['case_id']}
            merged = {r['case_id']: r for r in builtin + local}
            merged[final['case_id']] = final
            empirical = [merged[cid] for cid in ids if cid in merged]
            draft.update(status='human_verified', reviewer=payload['reviewer'].strip()[:80],
                         quotes=_redact_deep(quotes), verified_at=datetime.now(timezone.utc).isoformat())
            write_json(self.root/'real_cases.json', empirical)
            write_json(self.root/'case_review.json', drafts)
            return draft
