"""事实核对是用户输入，不能升级为司法确认；原文与纠错分别保留。"""
import hashlib
import re
from .redact import redact

STATES = {'unreviewed': '尚未确认', 'confirmed': '用户已确认，未作司法认定',
          'disputed': '存在争议', 'excluded': '用户撤回本段', 'corrected': '用户纠正抽取，待核原件'}


def fact_id(source, locator, quote, identity=''):
    value=source+'\n'+locator+'\n'+quote+('\n'+identity if identity else '')
    return 'fact-' + hashlib.sha256(value.encode('utf-8')).hexdigest()[:20]


def validate_reviews(payload, known):
    if not isinstance(payload, dict) or len(payload) > 160:
        raise ValueError('事实核对记录无效')
    checked = {}
    for key, value in payload.items():
        if key not in known or not isinstance(value, dict) or set(value)-{'state', 'quote', 'note'}:
            raise ValueError('事实已变化或记录字段无效，请刷新后核对')
        state, quote, note = value.get('state'), value.get('quote', ''), value.get('note', '')
        if state not in STATES or not isinstance(quote, str) or not isinstance(note, str) or len(quote)>1500 or len(note)>500:
            raise ValueError('事实状态或说明无效')
        if state == 'corrected' and not quote.strip():
            raise ValueError('纠正抽取时需要填写正确内容')
        checked[key] = {'state': state, 'quote': redact(quote.strip()), 'note': redact(note.strip())}
    return checked


def annotate(facts, reviews):
    result = []
    for fact in facts:
        row = dict(fact)
        row['id'] = fact_id(row['source'], row['locator'], row['quote'], row.get('material_id', ''))
        row['original_quote'] = row['quote']
        choice = reviews.get(row['id'], {})
        row['review_state'] = choice.get('state', 'unreviewed')
        row['review_note'] = choice.get('note', '')
        row['status'] = STATES[row['review_state']] + '；' + row['status']
        if row['review_state'] == 'corrected':
            row['quote'] = choice['quote']
        result.append(row)
    return result


def active(fact):
    return fact.get('review_state') not in ('excluded', 'disputed')


def withdraw(profile, finding, reason, params):
    finding.status, finding.counted, finding.basis = 'standard', 0.0, reason
    finding.missing_params = list(dict.fromkeys([*finding.missing_params, *params]))
    profile.claim_items.pop(finding.item, None)
    profile.blocked_items[finding.item] = {'amount': finding.claimed, 'missing': [], 'required': finding.required,
        'kind': 'standard', 'params': finding.missing_params, 'basis': reason, 'standard': '先核对事实及反证'}


def guard_disputed_items(profile, facts):
    from .intake import ITEM_ALIASES
    guards = []
    for finding in profile.item_findings:
        terms = ITEM_ALIASES.get(profile.cause, {}).get(finding.item, [finding.item])
        disputed = [f for f in facts if f.get('review_state') in ('disputed', 'excluded')
                    and any(t in f['original_quote'] for t in terms)]
        counters = [f for f in facts if active(f) and any(t in f['quote'] for t in terms)
                    and re.search(r'与本案无关|未发生|并未发生|没有发生|没有减少|未减少|工资照发|未扣工资|并非.*治疗|非本次|不需要护理|已经全额退|已全额退', f['quote'])]
        if disputed or counters:
            reason = '该项事实被撤回、存在争议或有相反陈述，暂不计入；需对照原件及对方解释'
            withdraw(profile, finding, reason, ['核对争议事实与相反材料'])
            guards.append({'item': finding.item, 'facts': [f['id'] for f in disputed+counters], 'reason': reason})
    profile.extra['fact_guards'] = guards


def outline(facts):
    """候选主体与时间线带出处，不猜测多个主体的法律身份。"""
    parties, timeline = [], []
    labels = ('原告', '被告', '受害人', '司机', '车主', '保险公司', '商家', '平台', '用人单位', '劳动者')
    for fact in facts:
        if not active(fact):
            continue
        for label in labels:
            if label in fact['quote']:
                parties.append({'label': label, 'fact_id': fact['id'], 'status': '称谓线索，身份及责任待核对'})
        for date in re.findall(r'20\d{2}[-年/]\d{1,2}[-月/]\d{1,2}日?', fact['quote']):
            timeline.append({'date': date, 'quote': fact['quote'], 'fact_id': fact['id'], 'source': fact['source'], 'locator': fact['locator']})
    return {'parties': parties[:50], 'timeline': timeline[:50]}
