"""策略建议：把评估结果翻译成按角色、按优先级排序的行动方案。

同一个案子，主张方、抗辩方、法官视角该做的事完全不同：
- 主张方：把损失做实、把金额顶上去、选成本最低的路径。
- 抗辩方：找对方证据和计算的问题，把责任和金额压下来。
- 法官视角：归纳争点、分配举证责任、看调解空间。
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .evidence_chain import potential_cap
from .models import CaseProfile, FeasibilityAssessment, Role


def format_range(low: float | None, high: float | None) -> str:
    """区间展示（不带「约」）：上限等于下限时显示单值，避免出现「899–899」。"""

    if low is None or high is None:
        return "无数据"
    if round(low) == round(high):
        return f"{low:.0f}"
    return f"{low:.0f}–{high:.0f}"


def approx_range(low: float | None, high: float | None) -> str:
    """带「约」的区间，金额统一估算口径。"""

    if low is None or high is None:
        return "无数据"
    return f"约 {format_range(low, high)} 元"


def approx(value: float | None) -> str:
    """金额一律用估算口径：赔偿金额本身不确定，不写成确定结论。"""

    return "无数据" if value is None else f"约 {value:.0f} 元"


@dataclass
class Strategy:
    priority: str  # P0 立刻做 / P1 建议做 / P2 视情况
    action: str
    reason: str
    expected: str
    materials: list[str] = field(default_factory=list)


def build_strategies(
    profile: CaseProfile,
    assessment: FeasibilityAssessment,
    blocked_items: dict[str, dict[str, object]],
    limitation_days: int | None = None,
    role: Role = Role.CLAIMANT,
) -> list[Strategy]:
    strategies: list[Strategy] = []
    if (profile.extra or {}).get("claim_has_no_basis"):
        # 责任认定已经把对方摘出去了：这时「补材料抬高金额」是错的方向，
        # 第一顺位只能是核对认定书本身（复核），其次才是协商与成本控制
        if role == Role.DEFENDANT:
            strategies.append(
                Strategy(
                    priority="P0",
                    action="以事故认定书为核心固定「你方不担责」这一抗辩",
                    reason="按描述责任由对方承担，你方没有赔付基础",
                    expected="对方的主张缺乏责任基础，原则上无需赔付",
                    materials=["事故认定书", "行车记录仪或现场照片"],
                )
            )
        elif role == Role.JUDGE:
            strategies.append(
                Strategy(
                    priority="P0",
                    action="先固定责任认定这一基础事实，再谈损失",
                    reason="责任由原告一方承担，被告不承担责任",
                    expected="责任层面已无争议空间，损失认定只在原告内部有意义",
                    materials=["事故认定书"],
                )
            )
        else:
            strategies.append(
                Strategy(
                    priority="P0",
                    action="先核对事故认定书本身是否有误，必要时在三日内申请复核",
                    reason="按描述责任由你方承担、对方无责任：向对方索赔缺乏责任基础，"
                           "补材料也改变不了这一点",
                    expected="若认定确有错误并复核改判，索赔才有基础；否则金额再高也难以支持",
                    materials=["事故认定书", "现场照片", "行车记录仪", "证人联系方式"],
                )
            )
        # 责任基础不成立时，「补材料抬高金额」「向保险公司索赔」「做伤残鉴定」
        # 这类建议全是误导：这里只留一条成本控制建议
        if role == Role.CLAIMANT:
            strategies.append(
                Strategy(
                    priority="P1",
                    action="暂缓起诉，先把成本压住，等责任问题有结论再决定",
                    reason="责任基础不成立时起诉，诉讼费与时间大概率白花",
                    expected="避免在没把握的案子上先支出诉讼成本",
                    materials=["认定书复核结果"],
                )
            )
        elif role == Role.DEFENDANT:
            strategies.append(
                Strategy(
                    priority="P1",
                    action="对方坚持索赔时，书面回复只讲责任，不进入金额讨价还价",
                    reason="责任不成立的情况下谈金额，等于承认责任",
                    expected="把争点固定在责任层面，避免被拖进金额谈判",
                    materials=["事故认定书", "书面回复记录"],
                )
            )
        return strategies
    if (profile.extra or {}).get("client_bears_majority"):
        # 责任比例已定、却由我方担主要责任：先把预期按比例折算，别按全额谈
        share = profile.extra.get("client_share") or 0.0
        opponent = round(1.0 - share, 2)
        if role == Role.CLAIMANT:
            strategies.append(
                Strategy(
                    priority="P0",
                    action="先核对责任与保险赔付路径，再评估索赔金额",
                    reason=f"按描述你方过错份额为 {share:.0%}；不能把对方过错份额 {opponent:.0%} 直接当成全部赔付比例",
                    expected="核对交通主体、保险限额及已赔付金额，避免直接用过错比例压低全部请求",
                    materials=["事故认定书", "交强险及商业险资料", "已赔付记录"],
                )
            )
        elif role == Role.DEFENDANT:
            strategies.append(
                Strategy(
                    priority="P0",
                    action="核对责任依据及保险路径，把力气花在金额与证据上",
                    reason=f"按描述你方过错份额为 {share:.0%}；原件及赔付条件尚待核验，不自动建议接受责任认定",
                    expected="明确保险与个人赔付范围，再逐项核对对方主张的依据",
                    materials=["事故认定书", "病历对照清单", "误工证明与流水"],
                )
            )
    strategies += _amount_strategies(profile, assessment, blocked_items, role)
    if limitation_days is not None and limitation_days <= 180:
        strategies.append(
            Strategy(
                priority="P0",
                action=(
                    "立即启动主张程序并保留书面催告记录"
                    if role == Role.CLAIMANT
                    else "核对对方主张是否已过时效，作为第一顺位抗辩"
                ),
                reason=f"距时效届满约 {limitation_days} 天",
                expected=(
                    "避免因时效问题丧失胜诉权"
                    if role == Role.CLAIMANT
                    else "若已过时效且你提出抗辩，对方请求可能被驳回"
                ),
                materials=["书面催告记录", "送达凭证"],
            )
        )
    strategies += _path_strategies(profile, assessment, role)
    if (profile.extra or {}).get("unrecognized_claims"):
        strategies.insert(0, Strategy(
            priority="P0", action="先核对未纳入计算的项目，再评估整体诉求",
            reason="部分项目没有计算规则，现有金额只覆盖已评估的损失",
            expected="补充材料并请专业人士复核遗漏项目，避免误把未计算当作不支持",
        ))
    return strategies


# --------------------------------------------------------------------- 金额与证据
def _amount_strategies(
    profile: CaseProfile,
    assessment: FeasibilityAssessment,
    blocked_items: dict[str, dict[str, object]],
    role: Role,
) -> list[Strategy]:
    out: list[Strategy] = []

    unquantified = list(profile.extra.get("unquantified_items") or [])
    if len(unquantified) >= 2:
        # 多项未量化时聚合成一条，避免 P0 列表出现五条几乎一样的「补充XX金额」
        joined = "、".join(unquantified)
        if role == Role.CLAIMANT:
            out.append(
                Strategy(
                    priority="P0",
                    action=f"补齐这几项损失的金额与凭证：{joined}",
                    reason="提到但没有金额的项目，系统无法计入损失",
                    expected="补齐后这些项目才能进入主张范围",
                    materials=[f"{item}的凭证或计算依据" for item in unquantified],
                )
            )
        elif role == Role.DEFENDANT:
            out.append(
                Strategy(
                    priority="P1",
                    action=f"要求对方就{joined}给出金额和计算依据",
                    reason="对方只提项目却没给金额，这部分主张尚未成立",
                    expected="对方举证不能的部分不应计入赔偿",
                    materials=["举证通知书回复", "质证意见"],
                )
            )
        unquantified = []
    for item in unquantified:
        if role == Role.CLAIMANT:
            out.append(
                Strategy(
                    priority="P0",
                    action=f"补充{item}的具体金额",
                    reason=f"你提到了{item}，但没有给出金额，系统无法把它计入损失",
                    expected="补齐金额后这部分才能进入主张范围",
                    materials=[f"{item}的凭证或计算依据"],
                )
            )
        elif role == Role.DEFENDANT:
            out.append(
                Strategy(
                    priority="P1",
                    action=f"要求对方就{item}给出金额和计算依据",
                    reason=f"对方只提{item}却没给金额，说明这部分主张尚未成立",
                    expected="对方举证不能的部分不应计入赔偿",
                    materials=["举证通知书回复", "质证意见"],
                )
            )
        else:
            out.append(
                Strategy(
                    priority="P1",
                    action=f"要求双方就{item}补充金额与计算依据",
                    reason="该项有主张无金额，事实尚未查清",
                    expected="查清后该项才能进入裁判范围",
                )
            )

    ranked = sorted(
        blocked_items.items(),
        key=lambda pair: float(pair[1].get("amount") or 0),
        reverse=True,
    )
    for item, info in ranked:
        amount = float(info.get("amount") or 0)
        if amount <= 0:
            continue
        kind = str(info.get("kind") or "unsupported")
        params = [str(name) for name in (info.get("params") or [])]
        missing = "、".join(
            params or [str(name) for name in (info.get("missing") or [])]
        )
        if kind == "standard":
            out.append(
                Strategy(
                    priority="P0" if amount >= 1000 else "P1",
                    action=f"补齐{missing}，按法定标准主张{item}（约 {amount:.0f} 元）",
                    reason=f"{info.get('basis') or '该项缺凭证'}；法院会按法定标准计算，而不是直接不支持",
                    expected="补齐参数后该项可按标准计算，进入可支持金额",
                    materials=params,
                )
            )
            continue
        if role == Role.CLAIMANT:
            out.append(
                Strategy(
                    priority="P0" if amount >= 1000 else "P1",
                    action=f"补齐{missing}，把{item}计入损失",
                    reason=f"目前缺{missing}，{item} 的 {amount:.0f} 元可能全部不予支持（不是打折扣，是归零）",
                    expected=f"补上材料后这 {amount:.0f} 元才有机会进入可支持金额",
                    materials=[str(name) for name in (info.get("missing") or [])],
                )
            )
        elif role == Role.DEFENDANT:
            out.append(
                Strategy(
                    priority="P0" if amount >= 1000 else "P1",
                    action=f"要求对方出示{missing}，否则不认可 {item} {amount:.0f} 元",
                    reason="该项缺证据支撑，举证不能的后果应由主张方承担",
                    expected=f"若对方拿不出，这 {amount:.0f} 元可能不被支持",
                    materials=["质证意见", "证据目录"],
                )
            )
        else:
            out.append(
                Strategy(
                    priority="P1",
                    action=f"就{item}（{amount:.0f} 元）组织举证与质证",
                    reason=f"该项缺{missing}，属于需要查明的事实",
                    expected="明确该项目是否具备证据基础",
                    materials=[str(name) for name in (info.get("missing") or [])],
                )
            )

    # 预期校准放在最后：一项都撑不起来时，先补证据比谈金额更重要
    if (profile.extra or {}).get("unrecognized_claims"):
        return out  # A partial computation cannot justify reducing the whole claim.
    if assessment.legal_cap <= 0 and role == Role.CLAIMANT:
        out.insert(
            0,
            Strategy(
                priority="P0",
                action="先补齐关键材料，再谈赔偿金额",
                reason="目前没有任何一项有材料支撑，按证据规则这些主张可能全部不予支持，谈金额没有意义",
                expected="补齐材料后才有可支持金额，谈判才有基础",
            ),
        )
        return out

    if assessment.likely_high is None or assessment.has_synthetic or assessment.low_sample or assessment.provisional:
        return out
    if role == Role.DEFENDANT:
        if assessment.expectation > assessment.likely_high:
            out.append(
                Strategy(
                    priority="P1",
                    action=f"把可接受的赔偿上限锚定在 {assessment.likely_high:.0f} 元左右再谈",
                    reason=(
                        f"对方主张 {assessment.expectation:.0f} 元，但按现有证据与同类判决"
                        f"可能只支持到 {assessment.likely_high:.0f} 元，超出部分不必接受"
                    ),
                    expected="把谈判起点从对方主张拉回到判决区间，减少不必要的赔付",
                )
            )
    elif role == Role.JUDGE:
        if assessment.expectation > assessment.likely_high:
            out.append(
                Strategy(
                    priority="P1",
                    action=f"以 {assessment.likely_high:.0f} 元作为调解与裁判的参照上限",
                    reason=(
                        f"标的 {assessment.expectation:.0f} 元，但按现有证据与同类判决"
                        f"只支持到约 {assessment.likely_high:.0f} 元，差额部分需要向双方释明"
                    ),
                    expected="把双方预期拉回证据范围内，提高调解成功率",
                )
            )
    elif assessment.expectation > assessment.likely_high:
        out.append(
            Strategy(
                priority="P1",
                action=(
                    f"把索赔预期从 {assessment.expectation:.0f} 元调整到 "
                    f"{assessment.likely_high:.0f} 元左右"
                ),
                reason="按现有证据和同类判决，超出部分很难获得支持，坚持高诉求反而会拉长协商周期",
                expected="协商更容易达成，避免因预期过高而白跑程序",
            )
        )
    return out


# --------------------------------------------------------------------- 路径与打法
def _path_strategies(
    profile: CaseProfile, assessment: FeasibilityAssessment, role: Role
) -> list[Strategy]:
    cause = profile.cause
    cap = assessment.likely_high
    out: list[Strategy] = []

    if cause == "交通事故人身损害赔偿":
        if role == Role.CLAIMANT:
            out.append(
                Strategy(
                    priority="P0",
                    action="先向对方保险公司索赔，再考虑诉讼",
                    reason="交强险在责任限额内不按责任比例赔付，商业险按合同赔，保险先行通常比诉讼更快拿到钱",
                    expected="多数损失可在理赔阶段解决，诉讼只作兜底",
                    materials=["事故认定书", "医疗费票据", "损失清单"],
                )
            )
            if "伤残鉴定" not in profile.available_evidence:
                out.append(
                    Strategy(
                        priority="P1",
                        action="评估是否构成伤残并申请鉴定",
                        reason="构成伤残才能主张残疾赔偿金和精神损害抚慰金，通常是金额落差最大的一块",
                        expected="如构成伤残，赔偿总额可能明显提高",
                        materials=["病历", "出院小结", "影像资料"],
                    )
                )
        elif role == Role.DEFENDANT:
            out.append(
                Strategy(
                    priority="P0",
                    action="先让保险在交强险限额内赔付，不要自己先掏钱",
                    reason="交强险在责任限额内不按责任比例赔，自掏腰包再找保险理赔容易吃亏",
                    expected="由保险先行承担大部分赔偿，降低个人支出",
                    materials=["保险单", "事故认定书"],
                )
            )
            out.append(
                Strategy(
                    priority="P0",
                    action="针对医疗费关联性、误工费基数、护理费必要性逐项质证",
                    reason="赔偿项目需与事故有因果关系且证据充分，非医保用药、与事故无关的旧病、无医嘱的营养费都可能被核减",
                    expected="可核减对方主张中缺乏依据的部分",
                    materials=["病历对照清单", "误工证明与流水", "用药清单"],
                )
            )
            out.append(
                Strategy(
                    priority="P1",
                    action="核对责任认定比例，必要时在复核期内申请复核",
                    reason="责任比例直接决定赔付比例，认定书不是不可推翻",
                    expected="下调责任比例即等额下调赔偿金额",
                    materials=["事故认定书", "现场照片", "行车记录"],
                )
            )
        else:
            out.append(
                Strategy(
                    priority="P0",
                    action="归纳争点：责任比例、损失范围、证据证明力",
                    reason="交通事故案件的裁判重点集中在责任划分与损失认定",
                    expected="明确审理方向，避免双方在无关事实上来回争",
                )
            )
            out.append(
                Strategy(
                    priority="P1",
                    action="组织调解，以类案区间作为调解参照",
                    reason="同类案件的赔偿区间可作为双方预期锚点，调解结案效率更高",
                    expected="在区间内促成调解，减少上诉风险",
                )
            )

    elif cause == "消费维权":
        if role == Role.CLAIMANT:
            out.append(
                Strategy(
                    priority="P0",
                    action="先在平台投诉并向 12315 举报，再决定是否起诉",
                    reason="投诉成本低、周期短，商家在平台介入后和解概率较高",
                    expected="多数消费纠纷在投诉阶段即可退款或赔偿",
                    materials=["订单截图", "商品宣传页面", "聊天记录"],
                )
            )
        elif role == Role.DEFENDANT:
            out.append(
                Strategy(
                    priority="P0",
                    action="判断是否构成欺诈：区分夸大宣传与故意告知虚假情况",
                    reason="三倍惩罚性赔偿以欺诈为要件，仅属宣传用语夸张、不影响主要功能的，通常不认定欺诈",
                    expected="分别核对增加赔偿与退款条件；不预先限定全部赔偿范围",
                    materials=["商品详情页", "质检报告", "同类商品宣传对比"],
                )
            )
            out.append(
                Strategy(
                    priority="P1",
                    action="主动提出退货退款或换货方案并保留协商记录",
                    reason="补救与协商可推动解决争议，但不改变交易时是否存在欺诈的事实",
                    expected="形成可核对的履行及退款记录，增加赔偿是否成立仍独立审查",
                )
            )
        else:
            out.append(
                Strategy(
                    priority="P0",
                    action="审查欺诈构成要件：虚假陈述、主观故意、因果关系",
                    reason="惩罚性赔偿适用条件严格，需逐项查明",
                    expected="确定是否支持三倍赔偿",
                )
            )

    elif cause == "劳动争议":
        if role == Role.CLAIMANT:
            out.append(
                Strategy(
                    priority="P0",
                    action="先申请劳动仲裁（诉讼前置程序）",
                    reason="劳动争议必须先仲裁，直接起诉法院不会受理",
                    expected="仲裁阶段即可解决大部分争议",
                    materials=["劳动合同", "工资流水", "解除通知"],
                )
            )
        elif role == Role.DEFENDANT:
            out.append(
                Strategy(
                    priority="P0",
                    action="准备解除合法性的证据，用人单位承担举证责任",
                    reason="解除劳动合同的合法性由用人单位举证，举证不能将承担不利后果",
                    expected="举证充分可避免被认定违法解除的二倍赔偿",
                    materials=["规章制度", "考勤记录", "警告与送达凭证"],
                )
            )
        else:
            out.append(
                Strategy(
                    priority="P0",
                    action="明确举证责任分配：解除合法性由用人单位举证",
                    reason="举证责任分配直接决定审理结果",
                    expected="围绕举证责任组织庭审",
                )
            )

    if cap is not None and cap <= 10000:
        if role == Role.CLAIMANT:
            out.append(
                Strategy(
                    priority="P1",
                    action="优先协商或调解，把诉讼作为最后手段",
                    reason="标的额较小时，诉讼的时间成本和费用占比偏高",
                    expected="用更低成本拿到接近区间上限的结果",
                )
            )
        elif role == Role.DEFENDANT:
            out.append(
                Strategy(
                    priority="P1",
                    action="用诉讼成本说服对方接受一次性调解方案",
                    reason="标的额不大，对方走完诉讼的时间与费用成本可能不划算",
                    expected="以较小金额一次性了结，避免长期牵扯",
                )
            )
    return out


# --------------------------------------------------------------------- 结论摘要
def render_summary(
    profile: CaseProfile,
    assessment: FeasibilityAssessment,
    strategies: list[Strategy],
    role: Role = Role.CLAIMANT,
) -> str:
    """一段话结论，放在报告最前面，措辞随身份变化。"""

    label = {
        Role.CLAIMANT: "你的诉求",
        Role.DEFENDANT: "对方的索赔",
        Role.JUDGE: "本案标的",
    }[role]

    applies = bool((profile.extra or {}).get("responsibility_applies", True))
    basis = "按现有证据与责任比例" if applies else "按现有证据"
    ratio_note = "" if applies else "该案由不按责任比例分摊，按全额计算。"
    case_text = format_range(assessment.case_low, assessment.case_high)
    likely_text = approx_range(assessment.likely_low, assessment.likely_high)
    sufficiency_text = f"{assessment.sufficiency:.0%}"
    blocked_text = f"约 {assessment.blocked_amount:.0f} 元"

    no_basis = bool((profile.extra or {}).get("claim_has_no_basis"))
    basis_note = (profile.extra or {}).get("responsibility_basis") or (
        "责任认定显示对方不承担责任"
    )
    # 我方承担主要责任（对方只占少数）：这一档最决定性的事实是责任分摊，
    # 不是材料齐不齐——先按比例说清楚「对方只赔多少」，再谈补材料
    client_share = (profile.extra or {}).get("client_share")
    client_majority = bool((profile.extra or {}).get("client_bears_majority"))
    opponent_share = round(1.0 - client_share, 2) if client_share is not None else 1.0
    evidence_tail = (
        f"另外，材料目前还不齐（证据充分度 {sufficiency_text}，{blocked_text}缺材料支撑），"
        "补齐后金额判断会更准。"
        if assessment.provisional
        else f"材料条件计算基数约{approx(assessment.legal_cap)}；原件与适用条件仍待核，不输出个案预测。"
    )

    if no_basis:
        # 这不是「材料不齐」而是「没有责任基础」：结论必须说清楚，
        # 否则用户会以为把材料补齐就能拿到钱，白花诉讼费
        if role == Role.DEFENDANT:
            conclusion = "责任认定对你有利：对方的主张缺乏责任基础"
            numbers = (
                f"{basis_note}。对方主张 {assessment.expectation:.0f} 元，"
                "但责任不在你方，原则上无需赔付；对方若起诉，"
                "事故认定书是你最有力的抗辩。"
            )
        elif role == Role.JUDGE:
            conclusion = "责任认定清晰，可先按认定结论处理"
            numbers = (
                f"{basis_note}。标的 {assessment.expectation:.0f} 元，"
                "但被告不承担责任，原告的请求缺乏责任基础。"
            )
        else:
            conclusion = "按现有材料，对方不承担责任，你的索赔缺乏责任基础"
            numbers = (
                f"{basis_note}。这种情况下即使证据齐全，向对方索赔通常也不会得到支持——"
                "金额不是障碍，责任才是。真正值得做的是核对事故认定书本身："
                "对认定有异议的，可在收到之日起三日内向上一级公安机关交通管理部门申请复核。"
            )
    elif profile.extra.get('insurance', {}).get('status') == 'scenario':
        insurance = profile.extra['insurance']
        conclusion = '已按交强险与限额外责任分层计算条件情景'
        numbers = (f"已列入损失的交强险情景 {insurance['compulsory']:.0f} 元，限额外责任情景 {insurance['residual_liability']:.0f} 元；"
                   f"扣除同范围已付后约 {insurance['outstanding']:.0f} 元。过错比例不作用于全部损失；"
                   '未核验原件、未计入项目及合同争议仍需核对，类案统计不代表本案结果。')
    elif client_majority:
        conclusion = (f"责任认定对你不利：按描述你方过错份额为 {client_share:.0%}，赔偿路径仍需核对" if role == Role.DEFENDANT else f"先核对责任分摊：按描述你方过错份额为 {client_share:.0%}")
        numbers = (
            f"{basis_note}。总主张 {assessment.expectation:.0f} 元，已覆盖项目按当前过错参数估算{approx(assessment.legal_cap)}。"
            "过错份额不能直接等同最终赔付比例；需另核对交通主体类别、交强险与商业险及已赔付金额。"
            "当前数字仅为未分层的计算情景，不能作为总体赔偿上限。" + evidence_tail
        )
    elif (profile.extra or {}).get("unrecognized_claims") or (profile.extra or {}).get("unquantified_items"):
        pending = list(dict.fromkeys((profile.extra.get("unrecognized_claims") or []) + (profile.extra.get("unquantified_items") or [])))
        conclusion = "部分诉求尚未评估，暂不能判断整体金额是否合理"
        numbers = (
            f"总主张 {assessment.expectation:.0f} 元中，{'、'.join(pending)}尚未完成计算。"
            f"当前已覆盖项目按现有材料估算约 {assessment.legal_cap:.0f} 元；"
            "这不是整体赔付结论，未计算不等于请求已被否定。"
        )
    elif assessment.has_synthetic or assessment.low_sample:
        conclusion = ({Role.CLAIMANT: "证据还不充分，暂不判断最终赔付金额", Role.DEFENDANT: "对方举证还不充分，暂不判断最终赔付金额", Role.JUDGE: "证据不充分，暂不判断最终赔付金额"}[role] if assessment.provisional else "已完成逐项估算，类案不足以判断本案结果")
        numbers = (
            f"{label}为 {assessment.expectation:.0f} 元，已覆盖项目按现有材料估算约 {assessment.legal_cap:.0f} 元。"
            + ("当前材料不完整，不给结论性的可支持金额，该数字仅列示已计入项目。" if assessment.provisional else "该估算不是法定上限或最终裁判金额。")
            + (f"演示样本统计约 {case_text} 元，仅展示检索和统计流程。" if assessment.has_synthetic else "可靠类案样本不足。")
            + "暂不据此判断诉求偏高、合理或谈判上限。"
        )
        if assessment.provisional and role == Role.DEFENDANT:
            numbers += "你暂不需要预估赔付，先核对对方举证。"
        if assessment.calculation_pending:
            conclusion = '保险与赔偿条件未齐，当前仅列未分层责任情景'
            numbers = f"用户诉求 {assessment.expectation:.0f} 元；未分层责任参数情景约 {assessment.legal_cap:.0f} 元，不能作为最终赔付金额。材料充分度 {sufficiency_text} 不表示保险参数已核对。"
            if assessment.sufficiency < .7:
                conclusion = ('对方举证还不充分' if role == Role.DEFENDANT else '证据还不充分') + '，并且保险赔偿条件尚未核对'
                if role == Role.DEFENDANT:
                    numbers += '你暂不需要预估赔付，先核对对方举证与保险条件。'
                else:
                    numbers += '系统不给结论性的可支持金额，先补齐决定性证据和赔偿条件。'
            if assessment.pending_reason:
                conclusion = '退款与增加赔偿成立条件尚待核对'
                numbers = f"用户诉求 {assessment.expectation:.0f} 元；已列交易价款基数约 {assessment.legal_cap:.0f} 元。" + assessment.pending_reason + '。三倍/500元只作欺诈成立后的情景，不认定应退款或应加赔。'
    elif not assessment.prediction_calibrated:
        conclusion = '已列逐项材料条件计算，个案金额预测尚未校准'
        money_label = '对方主张' if role == Role.DEFENDANT else label
        numbers = (f"{money_label} {assessment.expectation:.0f} 元；已覆盖项目材料条件计算约 {assessment.legal_cap:.0f} 元。"
                   f"已检索样本 {assessment.sample_size} 件，样本金额分布约 {case_text} 元；"
                   '样本结果不能直接套入本案，也不据此判定诉求偏高、合理或谈判底线。')
        if role == Role.DEFENDANT:
            numbers += '抗辩空间需针对具体事实、证据与适用条件核对，不由金额差额直接决定。'
    elif assessment.provisional:
        # 证据闸门：证据不充分时不下结论性赔付数字，只说明「补齐后可参考多少」
        if role == Role.DEFENDANT:
            conclusion = "对方举证还不充分，现在谈赔付多少为时过早"
            numbers = (
                f"对方主张 {assessment.expectation:.0f} 元，但对方目前举证不充分"
                f"（证据充分度 {sufficiency_text}），其中{blocked_text}的主张缺少证据支撑。"
                f"在对方补齐之前，你暂不需要预估赔付（{likely_text}）；"
                f"对方补齐后可能被支持{approx(assessment.legal_cap)}，"
                f"同类案例通常判约 {case_text} 元（样本 {assessment.sample_size} 件）。"
            )
        elif role == Role.JUDGE:
            conclusion = "证据不充分，事实尚未查清，暂不宜确定裁判区间"
            numbers = (
                f"标的 {assessment.expectation:.0f} 元，证据充分度仅 {sufficiency_text}，"
                f"{blocked_text}缺少证据支撑。补齐举证后再定区间；"
                f"当前仅作参考：可支持{approx(assessment.legal_cap)}，"
                f"同类案例通常判约 {case_text} 元（样本 {assessment.sample_size} 件）。"
            )
        else:
            conclusion = "证据还不充分，先别急着算能拿多少"
            numbers = (
                f"你提出 {assessment.expectation:.0f} 元，但目前证据充分度只有 "
                f"{sufficiency_text}，{blocked_text}缺材料支撑。"
                f"在补齐之前，系统不给结论性的可支持金额；"
                f"补齐后可参考{likely_text}，同类案件在证据齐备时通常判约 {case_text} 元"
                f"（样本 {assessment.sample_size} 件）。"
            )
    elif assessment.likely_high is None:
        conclusion = "同类案例样本不足，暂时只能给出法定层面的判断"
        numbers = f"{label}为 {assessment.expectation:.0f} 元，但缺少可比案例，无法判断现实落点。"
    else:
        if role == Role.DEFENDANT:
            if assessment.expectation > assessment.likely_high:
                conclusion = "对方的主张明显偏高，你有抗辩空间"
            else:
                conclusion = "对方的主张基本在合理区间内，抗辩空间有限"
            numbers = (
                f"对方主张 {assessment.expectation:.0f} 元。{ratio_note}{basis}，"
                f"可能被支持的{approx(assessment.legal_cap)}；同类案例通常判约 {case_text} 元"
                f"（中位数 {assessment.case_median:.0f} 元，样本 {assessment.sample_size} 件），"
                f"你的合理赔付预期{likely_text}。"
            )
        elif role == Role.JUDGE:
            conclusion = "本案事实与证据的争点已经比较清楚"
            numbers = (
                f"标的 {assessment.expectation:.0f} 元，按现有证据可支持"
                f"{approx(assessment.legal_cap)}；"
                f"同类案例通常判约 {case_text} 元（中位数 {assessment.case_median:.0f} 元，"
                f"样本 {assessment.sample_size} 件），合理裁判区间{likely_text}。"
            )
        else:
            if assessment.expectation_supported:
                conclusion = "你的诉求在合理范围内"
            else:
                conclusion = "你的诉求偏高"
            if assessment.legal_cap <= 0:
                numbers = (
                    f"你提出 {assessment.expectation:.0f} 元，但目前每一项都没有材料支撑，"
                    f"按证据规则可支持金额约为 0 元；同类案件在证据齐备时通常判约 {case_text} 元"
                    f"（中位数 {assessment.case_median:.0f} 元，样本 {assessment.sample_size} 件），"
                    "也就是说差距出在材料，不在诉求本身。"
                )
            else:
                numbers = (
                    f"你提出 {assessment.expectation:.0f} 元，按现有证据可支持"
                    f"{approx(assessment.legal_cap)}；"
                    f"同类案件在证据齐备时通常判约 {case_text} 元（中位数 {assessment.case_median:.0f} 元，"
                    f"样本 {assessment.sample_size} 件），{basis}的限制下，"
                    f"最可能落点{likely_text}。"
                )

    gap_lines = []
    for reason in assessment.gap_reasons:
        gap_lines.append(reason)
    if no_basis:
        # 责任基础问题盖过一切证据问题，别再把「缺材料」列成主要问题
        gap = {
            Role.DEFENDANT: "主要问题在于：责任认定对你有利，争点已经不在责任，而在对方的举证能否成立。",
            Role.JUDGE: "主要问题在于：责任认定显示被告不承担责任，原告请求缺乏责任基础。",
        }.get(role, "主要问题在于：责任认定对你不利，这是责任基础问题，不是补材料能解决的。")
    elif client_majority and role != Role.JUDGE:
        # 责任分摊要排在材料问题前面：它决定了上限，材料只决定能贴近上限多少
        head = f"责任分摊：{basis_note}。"
        rest = ("主要问题在于：" + "；".join(gap_lines) + "。") if gap_lines else ""
        gap = head + rest
    else:
        gap = ("主要问题在于：" + "；".join(gap_lines) + "。") if gap_lines else ""

    top = strategies[0].action if strategies else "先补齐关键证据"

    extra_lines: list[str] = []
    # 责任分摊对主张方有利时（对方担一半及以上）也要说一句，
    # 否则「材料不齐」会把「责任这一关已经过了」盖过去
    ratio_value = profile.responsibility_ratio or 0.0
    layered = profile.extra.get('insurance', {}).get('status') == 'scenario'
    if applies and role == Role.CLAIMANT and ratio_value >= 0.5 and not layered:
        if ratio_value >= 1.0:
            extra_lines.append(
                "按你描述的责任口径，被告承担全部责任；原件、适用条件及保险赔付顺序仍需核对。"
            )
        elif ratio_value > 0.5:
            extra_lines.append(
                f"责任认定对你有利：按描述对方过错份额 {ratio_value:.0%}，该参数不是总体赔付比例。"
            )
            # 系统按「主要责任 = 70%」取单一值，而实务中主要责任对应的是一个区间
            # （通常 70%–80%）。不写清楚，读者会以为系统在断言 70% 就是唯一答案。
            if 0.6 <= ratio_value <= 0.8:
                extra_lines.append(
                    f"　　口径说明：本报告按 {ratio_value:.0%} 计算；"
                    "未提供明确比例时，该数字仅为规则估算，不代表固定裁判比例，需按材料复核。"
                )
        else:
            extra_lines.append(
                "责任分摊：按描述双方同等过错；需先核对保险赔付顺序及限额外赔偿责任。"
            )
    # 类案口径必须写在结论里：区间来自哪个地区、有没有演示数据，不能藏在附录
    if assessment.sample_size:
        extra_lines.append("类案口径：" + assessment.sample_note + "。")
    if assessment.has_synthetic:
        extra_lines.append(
            "注意：本次类案区间包含演示数据，仅用于演示检索与计算流程，"
            "不是真实裁判结果，不作为法律依据。"
        )
    if assessment.cross_region_sample_size and assessment.region:
        extra_lines.append(
            f"其中 {assessment.cross_region_sample_size} 件来自其他省份，"
            "各地裁判尺度存在差异，跨省区间只能作弱参照。"
        )
    # 金额口径：赔偿金额本身不确定，结论里的数字一律按约数呈现
    extra_lines.append(
        "金额口径：逐项材料条件计算与类案样本分布分别列示；当前不提供经校准的个案预测，"
        "实际以证据和裁判认定为准。"
    )
    if profile.cause == "交通事故人身损害赔偿":
        extra_lines.append('计算范围：已按用户确认的保险参数分层；原件和未计入项目另核。' if layered else '计算范围：未补齐保险参数，过错比例折算仅为未分层情景，不等于最终赔付比例或总体赔偿上限。')
    cap_if_full = potential_cap(profile) * profile.responsibility_ratio
    if cap_if_full > assessment.legal_cap + 1 and not layered:
        extra_lines.append(
            f"条件估算：若未计入项目的事实、金额及责任条件均获确认，按当前输入可重新估算约 {cap_if_full:.0f} 元；"
            f"按你目前手上有的材料，可支持约 {assessment.legal_cap:.0f} 元。"
        )
    waived = (profile.extra or {}).get("waived_evidence") or []
    if (profile.extra or {}).get("waive_all"):
        extra_lines.append(
            "你已说明这些材料暂时拿不出来，下面按现有材料给结论："
            "未计入的项目不是放弃主张，而是目前证据不支持；"
            "日后补齐材料可以重新评估。"
        )
    if waived:
        extra_lines.append(
            "你已说明这些材料暂时拿不出来：" + "、".join(waived)
            + "。相关金额按保守口径计算，后续取得材料可以重新算。"
        )

    profile.extra['summary_fields'] = {'headline':conclusion, 'numbers':numbers,
                                      'risk':gap, 'action':top, 'notes':extra_lines}
    return "\n".join(
        [line for line in [
            f"一句话结论：{conclusion}。",
            numbers,
            gap,
            *extra_lines,
            f"建议的第一步：{top}。",
            "本结论基于你提供的描述与材料，属于参考性质，重大金额或时效临近请咨询执业律师。",
        ] if line]
    )
