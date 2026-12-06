"""逐项材料条件计算。持有材料不等于真实性、关联性或责任已经核验。

supported 表示可列出待核计算基数；standard 表示还缺条件或参数；
unsupported 表示现有材料尚不能形成计算。均不表示法院的支持结论。
材料齐备度只用于提示补证，不用于按比例折算赔偿金额。
"""

from __future__ import annotations

from dataclasses import dataclass, field

STATUS_LABEL = {
    "supported": "可列待核计算基数",
    "standard": "条件或参数待核",
    "unsupported": "现有材料尚不能计入",
}


@dataclass
class ItemFinding:
    item: str
    claimed: float
    status: str  # supported | standard | unsupported
    counted: float
    basis: str
    required: list[str] = field(default_factory=list)
    standard: str = ""
    missing_params: list[str] = field(default_factory=list)
    note: str = ""


def _has(strong: set[str], *names: str) -> bool:
    return any(name in strong for name in names)


# --------------------------------------------------------------------- 交通事故
def _medical(item, amount, strong, weak, answers) -> ItemFinding:
    if _has(strong, "医疗费票据"):
        return ItemFinding(
            item, amount, "supported", amount,
            "陈述持有医疗费票据，暂列费用基数；需结合病历核对本次治疗、必要性及原件",
            required=["医疗费票据"],
        )
    if _has(strong, "病历"):
        return ItemFinding(
            item, amount, "standard", 0.0,
            "陈述持有病历，治疗事实与本案关联仍待核对，缺费用凭证",
            required=["医疗费票据", "病历"],
            standard="需用医疗机构出具的费用清单或对方认可来确定实际支出",
            missing_params=["医院费用清单或盖章的费用明细"],
        )
    return ItemFinding(
        item, amount, "unsupported", 0.0,
        "没有任何医疗费用凭证，举证不能",
        required=["医疗费票据", "病历"],
        note="可尝试向医院调取费用清单，否则该项难以支持",
    )


def _lost_income(item, amount, strong, weak, answers) -> ItemFinding:
    detail = answers.get("误工证明") or []
    has_proof = _has(strong, "误工证明")
    has_flow = _has(strong, "工资流水")
    if has_proof and (has_flow or "amount" in detail):
        return ItemFinding(
            item, amount, "supported", amount,
            "陈述持有误工证明与收入材料，暂列收入损失基数；实际减少、误工期限与本案因果仍待核",
            required=["误工证明", "工资流水"],
        )
    if has_proof:
        return ItemFinding(
            item, amount, "standard", 0.0,
            "有误工证明，但未写明扣发金额、也没有收入流水佐证",
            required=["误工证明", "工资流水"],
            standard="按受诉法院所在地相同或相近行业上一年度职工平均工资 × 误工天数计算",
            missing_params=["误工天数", "当地相同或相近行业上一年度职工平均工资"],
        )
    return ItemFinding(
        item, amount, "unsupported", 0.0,
        "没有误工证明等材料，无法证明收入减少",
        required=["误工证明", "工资流水"],
        note="可补开单位误工证明或提供工资流水后再主张",
    )


def _nursing(item, amount, strong, weak, answers) -> ItemFinding:
    if _has(strong, "护理费票据"):
        return ItemFinding(
            item, amount, "supported", amount,
            "陈述持有护理费票据，暂列支出基数；护理必要性、人数、期限与本案关联仍待核",
            required=["护理费票据"],
        )
    if _has(strong, "病历"):
        return ItemFinding(
            item, amount, "standard", 0.0,
            "陈述持有病历，尚不能据材料名称确定需要护理，缺护理依据及费用凭证",
            required=["护理费票据", "病历"],
            standard="参照当地护工从事同等级别护理的劳务报酬标准 × 护理期限计算",
            missing_params=["护理期限", "当地护工劳务报酬标准"],
        )
    return ItemFinding(
        item, amount, "unsupported", 0.0,
        "既无护理费凭证，也无需要护理的医嘱",
        required=["护理费票据", "病历"],
    )


def _transport(item, amount, strong, weak, answers) -> ItemFinding:
    if _has(strong, "交通费票据"):
        return ItemFinding(
            item, amount, "supported", amount,
            "陈述持有交通票据，暂列费用基数；就医地点、时间、人数与票据对应仍待核",
            required=["交通费票据"],
        )
    return ItemFinding(
        item, amount, "unsupported", 0.0,
        "没有交通费票据，通常不予支持",
        required=["交通费票据"],
        note="法院有时会酌情支持少量，但金额远低于主张额",
    )


def _nutrition(item, amount, strong, weak, answers) -> ItemFinding:
    if _has(strong, "医嘱营养证明"):
        return ItemFinding(
            item, amount, "standard", 0.0,
            "陈述持有营养医嘱材料，具体内容、营养必要性及期限待核",
            required=["医嘱营养证明"],
            standard="根据医嘱与伤情，按当地标准酌定营养期与每日金额",
            missing_params=["营养期", "当地营养费标准"],
        )
    return ItemFinding(
        item, amount, "unsupported", 0.0,
        "没有医嘱写明需要加强营养，通常不予支持",
        required=["医嘱营养证明"],
    )


def _disability(item, amount, strong, weak, answers) -> ItemFinding:
    if _has(strong, "伤残鉴定"):
        return ItemFinding(
            item, amount, "standard", 0.0,
            "有伤残鉴定意见，赔偿金额需按等级计算",
            required=["伤残鉴定"],
            standard="当地上一年度居民人均可支配收入 × 赔偿年限 × 伤残赔偿系数",
            missing_params=["伤残等级", "赔偿年限", "当地居民人均可支配收入"],
        )
    return ItemFinding(
        item, amount, "unsupported", 0.0,
        "没有伤残等级鉴定，无法主张残疾赔偿金",
        required=["伤残鉴定"],
        note="治疗终结后可申请伤残鉴定，构成伤残才可主张",
    )


# --------------------------------------------------------------------- 消费维权
def _goods_price(item, amount, strong, weak, answers) -> ItemFinding:
    if _has(strong, "订单截图"):
        return ItemFinding(
            item, amount, "supported", amount,
            "据订单陈述核对交易价款；这里只列退款基础金额，退货、解除或其他退款依据仍需核对，不自动认定应退款",
            required=["订单截图"],
        )
    return ItemFinding(
        item, amount, "unsupported", 0.0,
        "没有订单或支付凭证，无法认定实际支付金额",
        required=["订单截图"],
    )


def _punitive(item, amount, strong, weak, answers) -> ItemFinding:
    has_talk = _has(strong, "聊天记录")
    has_ad = _has(strong, "商品宣传页面")
    if has_talk and has_ad:
        return ItemFinding(
            item, amount, "standard", 0.0,
            "有宣传页面与沟通记录，但尚未核验虚假内容、经营者知情及购买因果；不自动计入惩罚性赔偿",
            required=["聊天记录", "商品宣传页面"],
            standard="欺诈成立后增加价款三倍赔偿，不足500元为500元；退款依据另核",
            missing_params=["生活消费关系", "具体虚假或隐瞒内容", "经营者知情或故意", "购买决定的因果联系及反证"],
        )
    if has_talk or has_ad:
        return ItemFinding(
            item, amount, "standard", 0.0,
            "有部分证据，但欺诈要件尚不完整",
            required=["聊天记录", "商品宣传页面"],
            standard="需证明经营者存在虚假或误导性陈述且具有主观故意，方可按价款三倍计算",
            missing_params=["具体虚假内容及经营者知情", "购买因果、生活消费关系及反证"],
        )
    return ItemFinding(
        item, amount, "unsupported", 0.0,
        "没有证明虚假宣传的材料，欺诈难以认定",
        required=["聊天记录", "商品宣传页面"],
    )


# --------------------------------------------------------------------- 劳动争议
def _wage(item, amount, strong, weak, answers) -> ItemFinding:
    if _has(strong, "工资流水"):
        return ItemFinding(
            item, amount, "supported", amount,
            "陈述持有工资流水，暂列工资请求基数；工资约定、出勤、已付与欠付或加班情况待核",
            required=["工资流水"],
        )
    return ItemFinding(
        item, amount, "standard", 0.0,
        "没有工资流水，需按约定工资标准计算",
        required=["工资流水"],
        standard="按劳动合同约定的工资标准或用人单位工资表计算",
        missing_params=["劳动合同约定的工资标准", "欠发月份"],
    )


def _severance(item, amount, strong, weak, answers) -> ItemFinding:
    if _has(strong, "劳动合同") and _has(strong, "解除通知"):
        return ItemFinding(
            item, amount, "standard", 0.0,
            "劳动关系与解除事实有材料支撑，金额需按法定标准计算",
            required=["劳动合同", "解除通知"],
            standard="按工作年限与解除前十二个月平均工资计算经济补偿",
            missing_params=["工作年限", "解除前十二个月平均工资"],
        )
    return ItemFinding(
        item, amount, "unsupported", 0.0,
        "缺少劳动合同或解除通知，经济补偿难以支持",
        required=["劳动合同", "解除通知"],
    )


ASSESSORS = {
    ("交通事故人身损害赔偿", "医疗费"): _medical,
    ("交通事故人身损害赔偿", "误工费"): _lost_income,
    ("交通事故人身损害赔偿", "护理费"): _nursing,
    ("交通事故人身损害赔偿", "交通费"): _transport,
    ("交通事故人身损害赔偿", "营养费"): _nutrition,
    ("交通事故人身损害赔偿", "伤残赔偿金"): _disability,
    ("消费维权", "商品价款"): _goods_price,
    ("消费维权", "惩罚性赔偿"): _punitive,
    ("劳动争议", "工资及加班费"): _wage,
    ("劳动争议", "经济补偿"): _severance,
}


def _default(item, amount, strong, weak, answers) -> ItemFinding:
    if strong:
        return ItemFinding(
            item, amount, "standard", 0.0,
            "现有材料名称不能证明该项目金额，需定位相关事实、凭证与计算依据",
        )
    return ItemFinding(
        item, amount, "unsupported", 0.0,
        "没有材料支撑，举证不能",
    )


def assess_items(
    cause: str,
    claimed: dict[str, float],
    strong: set[str],
    weak: set[str],
    quality_answers: dict[str, list[str]] | None = None,
) -> list[ItemFinding]:
    answers = quality_answers or {}
    findings: list[ItemFinding] = []
    for item, amount in claimed.items():
        assessor = ASSESSORS.get((cause, item), _default)
        findings.append(assessor(item, amount, strong, weak, answers))
    return findings


def sufficiency(findings: list[ItemFinding]) -> float:
    """材料齐备度：按主张金额加权，1 仅表示每一项均陈述持有对应材料，不代表已证明事实。"""

    if not findings:
        # 一项金额都没有时，谈不上「齐备」，不能给满分
        return 0.0
    total = sum(item.claimed for item in findings)
    if total <= 0:
        return 1.0
    weight = {"supported": 1.0, "standard": 0.5, "unsupported": 0.0}
    scored = sum(item.claimed * weight.get(item.status, 0.0) for item in findings)
    return round(scored / total, 3)
