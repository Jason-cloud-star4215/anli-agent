"""逐项适用核对：来源、引文、时点、事实要件分别记录。"""
import re
from datetime import date
from .fact_review import active

INJURY_URL = 'https://www.court.gov.cn/zixun/xiangqing/357071.html'
CONSUMER_URL = 'https://www.samr.gov.cn/zfjcj/tzgg/art/2023/art_615af9ed6bcd4974bf853dd2e02bc663.html'
LABOR_URL = 'https://www.samr.gov.cn/zw/zfxxgk/fdzdgknr/bgt/art/2023/art_0abfdd261c03417b949df19d869add8d.html'
# 名称、相关事实线索、核对事项。关键词只定位候选，不证明要件。
RULES = {
 '医疗费': [('实际治疗与费用', '治疗|医疗费|医药费', '病历与票据对应同一受害人'), ('与本案损害的联系', '事故|受伤|治疗', '本次损害关联、必要性、合理性及反证'), ('费用范围与重复支付', '合计|总计|已付|垫付', '合计范围、既付及后续治疗凭据')],
 '误工费': [('误工时间', '误工|休息|请假', '医疗机构证明与误工期限'), ('实际收入减少', '扣发|收入减少|工资流水|误工证明', '固定收入实际减少；无固定收入另核平均收入及行业标准')],
 '护理费': [('护理必要性', '护理|护工', '医嘱、护理依赖、护理期限和人数'), ('护理费用依据', '护理费|护理发票|护工', '护理人收入或护工同等级报酬标准')],
 '交通费': [('就医关联', '交通费|就医|转院', '票据对应就医时间、地点、人数、次数')],
 '营养费': [('营养必要性', '营养|医嘱', '伤情与医疗机构意见，不能仅凭营养品收据')],
 '伤残赔偿金': [('伤残与劳动能力', '伤残|鉴定|残疾', '鉴定等级、损害关联及劳动能力'), ('地区年度与年限', '年龄|定残|年限', '定残时点、赔偿年限及适用地区年度标准')],
 '商品价款': [('交易与生活消费', '订单|付款|自用', '交易双方、支付及生活消费用途'), ('退款请求依据', '退货|退款|解除|质量', '质量不符、七日退货或解除条件分别核对'), ('返还与既付', '返还|退回|已退款', '商品返还、已退款及净额，不重复索赔')],
 '惩罚性赔偿': [('生活消费关系', '生活消费|自用', '购买目的及交易主体'), ('虚假或隐瞒', '宣传|翻新|虚假|假货', '购买时宣传与真实情况'), ('知情与故意', '明知|故意|承认', '经营者知情线索及其解释'), ('购买因果与反证', '因为|相信|已告知|知道', '宣传时间及对购买决定的影响')],
 '工资及加班费': [('劳动关系', '劳动合同|用人单位|入职', '劳动关系及工作期间'), ('欠付或加班事实', '欠薪|拖欠|加班|未发', '约定应付、实际发放、欠付期间；工资流水不直接证明欠薪'), ('加班类型与基数', '加班|考勤', '工作日、休息日、法定节假日及补休与工资基数')],
 '经济补偿': [('解除或终止依据', '解除|辞退|离职|终止', '先核是否属于劳动合同法第四十六条情形'), ('工资与工龄', '工龄|入职|工资', '前十二个月平均工资、工作年限、三倍封顶条件'), ('请求类型', '赔偿|补偿|违法', '经济补偿与违法解除赔偿金分别审查，不能叠加')],
}


def rule_source(cause):
    if cause == '交通事故人身损害赔偿':
        return {'url': INJURY_URL, 'label': '人身损害赔偿司法解释第六至十二条', 'effective': '2022-05-01'}
    if cause == '消费维权':
        return {'url': CONSUMER_URL, 'label': '消费者权益保护法第二、二十四、二十五、五十五条', 'effective': '2014-03-15'}
    if cause == '劳动争议':
        return {'url': LABOR_URL, 'label': '劳动合同法第三十、四十六、四十七、八十七条', 'effective': '2013-07-01'}
    return {'url': '', 'label': '该项目直接依据待查', 'effective': ''}


def event_review(profile):
    facts = (profile.extra or {}).get('facts')
    rows = facts if facts is not None else [{'quote':profile.description or profile.summary,'id':'description'}]
    pattern = r'(?:事故日期|事故发生于|购买日期|交易日期|解除日期)\s*[：:]?\s*(20\d{2})[-年/](\d{1,2})[-月/](\d{1,2})'
    values, references, invalid, withdrawn = set(), [], False, False
    for fact in rows:
        matches=list(re.finditer(pattern,fact['quote']))
        if matches and not active(fact):
            withdrawn=True
            continue
        for match in matches:
            if re.search(r'暂估|待核|大概|可能',fact['quote']):
                invalid=True
                continue
            try:
                value=date(*(int(x) for x in match.groups()))
                if value>date.today():
                    invalid=True
                else:
                    values.add(value)
                    references.append(fact.get('id',''))
            except ValueError:
                invalid=True
    status='invalid' if invalid else 'conflict' if len(values)>1 else 'stated' if values else 'withdrawn' if withdrawn else 'missing'
    return {'status':status,'date':next(iter(values)) if status=='stated' else None,'fact_ids':list(dict.fromkeys(references)),
            'notice':{'invalid':'事件日期无效、在未来或尚待确认，请先核对','conflict':'多个事件时点未统一，需区分法律行为及原文冲突',
                      'withdrawn':'事件日期被标为争议或撤回，暂不用于版本适用核对','missing':'未说明适用事件时点，待核对',
                      'stated':'陈述的事件时点，仅用于版本条件核对'}[status]}


def event_date(profile):
    return event_review(profile)['date']


def conditions(profile, finding, facts):
    rows = []
    for name, pattern, needed in RULES.get(finding.item, [('请求条件', re.escape(finding.item), '该项目法律条件与计算依据待核对')]):
        matches = [f for f in facts if active(f) and re.search(pattern, f['quote'])]
        disputed = [f for f in facts if f.get('review_state') == 'disputed' and re.search(pattern, f['quote'])]
        status = '存在争议' if disputed else '有材料或陈述线索，尚待核验' if matches else '未定位信息'
        rows.append({'element': name, 'status': status, 'fact_ids': [f['id'] for f in matches+disputed][:8], 'needed': needed})
    return rows


def check_authority(profile, citation, law_store=None):
    law = law_store.get(citation.source_id) if law_store else None
    timing = event_review(profile)
    event = timing['date']
    temporal = timing['notice']
    if law and law.effective and event:
        try:
            effective = date.fromisoformat(law.effective)
            temporal = '事件早于本版本施行，需历史版本及过渡规则' if event < effective else '事件晚于施行日期；仍需过渡规则与适用范围核对'
        except ValueError:
            temporal = '法条施行日期未能规范化，待核对'
    from .stores import _normalize
    source_exists = law is not None
    quote_valid = bool(law and isinstance(citation.quote,str) and citation.quote.strip() and _normalize(citation.quote) in _normalize(law.text))
    source_checked = bool(law and law.verified and law.source_url)
    return {'label': citation.label, 'id': citation.source_id,
            'source_check': '本地来源记录已核对' if source_checked else '来源记录存在但官方出处或核验待补' if source_exists else '未定位实际来源记录，不能沿用已核验标记',
            'quote_check': '引文与本地收录文本核对通过' if quote_valid else '引文为空、未定位或与收录正文不一致，核对未通过',
            'source_verified':source_checked,'quote_verified':quote_valid,'time_status':timing['status'],'time_fact_ids':timing['fact_ids'],
            'time_check': temporal, 'source_url': law.source_url if law else '',
            'scope': '本案事实条件与法律适用尚未获专业人员确认'}
