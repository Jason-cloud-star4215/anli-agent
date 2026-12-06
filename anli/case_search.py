"""争点主题检索和可解释比较；不以相似度换算胜诉率。"""
import re

TOPICS = {
    '保险赔付': ['交强险', '商业险', '保险公司', '保险人'],
    '责任划分': ['责任', '过错', '无责', '全责'],
    '误工损失': ['误工', '收入', '工资'],
    '伤残': ['伤残', '残疾', '鉴定'],
    '宣传欺诈': ['欺诈', '宣传', '翻新', '假货', '虚假'],
    '预付消费': ['预付', '余额', '充值', '退款', '退费'],
    '合同履行': ['合同', '违约', '履行', '解除'],
}


def topics(text):
    return [name for name, terms in TOPICS.items() if name in text or any(t in text for t in terms)]


def normalize_candidate(raw):
    """单案标题优先于汇编标题，防止商标惩罚性赔偿误归消费维权。"""
    row = dict(raw)
    title = str(row.get('case_name', '')) + ' ' + str(row.get('title', ''))
    excluded = [('知识产权纠纷', r'商标权|专利权|著作权|不正当竞争|知识产权'),
                ('人格权纠纷', r'肖像权|名誉权|姓名权|人格权'),
                ('保险合同纠纷', r'财产保险合同|人身保险合同')]
    for cause, pattern in excluded:
        if re.search(pattern, title):
            row['original_cause'] = row.get('cause', '')
            row['cause'] = cause
            row['classification_note'] = '单案争议类型与原汇编标签不同；不能套用原标签法律规则'
            break
    return row


def compare(description, candidate, cause='', region=''):
    body = ' '.join(str(candidate.get(k, '')) for k in ('case_name', 'title', 'facts', 'holding', 'meaning'))
    wanted, present = set(topics(description)), set(topics(body))
    shared, absent = sorted(wanted & present), sorted(wanted-present)
    same, different = [], []
    if cause:
        (same if candidate.get('cause') == cause else different).append('案由相同' if candidate.get('cause') == cause else '案由不同或未明确')
    if shared:
        same.append('共同议题：'+'、'.join(shared))
    if absent:
        different.append('该案例未定位本案议题：'+'、'.join(absent))
    if region and candidate.get('region') != region:
        different.append('地域不同或原稿未明确地域')
    different += ['具体主体、责任、证据与损失须逐项对照；主题相同不表示结果可直接套用',
                  '来源是法院发布稿，非完整判决；金额不进入实证统计']
    return {'shared_topics': shared, 'missing_topics': absent, 'same': same, 'different': different,
            'score': len(shared)*3 + (8 if cause and candidate.get('cause') == cause else 0),
            'basis': '公开文本主题匹配；非语义模型概率，未评估胜诉率'}


def search(records, query='', cause='', region='', court='', year_from=None, year_to=None, stage=''):
    for value in (year_from, year_to):
        if value is not None and (type(value) is not int or not 1900 <= value <= 2100):
            raise ValueError('裁判年份应为1900至2100的整数')
    if year_from is not None and year_to is not None and year_from > year_to:
        raise ValueError('裁判年份范围无效')
    terms = [t for t in re.split(r'\s+|，|,', query.strip().lower()[:500]) if t]
    result = []
    for raw in records:
        raw = normalize_candidate(raw)
        if cause and raw.get('cause') != cause:
            continue
        if region and raw.get('region') != region:
            continue
        if court and court not in str(raw.get('court', '')):
            continue
        if stage and raw.get('stage') != stage:
            continue
        # 发布日期不冒充裁判日期；缺裁判年份的候选不满足年份过滤。
        year = raw.get('judgment_year')
        if year is None and raw.get('judgment_date'):
            try:
                year = int(str(raw['judgment_date'])[:4])
            except ValueError:
                year = None
        if (year_from is not None or year_to is not None) and (type(year) is not int or (year_from is not None and year < year_from) or (year_to is not None and year > year_to)):
            continue
        body = ' '.join(str(raw.get(k, '')) for k in ('case_name', 'title', 'facts', 'holding', 'meaning')).lower()
        comparison = compare(query, raw, cause, region)
        hits = sum(t in body for t in terms)
        if terms and not hits and not comparison['shared_topics']:
            continue
        result.append(dict(raw, comparison=comparison, rank=comparison['score']+hits*2))
    return sorted(result, key=lambda r: (-r['rank'], r.get('case_id', '')))[:100]
