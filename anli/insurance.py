"""交强险先行、责任后置的可复算情景；不推定保单和法律事实。"""
from __future__ import annotations
from datetime import date
import math
import re

LIMIT_SOURCE = 'https://www.nfra.gov.cn/cn/view/pages/ItemDetail.html?docId=928013&itemId=915'
ORDER_SOURCE = 'https://www.court.gov.cn/zixun/xiangqing/233181.html'
BUCKETS = {'医疗费': 'medical', '营养费': 'medical', '住院伙食补助费': 'medical',
           '误工费': 'injury', '护理费': 'injury', '交通费': 'injury',
           '伤残赔偿金': 'injury', '精神损害抚慰金': 'injury', '财产损失': 'property'}


def parse_context(text):
    """读工作台追加的中文参数块，不从一般叙述猜保险信息。"""
    if '【保险信息】' not in text:
        return {}
    block = text.rsplit('【保险信息】', 1)[1].split('【', 1)[0]
    result = {}
    for line in re.split(r'[\n；;]', block):
        key, sep, value = line.partition('：')
        if sep:
            result[key.strip()] = value.strip()
    return result


def _number(value):
    if isinstance(value, bool):
        return None
    try:
        n = float(str(value).rstrip('%％元'))
        return n if math.isfinite(n) and n >= 0 else None
    except (TypeError, ValueError):
        return None


def calculate(items, context, fault_ratio):
    result = {'status': 'pending', 'questions': [], 'lines': [], 'sources': [LIMIT_SOURCE, ORDER_SOURCE],
              'basis': '交强险分项限额先赔，交强险外另核赔偿责任，商业险依合同；以下为条件情景。'}
    missing = result['questions']
    if not isinstance(items, dict) or not items or any(isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0 for v in items.values()):
        missing.append('请先核对可列入的损失项目及非负有限金额；没有已列入项目不能生成零赔偿情景。')
        return result
    try:
        accident = date.fromisoformat(context.get('事故日期', ''))
        if accident < date(2020, 9, 19):
            missing.append('事故早于2020-09-19，需核对当时限额，暂不套用新限额。')
        if accident > date.today():
            missing.append('事故日期晚于今天，请核对。')
    except (ValueError, TypeError):
        missing.append('请明确事故日期，以确定交强险限额版本。')
    for key, expected, question in [
        ('事故范围', '单车单受害人', '请确认只有一辆承担赔偿义务的机动车及一位受害人；多车或多人需分配限额。'),
        ('受害人身份', '车外第三者', '请核对是否为该保单的车外第三者；本车人员、被保险人不直接套用此计算。'),
        ('交强险', '有效', '请确认该机动车交强险在事故时有效；未投保情况需另核投保义务人责任。'),
        ('特殊争议', '无', '请核对故意碰撞、醉驾、无证驾驶、逃逸等特殊争议，不能自动套公式。'),
    ]:
        if context.get(key) != expected:
            missing.append(question)
    ratio = _number(context.get('交强险外赔偿比例'))
    if ratio is None or ratio > 100:
        missing.append('请填经核对的交强险外赔偿比例0–100%；事故过错比例不一定等于该比例。')
    paid = _number(context.get('同范围已付金额'))
    if paid is None:
        missing.append('请核对本次计算范围内已赔付金额，无则填0，防止重复索赔。')
    fault = context.get('被保险机动车有责')
    if fault not in ('是', '否') or isinstance(fault_ratio, bool) or not isinstance(fault_ratio, (int, float)) or not math.isfinite(fault_ratio) or not 0 <= fault_ratio <= 1:
        missing.append('请确认被保险机动车有无事故责任，并先解决责任争议。')
    elif (fault == '是') != (fault_ratio > 0):
        missing.append('保险参数中的有责/无责与案情责任陈述不一致，请核对。')
    unknown = [k for k in items if k not in BUCKETS]
    if unknown:
        missing.append('尚不能分配交强险类别：' + '、'.join(unknown))
    if missing:
        return result
    limits = {'medical': 18000, 'injury': 180000, 'property': 2000} if fault == '是' else {'medical': 1800, 'injury': 18000, 'property': 100}
    names = {'medical': '医疗费用', 'injury': '死亡伤残', 'property': '财产损失'}
    compulsory = residual = 0.0
    for bucket, ceiling in limits.items():
        loss = sum(v for k, v in items.items() if BUCKETS[k] == bucket)
        cover = min(loss, ceiling)
        compulsory += cover
        residual += loss - cover
        result['lines'].append({'category': names[bucket], 'loss': round(loss, 2), 'limit': ceiling,
                                'compulsory': round(cover, 2), 'remaining_loss': round(loss-cover, 2)})
    liable = residual * ratio / 100
    commercial = None
    if context.get('商业险合同已核对') == '是':
        capacity = _number(context.get('商业险本次可用限额'))
        if capacity is not None:
            commercial = min(liable, capacity)
    total = compulsory + liable
    result.update(status='scenario', compulsory=round(compulsory, 2), residual_liability=round(liable, 2),
                  commercial=commercial, tortfeasor=None if commercial is None else round(liable-commercial, 2),
                  gross=round(total, 2), paid=paid, outstanding=round(max(0, total-paid), 2),
                  excess_paid=round(max(0, paid-total), 2), residual_ratio=ratio/100,
                  notice='按用户确认参数及已列入损失计算，未鉴真原件；未计入项目、多人限额分配及争议应另行审查。')
    return result


def render(result):
    lines = [result['basis']]
    if result['status'] == 'pending':
        return '\n'.join(lines + result['questions'])
    for row in result['lines']:
        lines.append(f"{row['category']}：列入损失 {row['loss']:g} 元，交强险限额 {row['limit']:g} 元，本情景交强险 {row['compulsory']:g} 元。")
    residual_loss = sum(row['remaining_loss'] for row in result['lines'])
    lines += [f"交强险合计 {result['compulsory']:g} 元；限额外损失 {residual_loss:g} 元 × 已确认赔偿比例 {result['residual_ratio']:.0%} = {result['residual_liability']:g} 元。",
              f"同范围已付 {result['paid']:g} 元；剩余情景金额 {result['outstanding']:g} 元。",
              '商业险未核合同，不分配商业险与侵权人金额。' if result['commercial'] is None else f"扣除既付前，商业险情景 {result['commercial']:g} 元；侵权人限额外情景 {result['tortfeasor']:g} 元。已付的付款方与抵扣项目需另核，不能再次请求这些全额。",
              result['notice']]
    lines += ['限额与顺序依据：' + '；'.join(result['sources'])]
    return '\n'.join(lines)
