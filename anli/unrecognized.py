"""检出「用户提了、但本系统没有对应计算规则」的赔偿项目，并如实告知。

为什么必须做这件事
------------------
斯坦福大学 Justice Innovation 实验室 2026 年法律 AI 课程报告记录了一个
真实失败模式：某个团队做「合理住宿要求函」机器人时，用户在对话**早期**
提到需要辅助犬 accommodation，模型在后半段把它忘了。生出来的信函
**语句流畅、格式专业、看起来完全正常**——但恰恰漏掉了用户打这个电话
要解决的那件事。报告原话：

    "Nothing looks wrong, but the document omits the very thing the person
     called about."

在本系统里，同一风险是真实存在的：`CLAIM_RULES` 只覆盖少量项目
（交安 6 项 / 消费 3 项 / 劳动 2 项）。用户说「我还要求精神损害抚慰金 3 万元」，
`unquantified` 机制抓不到（它只认 `ITEM_ALIASES` 里已知项目的别名），
于是这句话**静默消失在报告里**——用户以为系统算过了，报告却只字未提。

本模块的判据
------------
**宁可多报，不可漏报。** 只在文本里出现「费 / 金 / 赔偿 / 损失」这类
**赔偿语境词**，且该词**不是**已识别的项目，也不是常见的非赔偿表述时，
才计入「你提到但未纳入计算」。宁可让用户看到一条多余提示，
也不要让用户以为系统算过了而其实没算。
"""

from __future__ import annotations

import re

# 已识别的项目及其别名（与 intake.ITEM_ALIASES 保持一致，由调用方传入以避免循环依赖）
# 常见的人身损害赔偿项目：系统当前只实现了其中一部分
COMMON_COMPENSATION_TERMS: list[str] = [
    "精神损害抚慰金", "精神损害赔偿金", "精神损失费", "精神赔偿",
    "残疾辅助器具费", "辅助器具费", "后续治疗费", "康复费",
    "住院伙食补助费", "伙食补助费", "营养费", "护理费",
    "丧葬费", "死亡赔偿金", "被扶养人生活费", "抚养费",
    "车辆维修费", "车辆损失费", "停运损失费", "施救费",
    "施救费用", "鉴定费", "公证费", "诉讼费", "律师费",
    "误工费", "医疗费", "交通费", "伤残赔偿金", "残疾赔偿金",
    "惩罚性赔偿", "退一赔三", "商品价款", "惩罚性赔偿金",
    "产品责任赔偿金", "工伤津贴", "停工留薪期工资", "经济补偿金",
    "赔偿金", "损失费", "补偿金", "违约金", "利息", "租金",
]

# 非赔偿语境：这些词虽然带「费/金」，但不是向对方主张的赔偿项目
_NOT_A_CLAIM = re.compile(
    r"(律师费|诉讼费).{0,6}(由|承担|负担|另行|自行)"      # 「诉讼费由被告承担」是费用负担，不是索赔项
    r"|鉴定费|公证费"                                     # 程序性费用，另行处理
)
# 赔偿语境：出现这些词才认为用户可能在主张什么
_CLAIM_CONTEXT = re.compile(r"(要求|主张|索赔|赔|损失|损失费|应赔|应给|要赔|额外|另加|还要求)")

STOP = {"费用", "损失", "赔偿", "金"}


def find_unrecognized_claims(
    text: str,
    recognized: set[str] | None = None,
    known_aliases: set[str] | None = None,
) -> list[str]:
    """从原话里找出「提到了但没有计算规则」的赔偿项目。

    参数
    ----
    text            用户原话
    recognized      本次已被识别为索赔项的项目名（如 {'医疗费', '误工费'}）
    known_aliases   所有已知项目的别名（含未提及的），用于避免重复报出

    返回
    ----
    命中的项目名列表，按在原话中出现的先后排序。
    """

    if not text:
        return []
    recognized = recognized or set()
    known_aliases = known_aliases or set()

    hits: list[tuple[int, str]] = []
    for term in COMMON_COMPENSATION_TERMS:
        if term in STOP:
            continue
        pos = text.find(term)
        if pos < 0:
            continue
        # 已经被当成索赔项或已知别名 → 不报
        if term in recognized or term in known_aliases:
            continue
        # 前后文里若已有赔偿语境词，进一步确认这是「主张」而非陈述
        window = text[max(0, pos - 12) : pos + len(term) + 12]
        if _NOT_A_CLAIM.search(window):
            continue
        has_amount = bool(re.match(r"\s*[:：]?\s*[0-9０-９]", text[pos + len(term):]))
        if not has_amount and not _CLAIM_CONTEXT.search(text) and not _CLAIM_CONTEXT.search(window):
            continue
        hits.append((pos, term))

    hits.sort()
    # 「精神损害抚慰金 / 精神损害赔偿金 / 精神损失费」是同一回事，保留最长的表述
    out: list[str] = []
    for _, term in hits:
        if any(term in kept or kept in term for kept in out):
            continue
        out.append(term)
    return out
