"""案情理解：把用户的原话和证据材料，转成结构化案情。

当前是规则版实现：靠关键词、金额与证据词表抽取。
接入大模型后，本模块的职责不变，只是把规则替换成模型抽取 + 规则校验。
"""

from __future__ import annotations

import re
import math

from .materials import cross_check_amounts, evidence_from_materials, summarize
from .models import CaseProfile
from .item_assessment import assess_items, sufficiency
from .unrecognized import find_unrecognized_claims

# --------------------------------------------------------------------- 案由识别
CAUSE_KEYWORDS: dict[str, list[str]] = {
    "交通事故人身损害赔偿": [
        "车祸", "交通事故", "被撞", "撞伤", "机动车", "电动车", "小车", "司机",
        "认定书", "交强险", "责任认定",
    ],
    "消费维权": [
        "网购", "商家", "退款", "退货", "假货", "翻新", "虚假宣传", "三倍",
        "12315", "商品", "客服", "拍下", "订单",
    ],
    "劳动争议": [
        "公司", "工资", "辞退", "开除", "加班", "劳动仲裁", "离职", "社保", "劳动合同",
    ],
    "租赁纠纷": ["租房", "房东", "押金", "房租", "中介", "退租"],
    "民间借贷": ["借钱", "借款", "欠款", "借条", "利息", "还钱"],
}

# --------------------------------------------------------------------- 证据词表
EVIDENCE_VOCAB: dict[str, list[str]] = {
    "事故认定书": ["事故认定书", "责任认定书", "认定书"],
    "医疗费票据": ["医疗费", "医药费", "发票", "票据", "收费单", "住院费"],
    "病历": ["病历", "诊断", "出院小结", "门诊记录", "医嘱"],
    "误工证明": ["误工证明", "误工费", "单位证明", "请假证明"],
    "工资流水": ["工资流水", "银行流水", "工资条", "收入证明", "纳税记录"],
    "护理费票据": ["护理费", "护工", "护理发票", "护理证明"],
    "交通费票据": ["交通费", "打车", "车票", "打车票"],
    "医嘱营养证明": ["营养费", "加强营养", "医嘱营养"],
    "伤残鉴定": ["伤残鉴定", "伤残等级", "鉴定意见"],
    "订单截图": ["订单", "下单", "购买记录", "支付记录"],
    "商品宣传页面": ["宣传", "详情页", "页面截图", "广告", "直播回放"],
    "聊天记录": ["聊天记录", "微信", "客服聊天", "对话记录"],
    "官方检测报告": ["检测报告", "鉴定报告", "官方检测"],
    "劳动合同": ["劳动合同", "用工合同"],
    "考勤记录": ["考勤", "打卡记录"],
    "解除通知": ["解除通知", "辞退通知", "离职证明"],
    "书面合同": ["合同", "协议", "借条"],
}

# --------------------------------------------------------------------- 赔偿项目
# required：缺了就不计入可支持金额；strengthen：有则能提高金额
CLAIM_RULES: dict[str, dict[str, dict[str, list[str]]]] = {
    "交通事故人身损害赔偿": {
        "医疗费": {"required": ["医疗费票据"], "strengthen": ["病历"]},
        "误工费": {"required": ["误工证明"], "strengthen": ["工资流水"]},
        "护理费": {"required": ["护理费票据"], "strengthen": ["病历"]},
        "交通费": {"required": ["交通费票据"], "strengthen": []},
        "营养费": {"required": ["医嘱营养证明"], "strengthen": ["病历"]},
        "伤残赔偿金": {"required": ["伤残鉴定"], "strengthen": []},
    },
    "消费维权": {
        "商品价款": {"required": ["订单截图"], "strengthen": []},
        "惩罚性赔偿": {
            "required": ["聊天记录"],
            "strengthen": ["商品宣传页面", "官方检测报告"],
        },
    },
    "劳动争议": {
        "工资及加班费": {"required": ["工资流水"], "strengthen": ["考勤记录"]},
        "经济补偿": {"required": ["劳动合同", "解除通知"], "strengthen": ["工资流水"]},
    },
}

RESPONSIBILITY_LEVELS: list[tuple[tuple[str, ...], float]] = [
    (("全部责任", "全责"), 1.0),
    (("主要责任", "主责"), 0.7),
    (("同等责任",), 0.5),
    (("次要责任", "次责"), 0.3),
    # 否定说法要列全：只写「不承担责任」会漏掉「不承担任何责任」「无任何责任」这类
    # 常见写法——漏掉的后果不是「没识别」，而是掉进默认值 1.0（对方全责），
    # 被告方向下就是方向判反。
    (
        (
            "不承担责任", "不承担任何责任", "不承担赔偿责任", "不应承担责任", "不应当承担责任",
            "不负责任", "不负任何责任", "没有责任", "没有任何责任", "无责任", "无任何责任",
            "无责", "不担责",
        ),
        0.0,
    ),
]

# 说「我负全责」和「对方负全责」是相反的结论，必须看主体。
# 这里取关键词**前面最近**的称呼：越近越可能是这句话的主语。
#
# 但「我」是谁取决于用户选的身份：主张方（原告）说「我」指受害方，
# 抗辩方（被告）说「我」指被索赔方。所以称谓表按身份分两套。
CLAIMANT_SELF = ("我方", "我", "本人", "自己", "原告", "受害人", "伤者", "申请人", "买家")
CLAIMANT_OTHER = ("对方", "被告", "肇事", "侵权人", "车主", "司机", "被申请人", "商家", "平台")
DEFENDANT_SELF = ("我方", "我", "本人", "自己", "被告", "答辩人", "本公司", "本店")
DEFENDANT_OTHER = ("对方", "原告", "受害人", "伤者", "申请人", "买家")

# 只有按过错分担责任的案由才谈「责任比例」。
# 消费维权按退一赔三处理、劳动争议按工资标准处理，都不存在责任比例分摊，
# 硬套一个百分比会把结论算错（例如把消费案的可支持金额打五折）。
RESPONSIBILITY_APPLIES: dict[str, bool] = {
    "交通事故人身损害赔偿": True,
    "消费维权": False,
    "劳动争议": False,
    "租赁纠纷": True,
    "民间借贷": False,
}


def responsibility_applies(cause: str) -> bool:
    return RESPONSIBILITY_APPLIES.get(cause, True)

AMOUNT_UNITS = {"万": 10000.0, "千": 1000.0, "元": 1.0, "块": 1.0}

# 出现这些字样，才算「有书面材料」，而不只是嘴上提到
DOC_MORPHEMES = ("书", "票", "据", "证", "明", "水", "图", "告", "定", "同", "录", "单")


def classify_cause(text: str) -> str:
    return review_cause(text)['selected'] or '一般民事纠纷'


def review_cause(text: str) -> dict:
    """并列时请求确认，用户确认只代表本轮处理方向。"""
    confirmations = re.findall(r'(?:^|\n)【案由确认】([^\n]*)', text or '')
    raw = re.sub(r'(?:^|\n)【案由确认】[^\n]*', '', text or '')
    hits = {cause: [word for word in words if word in raw] for cause, words in CAUSE_KEYWORDS.items()}
    # 事故材料中的工资流水、工资照发和单位名称是损失核对线索，
    # 没有独立劳动争议表达时，不让这些背景词制造并列案由。
    labor = hits['劳动争议']
    if labor and set(labor) <= {'公司','工资','社保'} and any(words for cause, words in hits.items() if cause != '劳动争议'):
        if not re.search(r'欠薪|(?:拖欠|克扣|扣发|未发|不发).{0,8}工资|工资.{0,8}(?:争议|拖欠|不发)|社保.{0,8}(?:未缴|漏缴|断缴)', raw):
            hits['劳动争议'] = []
    best = max((len(words) for words in hits.values()), default=0)
    candidates = [{'cause':cause, 'score':len(words), 'keywords':words}
                  for cause, words in hits.items() if best and len(words) == best]
    selected = candidates[0]['cause'] if len(candidates) == 1 else None
    status = 'clear' if selected else ('needs_confirmation' if candidates else 'unknown')
    if confirmations:
        answer = confirmations[-1].strip()
        if answer in {c['cause'] for c in candidates}:
            selected, status = answer, 'confirmed'
        else:
            selected, status = None, 'needs_confirmation' if candidates else 'unknown'
    return {'status':status, 'selected':selected, 'candidates':candidates,
            'basis':'案情存在多个同等匹配的纠纷类型，请确认本轮要处理哪一类；有多个独立纠纷时分别咨询。' if status == 'needs_confirmation' else '关键词仅用于分流，案由及法律关系仍需核对。',
            'question':'这次要处理哪一类纠纷？' if status == 'needs_confirmation' else ''}


def parse_responsibility(text: str, cause: str = "", role: str | None = None) -> float:
    """被告（对方）应承担的责任比例。保留旧签名，内部走方向识别版。"""

    return parse_responsibility_detail(text, cause, role)[0]


def _subject_before(text: str, position: int, role: str | None = None, window: int = 10) -> str:
    """看关键词前面最近的称呼是谁：`self`（我方）/ `other`（对方）/ `""`（没说）。"""

    is_defendant = str(role) in ("defendant", "Role.DEFENDANT")
    self_hints = DEFENDANT_SELF if is_defendant else CLAIMANT_SELF
    other_hints = DEFENDANT_OTHER if is_defendant else CLAIMANT_OTHER
    segment = text[max(0, position - window) : position]
    subject = ""
    best_index = -1
    for hint in self_hints:
        index = segment.rfind(hint)
        if index > best_index:
            best_index, subject = index, "self"
    for hint in other_hints:
        index = segment.rfind(hint)
        if index > best_index:
            best_index, subject = index, "other"
    return subject


def parse_responsibility_detail(
    text: str, cause: str = "", role: str | None = None
) -> tuple[float, str]:
    """兼容数值接口；未知时的 1.0 仅为占位，编排与视图必须检查审核状态。"""
    review = review_responsibility(text, cause, role)
    value = review["ratio"]
    return (1.0 if value is None else value), review["basis"]


def review_responsibility(text: str, cause: str = "", role: str | None = None) -> dict:
    """审核用户描述的责任口径，不把口头描述当成原件核验。"""
    if cause and not responsibility_applies(cause):
        return dict(status="not_applicable", ratio=1.0, basis="该案由不按责任比例分摊，按全额计算", snippets=[], questions=[])
    raw = (text or "").rsplit("【责任澄清】", 1)[-1]
    is_defendant = str(role) in ("defendant", "Role.DEFENDANT")
    findings = []
    ambiguous = []
    def share(subject, value):
        if subject == "self":
            return value if is_defendant else round(1 - value, 4)
        return round(1 - value, 4) if is_defendant else value
    for clause in re.split(r"[。；;\n]", raw):
        # 负面、假设和双方争议不可按一个明确比例处理。
        uncertain = bool(re.search(r"(?:尚未|未|没有|没).{0,8}(?:认定(?!书)|确认|确定)|责任(?:不明|未定)|(?:不认可|不认同|存在争议|尚有争议)|(?:认为|声称|坚持|猜测|假如|假设|如果|可能|是否).{0,20}(?:全责|责任|承担|[%％])|(?:只是.{0,5}猜测|仅为假设|仍待确认)", clause))
        hits = []
        for keywords, value in RESPONSIBILITY_LEVELS:
            for keyword in keywords:
                for match in re.finditer(re.escape(keyword), clause):
                    prefix = clause[max(0, match.start() - 5):match.start()]
                    negated = bool(re.search(r"(?:不是|并非|没有|不负|不承担|未认定|否认).{0,3}$", prefix))
                    hits.append((match.start(), match.end(), keyword, value, False, negated))
        for match in re.finditer(r"(?:承担|负|责任比例(?:为|是)?|赔偿比例(?:为|是)?)\s*(\d+(?:\.\d+)?)\s*[%％]", clause):
            value = float(match.group(1)) / 100
            prefix = clause[max(0, match.start()-8):match.start()]
            negated = bool(re.search(r'(?:不|未|没有|没|否认|至多|最多|至少).{0,2}$', prefix))
            hits.append((match.start(), match.end(), match.group(0), value, True, not 0 <= value <= 1 or negated))
        # 较长词优先，避免“不承担任何责任/无任何责任”等别名重复匹配。
        occupied = []
        for start, end, keyword, value, numeric, negated in sorted(hits, key=lambda x: (x[0], -(x[1] - x[0]))):
            if any(start >= a and end <= b for a, b in occupied):
                continue
            occupied.append((start, end))
            subject = _subject_before(clause, start, role, window=32)
            if keyword == "同等责任" and "双方" in clause[:start]:
                subject = "other"
            if not subject or negated or uncertain:
                ambiguous.append(clause.strip())
                continue
            findings.append(dict(ratio=share(subject, value), snippet=clause.strip(), numeric=numeric, estimated=value in (0.3, 0.7) and not numeric))
        if uncertain and clause.strip() not in ambiguous:
            ambiguous.append(clause.strip())
    snippets = list(dict.fromkeys([f["snippet"] for f in findings] + ambiguous))[:8]
    question = "请说明当前责任由谁承担、是否有明确比例，并区分正式认定与双方各自说法。可修改案情，或以【责任澄清】补充当前口径。"
    if re.search(r"三车|多车|多个责任主体|第三辆|第三方.{0,8}(?:责任|过错)", raw):
        status, basis = "complex", "涉及多个责任主体，不能按双方比例直接换算"
    elif ambiguous:
        status, basis = "unclear", "责任主体、否定或争议表述需要确认"
    elif not findings:
        status, basis = "unknown", "尚未说明责任，不能默认被告承担全部责任"
    else:
        # 同一说法的明确比例优先于主次责任的情景参数；其他冲突不能静默覆盖。
        numeric = [f for f in findings if f["numeric"]]
        selected = numeric or findings
        shares = {f["ratio"] for f in selected}
        incompatible = numeric and any(not f["estimated"] and not f["numeric"] and all(abs(f["ratio"] - n["ratio"]) > .001 for n in numeric) for f in findings)
        if numeric and any(f["estimated"] and any((f["ratio"] > .5) != (n["ratio"] > .5) for n in numeric) for f in findings):
            incompatible = True
        if len(shares) != 1 or incompatible:
            status, basis = "conflict", "责任描述相互矛盾，需要先确认当前有效口径"
        else:
            ratio = selected[0]["ratio"]
            estimated = not numeric and any(f["estimated"] for f in findings)
            status = "estimated" if estimated else "stated"
            basis = f"按用户描述，被告承担 {ratio:.0%}；尚未核对责任原件与适用条件"
            if estimated:
                basis += "。主次责任比例为软件情景参数，不代表固定裁判比例"
            return dict(status=status, ratio=ratio, basis=basis, snippets=snippets, questions=[])
    return dict(status=status, ratio=None, basis=basis, snippets=snippets, questions=[question])


def client_share_of(
    responsibility_ratio: float, cause: str, role: str | None
) -> tuple[float | None, bool]:
    """算出「我方承担多少」以及「我方是不是主要责任方」。

    结论摘要要先说哪一头，取决于谁承担主要责任：
    我方只担次要责任时，重点是「能拿多少」；我方担主要责任时，
    重点是「对方只赔多少、其余要自己扛」——这两句是完全不同的引导。
    法官视角没有「我方」，返回 (None, False)。
    """

    text_role = str(role)
    if text_role in ("defendant", "Role.DEFENDANT"):
        share: float | None = responsibility_ratio
    elif text_role in ("claimant", "Role.CLAIMANT"):
        share = round(1.0 - responsibility_ratio, 2)
    else:
        return None, False
    majority = responsibility_applies(cause) and share is not None and share > 0.5
    return share, majority


NEGATIONS = ("没有", "没", "无", "未", "缺", "尚未", "还没")
# 后置否定：否定词出现在关键词之后（「交通费的票据都还没找到」）。
# 只认具体短语、不收「没有/没」这类裸否定，避免「票据没有问题」被误伤。
POST_NEGATIONS = (
    "还没找到", "没有找到", "未找到", "没找到", "找不到", "找不着",
    "还没打", "没有打", "未打印",
    "还没开", "没有开", "未开出",
    "不在手上", "没在手上", "不在身边", "没在身边",
    "还没拿到", "没有拿到", "没拿到",
    "弄丢了", "遗失",
)


def _occurrence_negated(text: str, start: int, end: int) -> bool:
    """单次关键词命中的否定判定。

    前置：关键词前 8 字内的通用否定词；后置：同一个小句里（跨过句号/分号即截断，
    否则「医疗费发票；护理费票据还没找到」会把分号前的医疗费也拖下水）出现的
    后置否定短语。
    """
    prefix = re.split(r"[。；;，,！!？?\n\r]|但是|不过|但", text[:start])[-1]
    before = prefix[-8:]
    if any(word in before for word in NEGATIONS):
        return True
    # “没有A、B、C或D”：否定管辖整个连续列举，不能只看最近8字。
    listed = re.search(r"(?:没有|缺少|未提供|找不到)([^。；;，,]{0,100})$", prefix)
    if listed and re.search(r"[、或及和]", listed.group(1)):
        if not re.search(r"但是|但|不过|已有|持有|提供了|有了|已经|齐全", listed.group(1)):
            return True
    after = text[end : end + 20]
    cut = len(after)
    for i, ch in enumerate(after):
        if ch in "。；;！!？?\n\r":
            cut = i
            break
    clause = after[:cut]
    return any(word in clause for word in POST_NEGATIONS) or bool(
        re.search(r"(?:也|都|均)?(?:没有|没了|未提供)(?=$|[，,])", clause)
    )


# 泛词：单独出现时指向不明，不能作为否决依据。
# 「护理费、交通费的票据还没找到」是省略式列举，其中的「票据」指的是前项
# 护理费/交通费，不该把词表里同样含「票据」泛词的医疗费票据拖下水。
GENERIC_EVIDENCE_WORDS = frozenset(
    {"票据", "发票", "证明", "记录", "流水", "截图", "报告", "凭证", "单据", "材料"}
)


def extract_evidence(text: str) -> tuple[set[str], set[str]]:
    # 工作台保险参数是计算输入；“商业险合同已核对：否”不能当作持有书面合同。
    text = re.sub(r'【保险信息】[\s\S]*?(?=【|$)', '', text)
    """返回 (有材料迹象的证据, 仅口头提及的证据)。

    判定规则：
    - 关键词前后出现「票、证、明、书、图、录」等字样 → 视为有材料；
    - 关键词前出现「没有、无、缺」等否定词、或关键词后出现「还没找到、
      还没打」等后置否定短语 → 只算口头提及，不算有材料。
    """

    strong: set[str] = set()
    weak: set[str] = set()
    for evidence, keywords in EVIDENCE_VOCAB.items():
        for keyword in keywords:
            start = text.find(keyword)
            while start >= 0:
                end = start + len(keyword)
                before = text[max(0, start - 8) : start]
                after = text[end : end + 8]
                negated = _occurrence_negated(text, start, end)
                documentary = any(mark in keyword for mark in DOC_MORPHEMES) or any(
                    mark in after for mark in DOC_MORPHEMES
                )
                if documentary and not negated:
                    strong.add(evidence)
                else:
                    weak.add(evidence)
                start = text.find(keyword, end)
    weak -= strong
    return strong, weak


def explicitly_missing_evidence(text: str) -> set[str]:
    """原话里明确说「还没找到 / 还没打」等的证据名，用于否决「有材料」判定。

    泛词（票据/发票/…）单独命中不算：省略式列举「护理费、交通费的票据还没
    找到」里的「票据」指向前面列举的项目，指向不明的泛词不作为否决依据。
    """

    missing: set[str] = set()
    for evidence, keywords in EVIDENCE_VOCAB.items():
        for keyword in keywords:
            if keyword in GENERIC_EVIDENCE_WORDS:
                continue
            start = text.find(keyword)
            while start >= 0:
                end = start + len(keyword)
                if _occurrence_negated(text, start, end):
                    missing.add(evidence)
                    break
                start = text.find(keyword, end)
    return missing


def infer_evidence_from_filenames(names: list[str]) -> set[str]:
    joined = " ".join(names)
    strong, weak = extract_evidence(joined)
    # 用户主动上传的，一律视为强证据
    return strong | weak


# 金额抽取按案由隔离，避免把消费维权的项目算进交通事故案
ITEM_ALIASES: dict[str, dict[str, list[str]]] = {
    "交通事故人身损害赔偿": {
        "医疗费": ["医疗费", "医药费", "看病花", "住院花"],
        "误工费": ["误工费", "误工"],
        "护理费": ["护理费", "护工费"],
        "交通费": ["交通费", "打车费"],
        "营养费": ["营养费"],
        "伤残赔偿金": ["伤残赔偿金", "残疾赔偿金"],
    },
    "消费维权": {
        # 被告视角常说「订单金额 / 商品金额 / 货款」，这些同样指商品价款
        "商品价款": [
            "商品价款", "手机价款", "订单金额", "商品金额", "货款", "手机花了",
            "买的时候花了", "一共花了", "花了",
        ],
        # 只认明确写出金额的说法；「退一赔三」按商品价款三倍推算，避免把总诉求重复计一遍
        "惩罚性赔偿": ["三倍赔偿", "惩罚性赔偿", "三倍价款"],
    },
    "劳动争议": {
        "工资及加班费": ["工资", "加班费"],
        "经济补偿": ["经济补偿", "赔偿金"],
    },
}

NUMBER = r"(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*(万|千|元|块)?"
CHINESE_DIGITS = "零〇一二两三四五六七八九壹贰叁肆伍陆柒捌玖"
CHINESE_NUMBER_CHARS = CHINESE_DIGITS + "十百千万拾佰仟点"


def _chinese_amount(raw: str) -> float | None:
    """常见完整中文金额；三千二等省略位数的写法留待确认。"""
    digits = dict(zip("零〇一二两三四五六七八九壹贰叁肆伍陆柒捌玖", [0,0,1,2,2,3,4,5,6,7,8,9,1,2,3,4,5,6,7,8,9]))
    units = {'十':10,'拾':10,'百':100,'佰':100,'千':1000,'仟':1000}
    if len(raw) > 32:
        return None
    if '点' in raw:
        whole, fraction = raw.split('点', 1)
        value = _chinese_amount(whole)
        if value is None or not fraction or any(c not in digits for c in fraction):
            return None
        return value + float('0.' + ''.join(str(digits[c]) for c in fraction))
    if all(c in digits for c in raw):
        return float(''.join(str(digits[c]) for c in raw))
    total = section = number = 0
    pending = False
    last_unit = 10000
    zero_after_unit = False
    for char in raw:
        if char in digits:
            digit = digits[char]
            if pending and digit:
                return None
            if digit == 0:
                zero_after_unit = True
            number, pending = digit, bool(digit)
        elif char in units:
            unit = units[char]
            if unit >= last_unit or (not pending and unit != 10):
                return None
            section += (number if pending else 1) * unit
            number, pending, last_unit, zero_after_unit = 0, False, unit, False
        elif char == '万':
            if total or not (section or pending):
                return None
            total = (section + number) * 10000
            section, number, pending, last_unit, zero_after_unit = 0, 0, False, 10000, False
        else:
            return None
    if pending and (last_unit > 10 and (section or total)) and not zero_after_unit:
        return None
    return float(total + section + number)


def extract_amount_candidates(text: str, cause: str) -> dict[str, list[float]]:
    """金额与项目在同一局部语句内；日期、比例、其他项目的金额不能借用。"""
    candidates: dict[str, list[float]] = {}
    aliases_by_item = ITEM_ALIASES.get(cause, {})
    original, marker, correction = text.rpartition("【金额澄清】")
    segments = (original, correction) if marker else (text,)
    for segment in segments:
        found: dict[str, list[float]] = {}
        for item, aliases in aliases_by_item.items():
            for alias in aliases:
                for match in re.finditer(re.escape(alias) + r"([^\d。；;\n]{0,8})" + NUMBER, segment):
                    between = match.group(1)
                    if any(other in between for name, others in aliases_by_item.items() if name != item for other in others):
                        continue
                    tail2 = segment[match.end():match.end()+2]
                    if tail2 == "个月":
                        continue
                    if segment[match.end():match.end()+1] in ("年", "月", "日", "天", "岁", "%", "％", "个", "次", "人", "张", "份", "条", "轮", "页"):
                        continue
                    value = float(match.group(2).replace(",", "")) * AMOUNT_UNITS.get(match.group(3) or "元", 1.0)
                    if not math.isfinite(value) or value < 0:
                        continue
                    if value not in found.setdefault(item, []):
                        found[item].append(value)
                # 中文金额须显式写元/块；排除日期、比例和跨项目借用。
                pattern = re.escape(alias) + r"([^\d" + CHINESE_NUMBER_CHARS + r"。；;\n]{0,8})([" + CHINESE_NUMBER_CHARS + r"]+)\s*(元|块)"
                for match in re.finditer(pattern, segment):
                    between = match.group(1)
                    if any(other in between for name, others in aliases_by_item.items() if name != item for other in others):
                        continue
                    prefix = segment[max(0, match.start()-6):match.start()] + between
                    if re.search(r"不是|并非|没有|未发生|假设|如果|负|[-−]", prefix):
                        continue
                    value = _chinese_amount(match.group(2))
                    if value is not None and math.isfinite(value) and value >= 0 and value not in found.setdefault(item, []):
                        found[item].append(value)
        # 带明确标记的澄清只覆盖本轮提到的项目，其他项目仍保留。
        candidates.update(found)
    return candidates


def extract_amounts(text: str, cause: str) -> dict[str, float]:
    """按案由抽取各项金额，例如「医疗费 3200 元」。

    只认本案件类型下定义过的项目；认不出的金额一律忽略，宁可少算也不乱算。
    """

    return {item: values[0] for item, values in extract_amount_candidates(text, cause).items() if len(values) == 1}


def extract_expectation(text: str) -> float:
    """从原话里识别用户的心理预期金额，例如「我想要他赔我 12000 元」。"""

    text = re.sub(r'【保险信息】[\s\S]*?(?=【|$)', '', text)
    values: list[float] = []
    pattern = r"(?:想要|要求|索赔|赔我|一共|总共|希望|应该赔|赔偿)[^\d]{0,8}" + NUMBER
    for match in re.finditer(pattern, text):
        if re.search(r'比例|责任|期限|天数|年限', match.group(0)) or text[match.end():match.end()+1] in ('%', '％', '年', '月', '日', '天'):
            continue
        values.append(
            float(match.group(1)) * AMOUNT_UNITS.get(match.group(2) or "元", 1.0)
        )
    return max(values) if values else 0.0


def infer_implied_items(cause: str, amounts: dict[str, float], text: str) -> dict[str, float]:
    """补齐用户提到但没直接给出金额的项目，目前只处理「退一赔三」。"""

    if (
        cause == "消费维权"
        and re.search(r"退一赔三|假一赔三|三倍", text)
        and "商品价款" in amounts
        and "惩罚性赔偿" not in amounts
    ):
        amounts = dict(amounts)
        amounts["惩罚性赔偿"] = max(amounts["商品价款"] * 3, 500)
    return amounts


def findings_to_profile_parts(
    cause: str, findings, strong: set[str] | None = None
) -> tuple[dict, dict, dict, list[str]]:
    """把逐项认定结果落回案情结构。

    `missing` 必须是「要件全集 − 已持有」的**差集**，不是要件全集。
    误工费的要件是〔误工证明、工资流水〕，用户已交误工证明时，
    补证清单只能写「缺工资流水」——写成「缺误工证明、工资流水」会让
    用户去补一份他手上已经有的材料，同时在同一份报告里产生
    「结论说缺、金额计算说有」的自相矛盾。
    """

    rules = CLAIM_RULES.get(cause, {})
    held = strong or set()
    supported: dict[str, float] = {}
    blocked: dict[str, dict[str, object]] = {}
    notes: list[str] = []
    for finding in findings:
        if finding.status == "supported":
            supported[finding.item] = finding.counted
            continue
        rule = rules.get(finding.item) or {"strengthen": []}
        required = list(finding.required)
        missing = [name for name in required if name not in held]
        blocked[finding.item] = {
            "amount": finding.claimed,
            "missing": missing,
            "required": required,
            "strengthen": rule.get("strengthen", []),
            "kind": finding.status,
            "standard": finding.standard,
            "params": list(finding.missing_params),
            "basis": finding.basis,
        }
        notes.append(f"{finding.item}：{finding.basis}")
    return supported, blocked, {}, notes
def build_profile(
    description: str,
    file_names: list[str] | None = None,
    region: str = "",
    confirmed_evidence: list[str] | None = None,
    waived_evidence: list[str] | None = None,
    quality_answers: dict[str, list[str]] | None = None,
    waive_all: bool = False,
    material_facts: list | None = None,
    role: str | None = None,
) -> CaseProfile:
    """把用户原话与上传材料转成结构化案情。

    `role` 决定「我」是谁：主张方（原告）还是抗辩方（被告）。
    这不只是措辞问题——「我负主要责任」在两种身份下的含义正好相反，
    解析责任比例时必须知道用户站在哪一边。
    """

    text = description.strip()
    file_names = file_names or []
    cause_review = review_cause(" ".join(file_names) + "\n" + text)
    cause = cause_review['selected'] or '一般民事纠纷'
    strong_text, weak_text = extract_evidence(text)
    evidence_from_files = infer_evidence_from_filenames(file_names)
    # 用户明确勾选「我已有这份材料」的，直接按有材料处理，不依赖文件名识别
    confirmed = {name for name in (confirmed_evidence or []) if name in EVIDENCE_VOCAB}
    # 上传材料的**正文**里读到的证据线索（以前只用文件名，正文从未被打开）
    material_tags = evidence_from_materials(material_facts or [])
    strong = strong_text | evidence_from_files | confirmed | material_tags
    weak = weak_text - strong
    evidence = strong | weak

    amounts = extract_amounts(text, cause)
    amounts = infer_implied_items(cause, amounts, text)
    unquantified = [
        item
        for item, aliases in ITEM_ALIASES.get(cause, {}).items()
        if item not in amounts and any(alias in text for alias in aliases)
    ]
    item_findings = assess_items(cause, amounts, strong, weak, quality_answers)
    supported, blocked, partial, notes = findings_to_profile_parts(cause, item_findings, strong)

    # 用户提了、但本系统没有对应计算规则的赔偿项目。
    # 绝不能让它静默消失——报告看起来一切正常、却漏掉了用户最在意的那一项，
    # 是这个领域最危险的失败模式（斯坦福 Justice Innovation 2026 课程报告有实例记录）。
    _known_aliases = {
        alias
        for names in ITEM_ALIASES.get(cause, {}).values()
        for alias in names
    } | set(CLAIM_RULES.get(cause, {})) | set(amounts)
    unrecognized = find_unrecognized_claims(text, recognized=set(amounts), known_aliases=_known_aliases)

    sources: dict[str, str] = {}
    for item in sorted(evidence):
        if item in material_tags:
            # 正文里读到的比文件名可信，说明用户到底交了哪份材料
            sources[item] = (
                "描述提及 + 材料正文中读到"
                if item in (strong_text | weak_text)
                else "材料正文中读到（已上传）"
            )
        elif item in evidence_from_files and item in (strong_text | weak_text):
            sources[item] = "描述提及 + 已上传"
        elif item in evidence_from_files:
            sources[item] = "已上传"
        elif item in confirmed:
            sources[item] = "用户确认已有"
        elif item in strong:
            sources[item] = "描述中提及材料名称，待上传原件"
        else:
            sources[item] = "仅口头提及，待补材料"

    relevant = set(amounts) | set(unquantified)
    required = sorted({need for name, rule in CLAIM_RULES.get(cause, {}).items() if name in relevant for need in rule["required"]})
    missing = sorted((set(required) | explicitly_missing_evidence(text)) - strong)

    # 材料解析结果要说给人听：读到了几份、哪几份读不到、金额对不上在哪
    material_summary = summarize(material_facts or [])
    material_notes: list[str] = []
    if material_facts:
        if material_summary["total"]:
            material_notes.append(material_summary["text"])
        material_notes += cross_check_amounts(material_facts, amounts)
        material_notes += [
            f"{item.name}：{item.reason}" for item in material_facts if not item.parsed
        ]

    responsibility_ratio, responsibility_basis = parse_responsibility_detail(
        text, cause, role
    )
    responsibility_review = review_responsibility(text, cause, role)
    # 对方完全不担责（我方全责 / 对方无责任）：索赔缺乏责任基础，
    # 后面的结论、策略与文书都要据此改口径，不能继续按「能拿多少」讲
    claim_has_no_basis = cause != "交通事故人身损害赔偿" and responsibility_applies(cause) and responsibility_ratio <= 0.0
    client_share, client_bears_majority = client_share_of(responsibility_ratio, cause, role)

    return CaseProfile(
        summary=text[:60] or "用户未提供案情描述",
        cause=cause,
        description=text,
        region=region,
        responsibility_ratio=responsibility_ratio,
        timeline=[],
        disputed_points=_disputed_points(cause, blocked),
        available_evidence=sorted(evidence),
        missing_evidence=missing,
        evidence_sources=sources,
        evidence_notes=notes + material_notes,
        extra={
            "cause_review": cause_review,
            "unquantified_items": unquantified,
            "amount_conflicts": {item: values for item, values in extract_amount_candidates(text, cause).items() if len(values) > 1},
            # 提到了但系统没有计算规则的项目：必须在报告里显式告知
            "unrecognized_claims": unrecognized,
            # 「实际持有」与「只是提到过」必须分开记：
            # available_evidence 是两者的并集，直接拿去写「已提交材料」会把
            # 用户口头说过但压根没拿出来的票据也报成已提交——用户会白跑一趟。
            "held_evidence": sorted(strong),
            "mentioned_evidence": sorted(weak),
            "waived_evidence": sorted(
                {name for name in (waived_evidence or []) if name in EVIDENCE_VOCAB}
            ),
            "quality_answers": dict(quality_answers or {}),
            "sufficiency": sufficiency(item_findings),
            # 材料正文解析结果（含未解析原因）：补交轮次直接复用，不重复解析
            "material_facts": [item.to_dict() for item in (material_facts or [])],
            "material_summary": material_summary,
            # 该案由是否适用责任比例（消费维权、劳动争议不适用）
            "responsibility_applies": responsibility_applies(cause),
            "responsibility_basis": responsibility_basis,
            "responsibility_review": responsibility_review,
            "claim_has_no_basis": claim_has_no_basis,
            "fault_share_zero": responsibility_applies(cause) and responsibility_ratio <= 0.0,
            # 「我方承担多少」与「我方是不是主要责任方」：结论先讲哪一头看这两个
            "client_share": client_share,
            "client_bears_majority": client_bears_majority,
            # 用户明确表示「材料拿不出来，就按现有情况给结论」：
            # 这类参数（误工天数、当地工资标准等）不是证据名称，无法逐个 waive，
            # 只能用这个开关整体放行，否则补证清单永远消不掉。
            "waive_all": bool(waive_all),
        },
        claim_items=supported,
        blocked_items=blocked,
        partial_items=partial,
        item_findings=item_findings,
    )


def _disputed_points(cause: str, blocked: dict[str, dict[str, object]]) -> list[str]:
    points = {
        "交通事故人身损害赔偿": ["赔偿项目范围", "责任比例", "误工费与护理费标准"],
        "消费维权": ["是否构成欺诈", "能否主张惩罚性赔偿"],
        "劳动争议": ["劳动关系认定", "解除是否合法", "补偿标准"],
    }.get(cause, ["责任划分", "损失范围"])
    for item in blocked:
        points.append(f"{item}能否获得支持")
    return points
