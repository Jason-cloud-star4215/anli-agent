"""Stable fields for result cards; display wording is never a parsing protocol."""
from dataclasses import asdict

def decision_fields(record):
    extra = record.profile.extra or {}
    summary = extra.get('summary_fields') or {}
    state = record.state.value
    review = extra.get('cause_review') or {}
    strategies = record.extra.get('strategies') or []
    fields = {'headline':summary.get('headline') or '请先核对事实与材料',
              'risk':summary.get('risk') or '仍需核对事实、材料与依据。',
              'action':summary.get('action') or '补充处理说明中列出的事实。',
              'target':'actions', 'action_label':'查看行动方案', 'show_action':bool(strategies)}
    findings = [asdict(f) for f in record.findings]
    urgent = next((f for f in findings if f['severity'] == 'high' and not f.get('resolved')), None)
    finding = urgent or next((f for f in findings if f['severity'] in ('high','medium')), None)
    if finding:
        fields['risk'] = finding['detail']
    assessment = record.assessment
    if not urgent and extra.get('unrecognized_claims'):
        fields['risk'] = '、'.join(extra['unrecognized_claims']) + '没有计入本次金额，整体诉求尚未完整评估。'
    elif not urgent and assessment and assessment.provisional:
        fields['risk'] = f'材料齐备度 {assessment.sufficiency:.0%}；约 {assessment.blocked_amount:.0f} 元因材料缺口、争议或参数待核未计入。补齐前暂不提供结论性的赔付数字。'
    if state == 'NEEDS_EVIDENCE':
        items = list(dict.fromkeys(r['item'] for r in record.extra.get('evidence_request', []) if r.get('item')))
        fields.update(action='先核对'+'、'.join(items[:3])+'的支撑材料；按清单确认已有证据或补交文件。' if items else '补充清单中的关键证据，再继续分析。',
                      target='evidence', action_label='去核对与补交', show_action=True)
    if state == 'NEEDS_INFO':
        responsibility = extra.get('responsibility_review') or {}
        fields.update(headline=record.artifacts[0].title if record.artifacts else '需要补充信息',
                      risk=responsibility.get('basis') if responsibility.get('questions') else '关键事实尚未齐全，暂不生成赔付结论。',
                      action=(responsibility.get('questions') or ['补充处理说明中列出的关键事实，再开始分析。'])[0],
                      target='input', action_label='去补充案情', show_action=True)
        if review.get('status') == 'needs_confirmation':
            fields.update(headline='先确认这次要处理的纠纷类型', risk=review['basis'], action=review['question'],
                          target='overview', action_label='查看并确认纠纷类型')
    if state == 'NEEDS_HUMAN' or record.extra.get('out_of_scope'):
        fields.update(headline='这起案件需要人工判断' if record.extra.get('out_of_scope') else '先处理风险，再继续分析',
                      action='根据处理说明联系相应人工渠道。', show_action=False)
    return fields
