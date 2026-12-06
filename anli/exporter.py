"""交付物导出：把一次任务的全部产出打包成可打印、可发送的报告。

支持两种出口：
- Markdown（开发者/归档）；
- Word .docx（普通用户，见 docx_export.py，纯标准库生成）。

两种出口共用同一个「文档模型」，保证内容一致（单一事实来源）。
服务重启后 TASKS 内存记录会丢，此时用检查点里的「前端视图」重建模型，
导出接口不会因为重启而 404。
"""

from __future__ import annotations

import re
from datetime import date

from .item_assessment import STATUS_LABEL
from .models import FeasibilityAssessment, Role, TaskRecord

ROLE_LABEL = {
    Role.CLAIMANT: "主张方（原告）视角",
    Role.DEFENDANT: "抗辩方（被告）视角",
    Role.JUDGE: "法官（中立）视角",
}

NUMERALS = ["一", "二", "三", "四", "五", "六", "七", "八", "九", "十", "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八", "十九", "二十"]

BOUNDARY = (
    "本报告由「案理」智能体自动生成，仅供学习与参考，不构成法律意见，不替代执业律师。"
    "金额由确定性规则逐项计算，可复现、可审计。"
)

FOOTER = [
    "落款：案理数字法律团队",
    f"出具日期：{date.today().isoformat()}",
    "数据说明：类案区间标注真实性与样本量（🟢 实证 / 🟡 演示 / 🔴 无样本）；引用核验不通过的法条与案号已自动剔除。",
]


def _body(body: str) -> str:
    """Markdown 里单个换行不渲染成换行，行尾补两个空格才是硬换行。"""

    return "\n".join(line + "  " for line in body.rstrip().split("\n"))


def _tier_label(tier: str) -> str:
    return {
        "real": "🟢 实证类案（人工核验）",
        "mixed": "🟡 混合样本（含演示数据）",
        "demo": "🟡 演示数据（虚构）",
        "none": "🔴 无类案样本",
    }.get(tier, "未标注")


def _tier_label_for(assessment, tier: str) -> str:
    """量级闸门拒答时，把数据等级说清楚：有样本但不可用 ≠ 一个样本都没有。"""

    if assessment is not None and getattr(assessment, "magnitude_mismatch", False):
        return "🔴 无可用类案样本（现有样本与本案损失量级不匹配）"
    return _tier_label(tier)


def _redact_text_field(text: str) -> tuple[str, int]:
    """对会随导出件扩散的原文做脱敏，返回 (脱敏后, 命中处数)。"""
    from .redact import redact_with_counts

    if not text:
        return text, 0
    cleaned, counts = redact_with_counts(text)
    return cleaned, sum(counts.values())


def _processing_note(record: TaskRecord, assessment, intake: str, llm_calls: int) -> str:
    """固定页眉：语料来源 / 类案来源 / 可复算声明 / 地区口径 / 欢迎挑错。

    抄自 12348 中国法律服务网 AI 站的一线做法——它把
    「计算过程的在线查看，让用户知晓每一个数据的来源」写成了产品卖点。
    那一行的诚实版就是：把来源写出来，并且欢迎你逐条挑错。
    """

    profile = record.profile
    extra = getattr(profile, "extra", {}) or {}
    sample = int(getattr(assessment, "sample_size", 0) or 0)
    synthetic = int(getattr(assessment, "synthetic_sample_size", 0) or 0)
    lines = [
        "· 依据范围：使用内置法条与案例缓存，条文内容和有效性以官方最新版本为准（flk.npc.gov.cn）；模型观点不等于已核验依据。",
        "· 金额由规则引擎按现有材料计算，可按「金额计算说明」逐项复算；类案包含演示数据时单独标注。",
    ]
    if profile.region:
        lines.append(
            f"· 地区口径：{profile.region}（赔偿标准按年度与地区查表，具体依据见「金额计算说明」）"
        )
    if extra.get("unrecognized_claims"):
        lines.append(
            "· 覆盖范围：你提到但本系统没有计算规则的项目，已在「你提到但本次未纳入计算的项目」一节逐项列出"
        )
    lines.append(
        "· 欢迎挑错：若发现任何法条、金额或表述有误，请直接指出——"
        "发现问题后会补充回归验证。"
    )
    return "\n".join(lines)


def export_model_from_record(record: TaskRecord, task_id: str) -> dict:
    """从完整任务记录构建文档模型。"""

    intake = record.extra.get("intake_source", "rules")
    llm_calls = record.extra.get("llm_calls", 0)
    assessment = record.assessment
    tier = getattr(assessment, "case_tier", "") if assessment else ""
    if not tier and assessment is not None:
        # 主干评估模型没有 case_tier 字段：按样本构成推导，避免导出显示「未标注」
        sample = int(getattr(assessment, "sample_size", 0) or 0)
        synthetic = int(getattr(assessment, "synthetic_sample_size", 0) or 0)
        if sample == 0:
            tier = "none"
        elif synthetic >= sample:
            tier = "demo"
        elif synthetic > 0:
            tier = "mixed"
        else:
            tier = "real"
    # 导出件是要被打印、转发、交给律师的——它的扩散面比界面大得多。
    # 因此凡是会带出原始案情片段的字段（§七「你的原话」等），**默认脱敏**。
    # 「可审计」要的是金额与法条可回溯，不是当事人的身份证号可回溯。
    sections: list[tuple[str, str]] = []
    pii_hits = 0
    for title, body in ((a.title, a.body) for a in record.artifacts):
        cleaned, hits = _redact_text_field(body)
        pii_hits += hits
        sections.append((_redact_text_field(title)[0], cleaned))

    note = _processing_note(record, assessment, intake, llm_calls)
    if pii_hits:
        note += (
            f"\n· 隐私处理：本份导出件在 {pii_hits} 处对原文中的个人敏感信息做了打码"
            "（身份证/手机/银行卡/证件号/住址/疑似姓名），其余原话与结论保持原样。"
        )

    return {
        "title": "案理 · 法律分析报告",
        "meta": [
            ("报告编号", task_id),
            ("生成日期", date.today().isoformat()),
            ("分析视角", ROLE_LABEL.get(record.role, record.role.value)),
            (
                "案情理解方式",
                f"{'大模型抽取 + 规则校验' if intake == 'llm' else '规则引擎'}（模型参与 {llm_calls} 次）",
            ),
            ("类案数据等级", _tier_label_for(assessment, tier)),
        ],
        # 「本案处理说明」固定页眉：来源 / 时效 / 可复算 / 欢迎挑错。
        # 12348 官方把「知晓每一个数据的来源」当成卖点；这一行把它做实。
        "provenance": note,
        "sections": sections,
        "footer": list(FOOTER),
        "boundary": BOUNDARY,
    }


_SECTION_SPLIT = re.compile(r"^=====\s*(.+?)\s*=====$", re.M)


def report_sections(record: TaskRecord) -> list[dict]:
    """Chapter identity comes from artifact kind/order, never from its body."""
    counters = {}
    rows = []
    for artifact in record.artifacts:
        kind = re.sub(r'[^a-zA-Z0-9_-]', '_', artifact.kind) or 'section'
        counters[kind] = counters.get(kind, 0) + 1
        rows.append({'id':kind+'-'+str(counters[kind]), 'kind':artifact.kind,
                     'title':_redact_text_field(artifact.title)[0], 'body':_redact_text_field(artifact.body)[0]})
    return rows


def export_model_from_view(view: dict, task_id: str) -> dict:
    """从检查点保存的前端视图重建文档模型（服务重启后的导出路径）。"""

    role_value = str(view.get("role") or "claimant")
    role = next((item for item in Role if item.value == role_value), Role.CLAIMANT)
    assessment = view.get("assessment") or {}
    report = str(view.get("report") or "")
    sections: list[tuple[str, str]] = []
    structured = view.get('report_sections')
    parts = [] if isinstance(structured, list) else _SECTION_SPLIT.split(report)
    if isinstance(structured, list):
        sections = [(_redact_text_field(row['title'])[0], _redact_text_field(row['body'])[0])
                    for row in structured if isinstance(row, dict) and isinstance(row.get('title'), str) and isinstance(row.get('body'), str)]
    # split 结果：[前言, 标题1, 正文1, 标题2, 正文2, ...]
    for index in range(1, len(parts) - 1, 2):
        sections.append((_redact_text_field(parts[index].strip())[0],
                         _redact_text_field(parts[index + 1].strip())[0]))
    return {
        "title": "案理 · 法律分析报告",
        "meta": [
            ("报告编号", task_id),
            ("生成日期", date.today().isoformat()),
            ("分析视角", ROLE_LABEL.get(role, role_value)),
            ("来源", "服务重启后自检查点恢复"),
            ("类案数据等级", _tier_label(str(assessment.get("case_tier") or ""))),
        ],
        "sections": sections,
        "footer": list(FOOTER),
        "boundary": BOUNDARY,
    }


def render_markdown(model: dict) -> str:
    lines: list[str] = [f"# {model['title']}", "", "| 项目 | 内容 |", "| --- | --- |"]
    lines += [f"| {key} | {value} |" for key, value in model["meta"]]
    if model.get("provenance"):
        lines += [
            "",
            "## 本案处理说明",
            "",
            "> 这一节说明这份报告的**数据从哪来、怎么算的、哪里可能不准**。"
            "下面每一个数字都可以顺着它指出的出处去核对。",
            "",
            model["provenance"],
        ]
    lines += ["", f"> **边界声明**：{BOUNDARY}", "", "---", ""]
    for index, (title, body) in enumerate(model["sections"]):
        number = NUMERALS[index] if index < len(NUMERALS) else str(index + 1)
        lines += [f"## {number}、{title}", "", _body(body), ""]
    lines += ["---", ""]
    for line in model["footer"]:
        if "：" in line:
            label, _, rest = line.partition("：")
            lines.append(f"**{label}**：{rest}  ")
        else:
            lines.append(f"{line}  ")
    return "\n".join(lines) + "\n"


def build_markdown_export(record: TaskRecord, task_id: str, report_text: str = "") -> str:
    """兼容入口：从任务记录导出 Markdown。"""

    return render_markdown(export_model_from_record(record, task_id))


def build_docx_export(record: TaskRecord | None, task_id: str) -> bytes:
    """兼容入口：从任务记录导出 Word（渲染统一走 docx_export.build_docx）。"""

    from .docx_export import build_docx

    return build_docx(export_model_from_record(record, task_id))


# ---------------------------------------------------------------------- 章节序号
# 交付物已经超过 12 份（含质证争点清单与模拟判决书），序号表要够长，
# 否则第 13 份之后会退化成「13、」这种阿拉伯数字，跟前面的「十二、」不统一。
CN_NUMERALS = [
    "一", "二", "三", "四", "五", "六", "七", "八", "九", "十",
    "十一", "十二", "十三", "十四", "十五", "十六", "十七", "十八", "十九", "二十",
]


def section_number(index: int) -> str:
    """第 index 份交付物的章节序号（0 起）。"""

    return CN_NUMERALS[index] if index < len(CN_NUMERALS) else str(index + 1)


# ---------------------------------------------------------------------- 金额认定表（CSV）
CSV_HEADER = [
    "序号", "赔偿项目", "主张金额(元)", "材料计算状态", "待核计算基数(元)",
    "认定依据", "法定标准", "缺失参数", "提示",
]


def _finding_rows(source) -> list[dict]:
    """把逐项认定结果统一成字典行：任务记录与检查点视图都可用。"""

    raw = (
        list(getattr(getattr(source, "profile", None), "item_findings", None) or [])
        if not isinstance(source, dict)
        else list(source.get("item_findings") or [])
    )
    rows: list[dict] = []
    for item in raw:
        if isinstance(item, dict):
            rows.append(item)
        else:
            rows.append(
                {
                    "item": item.item,
                    "claimed": item.claimed,
                    "status": item.status,
                    "counted": item.counted,
                    "basis": item.basis,
                    "standard": item.standard,
                    "missing_params": item.missing_params,
                    "note": item.note,
                }
            )
    return rows


def build_csv_export(source, task_id: str) -> str:
    """金额认定表：逐项列出「主张多少 / 认定成什么状态 / 认定多少钱 / 什么依据」。

    source 可以是任务记录，也可以是检查点里保存的前端视图（服务重启后的导出路径）。
    表格以「能被 Excel 直接打开并筛选」为准：表头与数据行在前，
    免责与口径说明放在末尾的说明行，不打断表头。
    调用方需按 UTF-8 BOM 写出，否则中文表头在 Excel 里会乱码。
    """

    import csv
    import io

    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(CSV_HEADER)

    for index, row in enumerate(_finding_rows(source), start=1):
        status = str(row.get("status", ""))
        writer.writerow(
            [
                index,
                row.get("item", ""),
                f"{float(row.get('claimed') or 0):.0f}",
                STATUS_LABEL.get(status, status),
                f"{float(row.get('counted') or 0):.0f}" if status == "supported" else "",
                row.get("basis", ""),
                row.get("standard", ""),
                "、".join(row.get("missing_params") or []),
                row.get("note", ""),
            ]
        )

    assessment = (source.get("assessment") if isinstance(source, dict) else None) or getattr(
        source, "assessment", None
    )
    if isinstance(assessment, dict):
        # 视图里是 asdict 的结果：重建成对象才能用到 sample_note 这类派生字段
        assessment = FeasibilityAssessment(**assessment)
    writer.writerow([])
    writer.writerow(["报告编号", task_id])
    writer.writerow(["生成日期", date.today().isoformat()])
    if assessment is not None:
        writer.writerow(["材料条件计算情景(约,元)", f"{assessment.legal_cap:.0f}"])
        if assessment.case_low is not None:
            writer.writerow(
                ["类案区间(约,元)", f"{assessment.case_low:.0f} - {assessment.case_high:.0f}"]
            )
        else:
            writer.writerow(["类案区间(约,元)", "暂不提供"])
        writer.writerow(["样本量(件)", assessment.sample_size])
        writer.writerow(["样本构成", assessment.sample_note])
        writer.writerow(
            [
                "结论状态",
                "证据不充分（待补证，本次不给结论性数字）"
                if assessment.provisional
                else "仅列材料条件计算，成立条件仍待核",
            ]
        )
    writer.writerow(
        [
            "说明",
            "金额由确定性规则逐项计算，不因证据不足而给主张金额打折；表中金额为按现有材料估算的约数。"
            "本表仅供学习与参考，不构成法律意见，使用前请人工复核。",
        ]
    )
    return _redact_text_field(buffer.getvalue())[0]
