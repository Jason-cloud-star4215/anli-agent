"""事实来源、要件和反证审核。两种 intake 最终经过同一契约。"""
from __future__ import annotations
import re
from .redact import redact

FRAUD_SOURCE = 'https://www.samr.gov.cn/zfjcj/tzgg/art/2023/art_615af9ed6bcd4974bf853dd2e02bc663.html'
ELEMENTS = [
    ('生活消费关系', r'生活消费|自用|自己使用', '购买用途、交易主体与订单'),
    ('具体虚假或隐瞒内容', r'虚假|假货|翻新|隐瞒|冒充', '购买时具体宣传和真实情况的对照'),
    ('经营者知情或故意线索', r'明知|故意|承认.*(翻新|假|隐瞒)', '经营者知情记录及其解释、反证'),
    ('购买决定的因果联系', r'因为.*(宣传|承诺)|相信.*(宣传|承诺)|基于.*购买', '宣传发生在购买前且影响购买决定的记录'),
]


def fraud_review(text, price):
    rows = []
    for name, pattern, question in ELEMENTS:
        snippets = [redact(s.strip())[:220] for s in re.split(r'[。；\n]', text) if re.search(pattern, s)][:3]
        rows.append({'element': name, 'status': '用户陈述待核对' if snippets else '未说明',
                     'snippets': snippets, 'needed': question})
    counter = [redact(s.strip())[:220] for s in re.split(r'[。；\n]', text)
               if re.search(r'已告知|事先告知|非欺诈|不知情|误操作|否认|购买前.*知道|标签.*注明', s)][:6]
    return {'elements': rows, 'counter_evidence': counter,
            'refund_conditions': ['明确退货、解除合同或其他退款依据', '核对已退款、商品返还及减损情况'],
            'conditional_refund': price if price > 0 else None,
            'conditional_punitive': round(max(price*3, 500), 2) if price > 0 else None,
            'source_url': FRAUD_SOURCE, 'status': '要件待核验',
            'notice': '退款依据与欺诈加赔分开审查；材料存在不等于欺诈成立，三倍且不足500元按500元的计算仅为成立后情景。'}


def audit_profile(profile):
    """幂等：只保守撤下金额，不增加金额或确认事实。"""
    from .intake import extract_amount_candidates, review_responsibility
    from .insurance import parse_context, calculate
    text = profile.description or profile.summary
    facts = [{'id': 'user-'+str(i), 'source': '案情描述', 'locator': '第'+str(i)+'段',
              'status': '用户陈述，未核验', 'quote': redact(s.strip())[:500]}
             for i, s in enumerate(re.split(r'[\n。；]', text), 1) if s.strip()][:80]
    materials = profile.extra.get('material_facts', [])
    for mi, material in enumerate(materials):
        for si, snippet in enumerate(material.get('snippets') or [{'locator': '开头摘录', 'quote': material.get('excerpt', '')}]):
            if material.get('parsed') and snippet.get('quote'):
                facts.append({'id': f'material-{mi}-{si}', 'source': material['name'],
                              'material_id': material.get('upload_id', ''),
                              'locator': snippet.get('locator', ''), 'quote': snippet['quote'],
                              'status': '材料抽取，真实性及关联性未核验'})
    contradictions = []
    responsibility_conflicts = []
    from .fact_review import annotate, active, fact_id, guard_disputed_items, outline
    facts = annotate(facts, profile.extra.get('fact_reviews', {}))
    indexed_facts = {f['id']: f for f in facts}
    for material in materials:
        # 仅同一项目明确标为“合计/本次主张”的摘录与自述金额核对；单张发票不能当总额。
        for snippet in material.get('snippets', []):
            quote = snippet.get('quote', '')
            fact = indexed_facts.get(fact_id(material['name'], snippet.get('locator', ''), quote, material.get('upload_id', '')))
            if fact and not active(fact):
                continue
            if fact:
                quote = fact['quote']
            if not re.search(r'合计|总计|本次主张|责任认定', quote):
                continue
            if re.search(r'责任认定|认定书|交警认定', quote) and profile.cause == '交通事故人身损害赔偿':
                document_review = review_responsibility(quote, profile.cause, 'judge')
                stated_ratio = profile.extra.get('responsibility_review', {}).get('ratio')
                if document_review['ratio'] is not None and stated_ratio is not None and document_review['ratio'] != stated_ratio:
                    responsibility_conflicts.append({'source': material['name'], 'locator': snippet.get('locator', ''),
                                                     'quote': quote, 'document_ratio': document_review['ratio'],
                                                     'description_ratio': stated_ratio})
            amounts = extract_amount_candidates(quote, profile.cause)
            for finding in profile.item_findings:
                values = amounts.get(finding.item, [])
                if len(values) == 1 and values[0] != finding.claimed:
                    contradictions.append({'item': finding.item, 'description_amount': finding.claimed,
                                           'material_amount': values[0], 'source': material['name'],
                                           'locator': snippet.get('locator', ''), 'quote': quote,
                                           'question': '请核对合计范围、是否含已付或非本案费用；不能仅改自述金额消除原件矛盾。'})
                    finding.status, finding.counted = 'standard', 0.0
                    finding.basis = '自述金额与材料同项目合计不一致，需核对后再计入'
                    finding.missing_params = ['材料与主张金额的差异说明']
                    profile.claim_items.pop(finding.item, None)
                    profile.blocked_items[finding.item] = {'amount': finding.claimed, 'missing': [], 'required': finding.required,
                        'kind': 'standard', 'params': finding.missing_params, 'basis': finding.basis, 'standard': '先核对同项目金额口径'}
    profile.extra.update(facts=facts, contradictions=contradictions, responsibility_conflicts=responsibility_conflicts)
    guard_disputed_items(profile, facts)
    from .item_assessment import sufficiency
    profile.extra['sufficiency'] = sufficiency(profile.item_findings)
    profile.extra['case_outline'] = outline(facts)
    responsibility_disputes = [f for f in facts if not active(f) and re.search(r'责任认定|全责|责任比例|主要责任|无责', f['original_quote'])]
    if responsibility_disputes and profile.cause == '交通事故人身损害赔偿':
        responsibility_conflicts.extend({'source':f['source'], 'locator':f['locator'], 'quote':f['original_quote']} for f in responsibility_disputes)
    if responsibility_conflicts:
        review = profile.extra.get('responsibility_review', {})
        profile.extra['responsibility_review'] = dict(review, status='conflict', ratio=None,
            basis='案情陈述与材料中的责任认定片段不一致，先核对主体与原件。',
            snippets=[f"{r['source']} {r['locator']}：{r['quote']}" for r in responsibility_conflicts],
            questions=['请解释材料原文与陈述的责任差异；补充认定书版本、原告/被告身份及复核情况。'])
    if profile.cause == '消费维权':
        prices = [f.claimed for f in profile.item_findings if f.item == '商品价款']
        profile.extra['fraud_review'] = fraud_review('。'.join(f['quote'] for f in facts if active(f)), prices[0] if prices else 0)
    if profile.cause == '交通事故人身损害赔偿':
        review = profile.extra.get('responsibility_review', {})
        insurance = calculate(profile.claim_items, parse_context(text), review.get('ratio'))
        profile.extra['insurance'] = insurance
    return profile


def build_issues(profile, citations, law_store=None):
    from .applicability import conditions, check_authority, rule_source
    from .fact_review import active
    from .issue_debate import issue_id
    issues = []
    for finding in profile.item_findings:
        terms = [finding.item] + finding.required
        supports = [f for f in profile.extra.get('facts', []) if active(f) and any(term in f['quote'] for term in terms)]
        refs = [c for c in citations if c.verified and c.source_type == 'law' and c.grade != 'synthetic' and any(term in c.quote or term in c.label for term in terms)]
        issues.append({'id': issue_id(profile.cause, finding.item), 'item': finding.item, 'claimed': finding.claimed, 'counted': finding.counted,
                       'status': finding.status, 'reason': finding.basis, 'facts': supports[:8],
                       'conditions': list(finding.missing_params), 'required_evidence': finding.required,
                       'elements': conditions(profile, finding, profile.extra.get('facts', [])),
                       'rule_source': rule_source(profile.cause), 'amount_basis': '逐项材料条件计算基数，非裁判认定金额',
                       'authorities': [check_authority(profile, c, law_store) for c in refs],
                       'counter_evidence': [f for f in supports if re.search(r'否认|未发生|不认可|与本案无关|已支付', f['quote'])]})
    return issues


def render_issues(issues):
    lines = ['事实与材料摘录仅供核对，上传和来源存在均不等于事实成立或法条适用。']
    for row in issues:
        lines += ['', row['item']+'：'+row['reason'], '待核条件：'+'、'.join(row['conditions'] or ['原件真实性、关联性及对方反证'])]
        lines += [f"· {f['source']} {f['locator']} [{f['status']}]：{f['quote']}" for f in row['facts']]
        lines += [f"成立条件：{e['element']} [{e['status']}]；核对：{e['needed']}；事实编号：{'、'.join(e['fact_ids']) or '未定位'}" for e in row.get('elements', [])]
        lines += [f"规则核对入口：{row['rule_source']['label']} {row['rule_source']['url']}"]
        lines += [f"引用核对：{r['label']}｜{r['source_check']}｜{r['quote_check']}｜{r['time_check']}｜{r['scope']}" for r in row['authorities']]
        lines += ['依据：'+'、'.join(r['label'] for r in row['authorities']) if row['authorities'] else '未定位该项目直接适用依据，需核对。']
    return '\n'.join(lines)
