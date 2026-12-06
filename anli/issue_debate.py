"""同一争点的交叉论证，所有引用只能指向本任务的事实与已核对引文。"""
import hashlib
import json
from .redact import redact


def issue_id(cause, item):
    return 'issue-' + hashlib.sha256((cause+'\n'+item).encode('utf-8')).hexdigest()[:16]


def brief(context):
    return json.dumps({'issues': context.extra.get('issues', []),
                       'opponent': context.extra.get('opponent_arguments', {}),
                       'applied_revisions': context.extra.get('applied_revisions', [])}, ensure_ascii=False)[:16000]


def ground_positions(issues, raw, agent):
    indexed = {r['id']: r for r in issues}
    accepted, rejected = [], []
    for row in (raw if isinstance(raw, list) else [])[:12]:
        if not isinstance(row, dict) or row.get('issue_id') not in indexed:
            rejected.append('不存在的争点编号')
            continue
        issue = indexed[row['issue_id']]
        facts = row.get('fact_ids', [])
        authorities = row.get('authority_ids', [])
        allowed_facts = {f['id'] for f in issue['facts']}
        allowed_refs = {a['id'] for a in issue['authorities']}
        if not isinstance(facts, list) or not isinstance(authorities, list) or any(type(x) is not str or x not in allowed_facts for x in facts) or any(type(x) is not str or x not in allowed_refs for x in authorities):
            rejected.append('争点引用越界：'+issue['item'])
            continue
        state = row.get('position', 'unknown')
        if state not in ('supported', 'conditional', 'disputed', 'unknown'):
            state = 'unknown'
        before = state
        # 即使所有勾选齐全也不能让模型自行确认事实或司法适用。
        if state == 'supported':
            state = 'conditional'
        accepted.append({'issue_id': issue['id'], 'item': issue['item'], 'agent': agent,
            'position': state, 'original_position': before, 'fact_ids': facts,
            'authority_ids': authorities, 'reason': redact(str(row.get('reason', '')))[:1200],
            'adjustment': '确定性主张改为条件判断；事实与适用尚未核验' if before != state else ''})
    return accepted, rejected


def defaults(issues, agent):
    return [{'issue_id':r['id'], 'item':r['item'], 'agent':agent,
             'position':'disputed' if agent == 'defendant' else 'conditional',
             'original_position':'disputed' if agent == 'defendant' else 'conditional',
             'fact_ids':[f['id'] for f in r['facts']], 'authority_ids':[a['id'] for a in r['authorities']],
             'reason':r['reason']+'；'+('需核对真实性、关联性与反证' if agent == 'defendant' else '缺失条件保留，不主张模型已认定'), 'adjustment':''} for r in issues]


def reconcile(issues, results):
    rows = []
    for issue in issues:
        positions = [p for result in results for p in result.payload.get('issue_positions', []) if p['issue_id'] == issue['id']]
        rows.append({'issue_id':issue['id'], 'item':issue['item'], 'positions':positions,
            'status':'争议或条件未解决', 'adopted':[p['adjustment'] for p in positions if p.get('adjustment')],
            'unresolved':[e['needed'] for e in issue.get('elements', [])],
            'notice':'意见一致也不代替事实核验；本轮未由模型增减赔偿金额。'})
    return rows
