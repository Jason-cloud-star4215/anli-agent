"""评测参考答案的人工复核声明与内容版本绑定；不自动确认人工身份。"""
import hashlib
import json
from datetime import datetime
from urllib.parse import urlparse

def task_fingerprint(task):
    content={key:value for key,value in task.items() if key!='reference_review'}
    return hashlib.sha256(json.dumps(content,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()

def review_valid(task):
    review=task.get('reference_review') or {}
    if review.get('status')!='human_verified' or not isinstance(review.get('reviewer'),str) or not review['reviewer'].strip(): return False
    if review.get('reviewed_task_hash')!=task_fingerprint(task) or not str(review.get('notes','')).strip(): return False
    try:
        datetime.fromisoformat(review.get('reviewed_at','').replace('Z','+00:00'))
    except (ValueError,TypeError,AttributeError): return False
    sources=review.get('legal_sources')
    return isinstance(sources,list) and bool(sources) and all(isinstance(s,str) and urlparse(s).scheme=='https' and bool(urlparse(s).hostname) for s in sources)
