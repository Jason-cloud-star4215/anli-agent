"""编排层：Lead Agent。

负责拆阶段、分派角色、控制预算、汇总结果，不亲自完成检索细节。
对应 BACKEND_STRUCTURE.md 第 2 节与第 5 节。
"""

from __future__ import annotations

import re
import hashlib
import os
from dataclasses import asdict
from datetime import date

from .agents import (
    ACTION_LABEL,
    AGENT_FACTORY,
    AgentContext,
    AdvocacyAgent,
)
from .cost import summarize as summarize_cost
from .events import Event, EventBus
from .exporter import section_number
from .planner import (
    PlanningDecision,
    decision_line,
    plan_research,
    rank_actions,
    render_actions,
    should_continue,
)
from .evidence_chain import (
    build_evidence_requests,
    evidence_sufficiency,
    render_requests,
)
from .item_assessment import STATUS_LABEL
from .intake import review_responsibility
from .reasoning import audit_profile, build_issues, render_issues
from .insurance import render as render_insurance
from .feasibility import build_assessment, MIN_SUFFICIENCY, MAX_BLOCKED_SHARE
from .cross_exam import build_challenges, render_challenges
from .judgment import render_judgment
from .documents import render_document
from .real_cases import MIN_REAL_SAMPLE
from .published_cases import (
    PublishedCaseStore,
    case_from_dict,
    render_reference_lines,
)
from .standards import PARAM_TO_KEY, StandardsStore
from .models import (
    Artifact,
    CaseProfile,
    CriticFinding,
    Role,
    Severity,
    TaskRecord,
    TaskState,
)
from .state import Budget, StateStore, transition
from .stores import CaseStore, CitationVerifier, LawStore
from .scope import (
    HUMAN_CHANNELS,
    detect_out_of_scope,
    human_review_artifact,
    human_review_reasons,
)
from .strategy import approx_range, build_strategies, format_range, render_summary
from .tools import ToolCall, ToolRouter
from .tools_builtin import build_default_registry
from .citation_scan import (
    GRADE_AUTHORITATIVE,
    GRADE_MISMATCH,
    GRADE_NOT_IN_LIB,
    scan_text,
    summarize as summarize_scanned,
)

# 转人工时先给「事实与数字」，行动方案与文书草稿要等用户确认风险之后再给
def _human_release_checklist(profile) -> list[str]:
    """转人工时写清楚「补什么才能继续」。

    没有这张清单，转人工在用户眼里就等于「功能坏了」。
    借鉴 12348 的兜底分流：拒绝是分流，不是赶客。
    """

    items: list[str] = []
    missing = [item for item in (profile.missing_evidence or []) if item]
    if missing:
        items.append("补齐以下证据材料后，可重新分析：" + "、".join(missing[:6]))
    for name, info in (profile.blocked_items or {}).items():
        gap = "、".join(info.get("missing") or [])
        if gap:
            items.append(f"{name}缺：{gap}")
    if not profile.region:
        items.append("补充事故发生地（赔偿标准按省份与年度查表，缺地区无法确定标准）")
    if not items:
        items.append("本页风险提示需人工确认；确认后可在页面继续查看完整方案")
    return items

# 转人工时先给「事实与数字」，行动方案与文书草稿要等用户确认风险之后再给

def _render_evidence_split(profile) -> str:
    """把「实际持有」与「只是口头提过」分开写。

    available_evidence 是两者并集——用户说「护理费票据还没找到」也算「提到过」。
    直接写成「已提交材料」会把用户没交的东西报成已交，用户照着单子去买票、
    或者据此以为不用再去补，是实打实的误导。
    """

    extra = profile.extra or {}
    held = list(extra.get("held_evidence") or [])
    if not held:
        # 兜底：旧结构没有这两个字段时，退回原口径，但标注为「已提及」
        names = "、".join(profile.available_evidence) or "无"
        return f"已提及材料（未区分是否实际持有）：{names}"

    mentioned = [
        name
        for name in (extra.get("mentioned_evidence") or [])
        if name not in held
    ]
    lines = [f"实际持有：{'、'.join(held) or '无'}"]
    if mentioned:
        lines.append(f"仅口头提及、尚未拿到：{'、'.join(mentioned)}")
    return "；".join(lines)

SAFE_ARTIFACT_KINDS = {
    # 「你提到但本次未纳入计算的项目」也必须给：暂停交付时最需要告知。
    "unrecognized",
    "summary",
    "feasibility",
    "evidence",
    "evidence_request",
    "research",
    "calculation",
}


def sample_tier_line(assessment) -> str:
    """数据等级与升级路径：区间不是实证样本时，必须说清怎么才能变成实证。

    这是「例子太少」这个问题的诚实答案——不编样本，而是把升级路径摆到用户面前：
    同一案由录满 MIN_REAL_SAMPLE 条人工核验的真实判决，区间会自动切换。
    """

    real = max(0, assessment.sample_size - assessment.synthetic_sample_size)
    if real >= MIN_REAL_SAMPLE:
        return f"数据等级：实证样本 {real} 件（人工核验，驱动本次区间）"
    return (
        f"数据等级：实证样本 {real} 件（不足 {MIN_REAL_SAMPLE} 件），本次区间由演示/官方案例兜底；"
        f"升级路径：按《实证案例录入指南.md》录入同一案由的真实判决 {MIN_REAL_SAMPLE} 条"
        "（python tools/cases_cli.py import --file draft.json → 对照判决书原文核对 → "
        "把 verification 改为 human_verified），本区间会自动改用实证样本。"
    )


class Orchestrator:
    def __init__(
        self,
        law_store: LawStore,
        case_store: CaseStore,
        state_store: StateStore | None = None,
        bus: EventBus | None = None,
        llm=None,
        law_checker=None,
        llm_configured: bool | None = None,
        standards_store: StandardsStore | None = None,
        published_store: PublishedCaseStore | None = None,
    ) -> None:
        self.law_store = law_store
        self.case_store = case_store
        self.standards = standards_store or StandardsStore()
        self.published = published_store
        self.registry = build_default_registry(
            law_store, case_store, law_checker, published_store
        )
        self.router = ToolRouter(self.registry)
        self.verifier = CitationVerifier(law_store, case_store)
        self.state_store = state_store or StateStore()
        self.bus = bus or EventBus()
        self.budget = Budget()
        self.llm = llm
        # 「配了密钥但这次选择不调用」和「压根没配密钥」是两回事，不能都算掉线
        self.llm_configured = (
            (llm is not None) if llm_configured is None else bool(llm_configured)
        )

    def run(
        self,
        task_id: str,
        role: Role,
        profile: CaseProfile,
        expectation: float,
        approved: bool = False,
    ) -> TaskRecord:
        record = TaskRecord(task_id=task_id, role=role, state=TaskState.RECEIVED)
        record.extra["approved"] = approved
        # 同一个实例可以连续跑多个任务：先清零已用轮次，但保留上限设置
        self.budget.reset()
        self.bus.emit("task_created", task_id, {"role": role.value})

        try:
            record.profile = profile
            if not profile.summary.strip():
                self._stage(record, TaskState.CLARIFYING)
                self._stage(record, TaskState.NEEDS_INFO)
                self._snapshot_llm_usage(record)
                self._emit_llm_state_on_stop(task_id, "没有收到案情描述")
                return record

            self._stage(record, TaskState.CLARIFYING)
            self._stage(record, TaskState.CLASSIFIED)

            # 红线：刑事、行政案件不出分析结论，直接停下并给求助渠道（确认也不能继续）
            scope = detect_out_of_scope(profile.description or profile.summary)
            if scope is not None:
                scope.legal_refs = self._out_of_scope_refs(scope)
                body = scope.render()
                self._snapshot_llm_usage(record)
                self._emit_llm_state_on_stop(task_id, "判定超出覆盖范围")
                record.extra["out_of_scope"] = {
                    "kind": scope.kind,
                    "matched": scope.matched,
                    "channels": scope.channels,
                    "legal_refs": scope.legal_refs,
                }
                record.extra["summary"] = body
                record.artifacts = [
                    Artifact(kind="out_of_scope", title=scope.title, body=body)
                ]
                self.bus.emit(
                    "artifact_ready", task_id, {"kind": "out_of_scope"}
                )
                self._stage(record, TaskState.NEEDS_HUMAN)
                self.bus.emit(
                    "task_completed", task_id, {"artifacts": len(record.artifacts)}
                )
                return record

            cause_review = profile.extra.get('cause_review') or {}
            if cause_review.get('status') == 'needs_confirmation':
                message = cause_review['basis'] + '\n\n' + '\n'.join(
                    '· ' + c['cause'] + '（匹配线索：' + '、'.join(c['keywords']) + '）'
                    for c in cause_review.get('candidates', []))
                record.extra['summary'] = message
                record.artifacts = [Artifact(kind='need_info', title='先确认纠纷类型', body=message)]
                self._stage(record, TaskState.NEEDS_INFO)
                self._snapshot_llm_usage(record)
                self._emit_llm_state_on_stop(task_id, '纠纷类型需要确认')
                self.bus.emit('task_completed', task_id, {'artifacts':len(record.artifacts)})
                return record

            # 认不出案由或算不出金额时，不硬跑，直接要求补充信息
            if profile.cause == "一般民事纠纷" and not profile.claim_items:
                message = (
                    "还无法判断你的纠纷类型和损失金额。请补充：\n"
                    "1. 事情经过（时间、对方是谁、发生了什么）；\n"
                    "2. 你的损失金额和你希望的结果；\n"
                    "3. 手上已有哪些材料（合同、票据、聊天记录、认定书等）。"
                )
                record.extra["summary"] = message
                record.artifacts = [
                    Artifact(kind="need_info", title="需要补充信息", body=message)
                ]
                self._stage(record, TaskState.NEEDS_INFO)
                self._snapshot_llm_usage(record)
                self._emit_llm_state_on_stop(task_id, "案情信息不足")
                self.bus.emit(
                    "task_completed", task_id, {"artifacts": len(record.artifacts)}
                )
                return record

            audit_profile(profile)
            conflicts = profile.extra.get("amount_conflicts") or {}
            if conflicts:
                message = "同一项目出现多个金额，先确认金额口径，暂不生成赔付结论。\n\n"
                message += "\n".join(f"· {name}：" + " / ".join(f"{v:g} 元" for v in values) for name, values in conflicts.items())
                message += "\n\n请区分单张票据、合计、已赔付与本次主张；可修改案情，或以【金额澄清】写明每个项目本次采用的金额。"
                record.extra["summary"] = message
                record.artifacts = [Artifact(kind="need_info", title="先确认金额事实", body=message)]
                self._stage(record, TaskState.NEEDS_INFO)
                self._snapshot_llm_usage(record)
                self._emit_llm_state_on_stop(task_id, "金额口径需要确认")
                self.bus.emit("task_completed", task_id, {"artifacts": 1})
                return record

            # 只有「一项金额都没写出来」才回去要金额（例如模板只填了下划线没填数字）。
            # 金额写了但缺证据的，属于证据链问题，交给后面的补证清单，不能退回要金额。
            quantified = [
                item for item in (profile.item_findings or []) if item.claimed > 0
            ]
            if not quantified:
                pending = profile.extra.get("unquantified_items") or []
                lines = ["还没有识别到任何具体的损失金额，现在无法计算，先补充这几项："]
                if pending:
                    lines += [f"· {name}：填上具体金额" for name in pending]
                else:
                    lines.append("· 各项损失的具体金额（例如：医疗费 3200 元）")
                lines += [
                    "",
                    "金额写清楚之后，系统才能逐项判断能不能支持、按什么标准计算。",
                ]
                message = "\n".join(lines)
                record.extra["summary"] = message
                record.artifacts = [
                    Artifact(kind="need_info", title="需要补充信息", body=message)
                ]
                self._stage(record, TaskState.NEEDS_INFO)
                self._snapshot_llm_usage(record)
                self._emit_llm_state_on_stop(task_id, "还没有识别到具体金额")
                self.bus.emit(
                    "task_completed", task_id, {"artifacts": len(record.artifacts)}
                )
                return record

            review = review_responsibility(profile.description or profile.summary, profile.cause, role)
            if profile.extra.get('responsibility_conflicts'):
                review = profile.extra['responsibility_review']
            insurance = profile.extra.get('insurance', {})
            if profile.cause == "交通事故人身损害赔偿" and review["ratio"] == 0 and insurance.get('status') != 'scenario':
                review = dict(review, status="insurance_pending", basis="描述中的零过错不能直接推定零赔偿；保险赔付路径和交通主体类别尚待核对", questions=insurance.get('questions') or ['请核对保险参数与交通主体。'])
            profile.extra["responsibility_review"] = review
            if profile.cause == "交通事故人身损害赔偿" and review["status"] in ("unknown", "unclear", "conflict", "complex", "insurance_pending"):
                message = ("先核对保险与交通主体，暂不判断赔付金额。" if review["status"] == "insurance_pending" else "责任尚待确认，暂不计算赔付金额。") + "\n\n" + review["basis"]
                if review["snippets"]:
                    message += "\n\n需要核对的原话：\n" + "\n".join("· " + s for s in review["snippets"])
                message += "\n\n" + "\n".join(review["questions"])
                record.extra["summary"] = message
                record.artifacts = [Artifact(kind="need_info", title="先确认责任事实", body=message)]
                self._stage(record, TaskState.NEEDS_INFO)
                self._snapshot_llm_usage(record)
                self._emit_llm_state_on_stop(task_id, "责任事实需要确认")
                self.bus.emit("task_completed", task_id, {"artifacts": len(record.artifacts)})
                return record

            # 检索词由模型参与规划：越界词丢弃、规则词兜底，决策推给前端并留痕
            research_decision = plan_research(profile, llm=self.llm)
            self._record_decision(record, task_id, research_decision)

            self._stage(record, TaskState.RESEARCHING)
            research = self._run_research(
                record, research_keywords=research_decision.payload.get("keywords")
            )
            # 引用核验只做一次：同一批核验结果既供挑刺审查判断，也直接进交付物
            record.citations = self._verify_all(research.citations, task_id)
            record.extra['issues'] = build_issues(profile, record.citations, self.law_store)
            from .external_sources import ExternalSources
            from .paths import user_root
            external = ExternalSources(user_root())
            record.extra['external_results'] = external.search(profile.cause+' '+' '.join(profile.disputed_points[:2])) if os.environ.get('ANLI_DISABLE_WEB') != '1' else []
            # 官方库核对结果留档：红队审查与交付物都要用
            law_sources = research.payload.get("law_sources") or []
            record.extra["law_sources"] = [asdict(item) for item in law_sources]
            official_cases = research.payload.get("official_cases") or []
            record.extra["official_cases"] = [asdict(item) for item in official_cases]
            published_cases = research.payload.get("published_cases") or []
            record.extra["published_cases"] = [asdict(item) for item in published_cases]

            legal_cap = float(sum(profile.claim_items.values()))
            blocked = dict(profile.blocked_items)
            context = AgentContext(
                task_id=task_id,
                profile=profile,
                legal_cap=legal_cap,
                expectation=expectation,
            )
            context.extra["blocked"] = blocked
            context.extra['issues'] = record.extra['issues']

            self._stage(record, TaskState.DEBATING)
            debate = self._run_debate(context)
            record.agent_results.extend(debate)
            from .issue_debate import reconcile
            record.extra['issue_debate'] = reconcile(record.extra['issues'], debate)
            context.extra['opponent_arguments'] = {r.agent: {'summary':r.summary, 'bullets':r.bullets, 'issue_positions':r.payload.get('issue_positions', [])} for r in debate}

            self._stage(record, TaskState.CRITIQUING)
            cases = list(research.payload.get("cases", [])) or self.case_store.search_similar(
                case_type=profile.cause,
                evidence=profile.available_evidence,
                region=profile.region,
            )
            # 实证充足（同案由人工核验 ≥3 件）时，区间只用实证案例，演示样本不掺入；
            # 不足时保留演示样本并强制标注 🟡，绝不冒充真实判例
            empirical_cases = [c for c in cases if not c.synthetic and c.total_amount > 0]
            if len(empirical_cases) >= 3:
                cases = empirical_cases
            findings, redteam = self._run_critique(
                context, record, cases, legal_cap
            )
            for extra in redteam.payload.get("extra_findings") or []:
                if all(extra.detail != item.detail for item in findings):
                    findings.append(extra)
            record.agent_results.append(redteam)

            # 多轮对抗：只要还有未解决的中/高严重度问题，就再走一轮
            # 「修订方案 → 对方针对修订再反驳 → 再次复核」，直到没有未解决问题或到轮次上限
            revisions: list[dict] = []
            round_no = 1
            while round_no < self.budget.max_critic_rounds:
                # 是否再走一轮也交给规划决策：模型判断剩余问题是否影响结论，
                # 但「没有问题就不继续」「到上限就停」「高危未解决不接受提前结束」是规则说了算
                round_decision = should_continue(
                    findings, round_no, self.budget.max_critic_rounds, llm=self.llm
                )
                self._record_decision(record, task_id, round_decision)
                if not round_decision.payload.get("continue"):
                    break
                open_items = self._open_findings(findings)
                if not open_items:
                    break
                round_no += 1
                self.bus.emit(
                    "round_started",
                    task_id,
                    {
                        "round": round_no,
                        "total": self.budget.max_critic_rounds,
                        "open_findings": len(open_items),
                    },
                )
                context.extra["open_findings"] = open_items
                revision = AGENT_FACTORY["revision"](
                    stance=self._revision_stance(record.role),
                    router=self.router,
                    bus=self.bus,
                    budget=self.budget,
                    llm=self.llm,
                ).run(context)
                record.agent_results.append(revision)
                changes = revision.payload.get("changes") or []
                self._apply_changes(findings, changes, debate, context)
                context.extra['applied_revisions'] = [c for c in changes if c.get('applied') and c.get('verified')]
                context.extra['opponent_arguments'] = {r.agent: {'summary':r.summary, 'bullets':r.bullets, 'issue_positions':r.payload.get('issue_positions', [])} for r in debate}
                revisions.append(
                    {
                        "round": round_no,
                        "summary": revision.summary,
                        "changes": changes,
                    }
                )
                context.extra["revision_summary"] = revision.summary

                rebuttal = self._run_rebuttal(context, record)
                record.agent_results.append(rebuttal)
                record.extra['issue_debate'] = reconcile(record.extra['issues'], [*debate, rebuttal])
                context.extra['opponent_arguments'][rebuttal.agent] = {'summary':rebuttal.summary, 'bullets':rebuttal.bullets, 'issue_positions':rebuttal.payload.get('issue_positions', [])}

                more, redteam_round = self._run_critique(
                    context, record, cases, legal_cap, round_no=round_no
                )
                findings = self._merge_findings(findings, more)
                record.agent_results.append(redteam_round)

            record.findings = findings
            record.extra["revisions"] = revisions

            self._stage(record, TaskState.EVALUATING)
            judge = AGENT_FACTORY["judge"](
                router=self.router, bus=self.bus, budget=self.budget, llm=self.llm
            ).run(context)
            record.agent_results.append(judge)

            record.assessment = build_assessment(
                expectation=expectation,
                legal_cap=legal_cap,
                amount_override=insurance.get('outstanding') if insurance.get('status') == 'scenario' else None,
                force_provisional=(profile.cause == '交通事故人身损害赔偿' and insurance.get('status') != 'scenario') or profile.cause == '消费维权',
                pending_reason='退款依据与欺诈要件尚待核对；订单价款仅为条件计算基数，不能直接认定应退款' if profile.cause == '消费维权' else '',
                cases=cases,
                responsibility_ratio=profile.responsibility_ratio,
                region=profile.region,
                sufficiency=float((profile.extra or {}).get("sufficiency", 1.0)),
                blocked_amount=sum(
                    float(info.get("amount") or 0) for info in blocked.values()
                ),
                claimed_amount=sum(
                    float(getattr(item, "claimed", 0) or 0)
                    for item in (profile.item_findings or [])
                ),
                expectation_label={
                    Role.DEFENDANT: "对方主张金额",
                    Role.JUDGE: "标的金额",
                    Role.CLAIMANT: "期望金额",
                }[role],
                gap_reasons=[
                    f"缺{'、'.join(info.get('missing') or [])}，{item} {float(info.get('amount') or 0):.0f} 元未计入"
                    for item, info in blocked.items()
                ],
                uplift_paths=[
                    f"{'、'.join(info.get('missing') or []) or '事实与计算条件'}对应待核请求约 {float(info.get('amount') or 0):.0f} 元；补齐不保证请求成立"
                    for info in blocked.values()
                ] + list(profile.evidence_notes),
            )
            limitation = self.router.call(
                Role.REDTEAM,
                ToolCall(
                    tool="calc_limitation",
                    arguments={
                        "case_type": profile.cause,
                        "description": profile.description,
                    },
                ),
            )
            limitation_days = limitation.get("remaining_days")
            record.extra["limitation"] = limitation
            strategies = build_strategies(
                profile,
                record.assessment,
                blocked,
                limitation_days=limitation_days,
                role=record.role,
            )
            requests = build_evidence_requests(profile, role)
            # 责任基础不成立时不再索要材料：补得再齐也改变不了责任认定，
            # 继续要材料等于暗示「补齐就能拿到钱」，而且会白白把任务卡在待补证
            if (profile.extra or {}).get("claim_has_no_basis"):
                requests = []
            summary = render_summary(
                profile, record.assessment, strategies, role=record.role
            )
            if requests:
                if (profile.extra or {}).get("claim_has_no_basis"):
                    # 责任基础有问题时，别再引导用户「补材料金额就更准」——那是误导
                    summary += (
                        "\n\n提醒：以上是初步结论。还有 "
                        f"{len(requests)} 项材料没到位，但本次的障碍在责任认定而不是材料，"
                        "详见下一节。"
                    )
                else:
                    summary += (
                        f"\n\n提醒：以上是初步结论。还有 {len(requests)} 项待补充（缺金额或材料），"
                        "补齐后金额判断会更准，详见下一节。"
                    )
            record.extra["strategies"] = strategies
            record.extra["summary"] = summary
            if insurance:
                record.extra['summary'] = summary + '\n\n' + render_insurance(insurance)
            fraud = profile.extra.get('fraud_review')
            if fraud:
                record.extra['summary'] += '\n\n' + fraud['notice']
                if fraud['conditional_punitive'] is not None:
                    record.extra['summary'] += f"\n若欺诈要件成立，增加赔偿情景为 {fraud['conditional_punitive']:g} 元，未计入当前材料估算；退款另核。"
            record.extra["evidence_sufficiency"] = evidence_sufficiency(profile)
            if requests:
                record.extra["evidence_request"] = [asdict(item) for item in requests]
            record.extra["intake_source"] = profile.intake_source

            # 行动路径排序：模型只能在既有路径里排（不得新增），决策同样留痕
            action_decision = rank_actions(profile, record.assessment, llm=self.llm)
            self._record_decision(record, task_id, action_decision)

            # 用量快照必须放在最后一次模型调用之后：状态行、成本行与调用明细同源，
            # 否则会出现「状态行写 12 次、成本行写 13 次」这种同一份报告自相矛盾
            self._snapshot_llm_usage(record)

            # 成本行放在结论摘要末尾：报告、导出与页面都从这一份内容走，不用三处各写一遍
            cost = summarize_cost(self.llm)
            record.extra["cost"] = cost.to_dict()
            record.extra["summary"] = (
                str(record.extra.get("summary", "")).rstrip() + "\n\n" + cost.text
            )

            record.artifacts = self._build_artifacts(
                record,
                research.bullets,
                debate,
                judge,
                findings,
                expectation,
                strategies,
                requests,
                action_decision=action_decision,
            )
            record.artifacts.append(Artifact(kind='issues', title='逐项事实与适用条件', body=render_issues(record.extra['issues'])))
            if insurance:
                record.artifacts.append(Artifact(kind='insurance', title='保险分层计算与条件', body=render_insurance(insurance)))
            if record.extra.get('external_results'):
                record.artifacts.append(Artifact(kind='external', title='外部数据库检索留痕（待回源核对）', body='\n\n'.join(r['provider']+'：'+r['notice']+'\n'+r.get('text', '') for r in record.extra['external_results'])))

            # 转人工闸门：金额重大、时效临近、涉人身安全时，
            # 先只交付事实与数字，行动方案与文书草稿等用户确认风险后再给
            risk_reasons = human_review_reasons(
                profile.description or profile.summary,
                expectation,
                limitation_days,
            )
            if risk_reasons and not approved:
                record.extra["human_review"] = risk_reasons
                record.extra["human_channels"] = HUMAN_CHANNELS
                kept = [
                    item
                    for item in record.artifacts
                    if item.kind in SAFE_ARTIFACT_KINDS
                ]
                kept.insert(
                    1,
                    Artifact(
                        kind="human_review",
                        title="需要人工介入（已暂停交付）",
                        body=human_review_artifact(
                            risk_reasons, next_steps=_human_release_checklist(profile)
                        ),
                    ),
                )
                record.artifacts = kept
                record.extra["summary"] = (
                    str(record.extra.get("summary", ""))
                    + "\n\n提示：本次分析触发了转人工条件，行动路径与文书草稿"
                    "需要你确认风险之后才会给出。"
                )
            for artifact in record.artifacts:
                self.bus.emit("artifact_ready", task_id, {"kind": artifact.kind})

            if risk_reasons and not approved:
                self.bus.emit(
                    "approval_required", task_id, {"reasons": risk_reasons}
                )
                self._stage(record, TaskState.NEEDS_HUMAN)
                self.bus.emit(
                    "task_completed", task_id, {"artifacts": len(record.artifacts)}
                )
                return record

            if requests:
                self.bus.emit(
                    "evidence_requested", task_id, {"count": len(requests)}
                )
                self._stage(record, TaskState.NEEDS_EVIDENCE)
            else:
                self._stage(record, TaskState.DELIVERED)
            self.bus.emit("task_completed", task_id, {"artifacts": len(record.artifacts)})
        except Exception as exc:  # noqa: BLE001 - 编排层兜底，保留检查点
            record.state = TaskState.FAILED
            record.extra["error"] = str(exc)
            self.bus.emit("task_failed", task_id, {"error": str(exc)})
            self._checkpoint(record)
        return record

    # ------------------------------------------------------------------ 各阶段
    def _run_research(self, record: TaskRecord, research_keywords: list[str] | None = None):
        agent = AGENT_FACTORY["researcher"](
            router=self.router, bus=self.bus, budget=self.budget, llm=self.llm
        )
        context = AgentContext(task_id=record.task_id, profile=record.profile)
        # 检索词来自规划决策；没有就用 Agent 自己的规则兜底
        if research_keywords:
            context.extra["research_keywords"] = list(research_keywords)
        # 法条与类案两条检索的并发在 ResearcherAgent 内部完成，
        # 这里不再重复发起一次 case_search（此前那次调用的结果被丢弃，纯属浪费）
        result = agent.run(context)
        record.agent_results.append(result)
        return result

    def _run_debate(self, context: AgentContext) -> list:
        claimant = AdvocacyAgent(
            Role.CLAIMANT,
            router=self.router,
            bus=self.bus,
            budget=self.budget,
            llm=self.llm,
        ).run(context)
        context.extra['opponent_arguments'] = {claimant.agent: {'summary':claimant.summary, 'bullets':claimant.bullets, 'issue_positions':claimant.payload.get('issue_positions', [])}}
        defendant = AdvocacyAgent(
            Role.DEFENDANT,
            router=self.router,
            bus=self.bus,
            budget=self.budget,
            llm=self.llm,
        ).run(context)
        return [claimant, defendant]

    def _run_rebuttal(self, context: AgentContext, record: TaskRecord):
        """第二轮的对方反驳：针对刚才的修订说明再打一轮。"""

        stance = (
            Role.CLAIMANT
            if self._revision_stance(record.role) == Role.DEFENDANT
            else Role.DEFENDANT
        )
        return AdvocacyAgent(
            stance,
            router=self.router,
            bus=self.bus,
            budget=self.budget,
            llm=self.llm,
        ).run(context)

    @staticmethod
    def _revision_stance(role: Role) -> Role:
        """修订的是用户这一侧的方案；法官视角下按主张方口径整理。"""

        return Role.DEFENDANT if role == Role.DEFENDANT else Role.CLAIMANT

    def _out_of_scope_refs(self, scope) -> list[str]:
        """在刑事 / 行政域里找相关条文，只作「你去核对」的指引，不做分析。"""

        domain = "criminal" if scope.kind == "刑事" else "administrative"
        hits = self.law_store.search(
            list(scope.matched), limit=3, domain=domain
        )
        refs: list[str] = []
        for item in hits:
            snippet = re.sub(
                r"^第[一二三四五六七八九十百零]+条(?:之[一二三四五六七八九十]+)?", "", item.text
            )
            refs.append(
                f"{item.label}（{snippet[:44]}…，来源：{item.source_url or '内置法条库'}）"
            )
        return refs

    @staticmethod
    def _open_findings(findings: list[CriticFinding]) -> list[CriticFinding]:
        return [
            item
            for item in findings
            if not item.resolved and item.severity in {Severity.HIGH, Severity.MEDIUM}
        ]

    @staticmethod
    def _merge_findings(
        existing: list[CriticFinding], incoming: list[CriticFinding]
    ) -> list[CriticFinding]:
        """按描述去重：保留上一轮已标记的处理结果，只追加新问题。"""

        indexed = {item.detail: item for item in existing}
        for item in incoming:
            if item.detail in indexed:
                indexed[item.detail].resolved = False
            else:
                indexed[item.detail] = item
        return list(indexed.values())

    @staticmethod
    def _apply_changes(
        findings: list[CriticFinding], changes: list[dict], debate=None, context=None
    ) -> None:
        """把修订说明里的「已修订」落到对应的问题上，避免假迭代。"""

        # 修订智能体没有改动事实、证据或计算结果。其 fixed 只是文字提案，
        # 不允许拿自报的状态关闭问题，亦不按类别连带关闭多个问题。
        for change in changes:
            if change.get('action') == 'fixed':
                change['applied'] = False
                change['verified'] = False
                change.pop('edits', None)
                target = change.get('target')
                matches = [f for f in findings if f.category == change.get('category') and not f.resolved and (not target or f.finding_id == target)]
                category = change.get('category')
                if len(matches) == 1 and debate and context and category == '诉求超过当前已覆盖估算':
                    replacement = '【金额口径修订】用户诉求与当前已覆盖计算情景分别列示；差额不自动代表请求无依据，不能将局部估算、少量或演示样本当谈判底线。先核对遗漏项目、保险及证据。'
                    for position in debate:
                        old = list(position.bullets)
                        position.bullets = [b for b in old if '谈判锚点' not in b and '和解区间' not in b and not b.startswith('【金额口径修订】')] + [replacement]
                        if position.bullets != old:
                            change['applied'] = True
                            change['verified'] = True
                            change['target'] = matches[0].finding_id
                            change.setdefault('edits', []).append({'agent':position.agent, 'before':old, 'after':list(position.bullets)})
                    if change.get('applied'):
                        change['detail'] = '已实际改写双方金额与谈判论述；金额差异与事实缺口仍保留，未宣称问题消失。'
                        continue
                change['proposed_action'] = 'fixed'
                change['action'] = 'kept'
                change['verified'] = False
                change['detail'] = str(change.get('detail', '')) + '；这是修订说明，未验证消除该问题，保留待核对。'

    def _run_critique(self, context, record, cases, legal_cap, round_no: int = 1):
        self.budget.spend_critic_round()
        findings = self._detect_findings(context, record, cases, legal_cap)
        context.extra["findings"] = findings
        redteam = AGENT_FACTORY["redteam"](
            router=self.router, bus=self.bus, budget=self.budget, llm=self.llm
        ).run(context)
        for finding in findings:
            self.bus.emit(
                "critic_finding",
                record.task_id,
                {
                    "category": finding.category,
                    "severity": finding.severity.value,
                    "detail": finding.detail,
                },
            )
        return findings, redteam

    def _detect_findings(self, context, record, cases, legal_cap):
        profile = record.profile
        findings: list[CriticFinding] = []

        # 引用核验结果已在上游算过一次，这里直接复用，不再重复回源
        unverified = [c for c in record.citations if not c.verified]
        if unverified:
            findings.append(
                CriticFinding(
                    category="引用核验",
                    severity=Severity.HIGH,
                    detail=f"{len(unverified)} 条引用未通过核验，必须从交付物中剔除",
                    basis="业务规则：每条结论必须有可追溯依据",
                )
            )

        if len(cases) < 3:
            findings.append(
                CriticFinding(
                    category="样本不足",
                    severity=Severity.HIGH,
                    detail=f"同类案例仅 {len(cases)} 件，实践区间参考价值有限",
                    basis="业务规则：样本不足必须显式标注",
                )
            )

        if profile.missing_evidence:
            findings.append(
                CriticFinding(
                    category="证据缺口",
                    severity=Severity.MEDIUM,
                    detail="按案由要求，仍缺少：" + "、".join(profile.missing_evidence),
                    basis="赔偿项目需要对应证据支撑",
                )
            )

        for item, info in (record.profile.blocked_items or {}).items():
            amount = float(info.get("amount") or 0)
            if str(info.get("kind") or "") == "standard":
                params = "、".join(info.get("params") or []) or "计算参数"
                detail_text = (
                    f"{item} {amount:.0f} 元需按法定标准计算，"
                    f"还缺参数：{params}，暂未计入可支持金额"
                )
            else:
                missing = "、".join(info.get("missing") or []) or "相关材料"
                detail_text = f"{item} {amount:.0f} 元因缺少 {missing} 未计入可支持金额"
            findings.append(
                CriticFinding(
                    category="金额未计入",
                    severity=Severity.MEDIUM if amount >= 1000 else Severity.LOW,
                    detail=detail_text,
                    basis="缺证据的赔偿项目不能作为主张上限",
                )
            )

        insurance = profile.extra.get('insurance', {})
        capped = insurance.get('outstanding') if insurance.get('status') == 'scenario' else legal_cap * profile.responsibility_ratio
        if context.expectation > capped and not (profile.extra.get("unrecognized_claims") or profile.extra.get("unquantified_items")):
            findings.append(
                CriticFinding(
                    category="诉求超过当前已覆盖估算",
                    severity=Severity.MEDIUM,
                    detail=f"期望 {context.expectation:.0f} 元高于已覆盖项目按现有材料与责任参数估算的 {capped:.0f} 元；不代表法定上限或最终裁判金额",
                    basis="按现有证据可支持的赔偿项目合计，再乘以责任比例",
                )
            )

        for item in profile.extra.get("unquantified_items") or []:
            findings.append(
                CriticFinding(
                    category="金额缺失",
                    severity=Severity.MEDIUM,
                    detail=f"{item}没有给出具体金额，未计入可支持上限",
                    basis="没有金额无法计算该项能支持多少",
                )
            )

        limitation = self.router.call(
            Role.REDTEAM,
            ToolCall(
                tool="calc_limitation",
                arguments={
                    "case_type": profile.cause,
                    "description": profile.description,
                },
            ),
        )
        findings.append(
            CriticFinding(
                category="时效提示",
                severity=Severity.LOW,
                detail=f"适用{limitation['rule']}；{limitation['note']}",
                basis="内置时效计算工具",
            )
        )

        # 官方库核对结果：在库里查不到的法，引用必须人工复核
        for entry in record.extra.get("law_sources") or []:
            if entry.get("error") or entry.get("found"):
                continue
            findings.append(
                CriticFinding(
                    category="法条来源存疑",
                    severity=Severity.HIGH,
                    detail=f"《{entry.get('law_name')}》未在国家法律法规数据库中检索到，引用前必须人工复核",
                    basis="国家法律法规数据库官方检索接口",
                )
            )
        return findings

    # ------------------------------------------------------------------ 工具方法
    def _verify(self, citation, task_id: str = ""):
        verified = self.verifier.verify(citation)
        self.bus.emit(
            "citation_verified",
            task_id,
            {
                "source_type": verified.source_type,
                "label": verified.label,
                "verified": verified.verified,
                "grade": verified.grade,
                "note": verified.note,
            },
        )
        return verified

    def _verify_all(self, citations, task_id: str = ""):
        return [self._verify(citation, task_id) for citation in citations]

    def _stage(self, record: TaskRecord, target: TaskState) -> None:
        record.state = transition(record.state, target)
        self.bus.emit("stage_changed", record.task_id, {"state": target.value})
        self._checkpoint(record)

    # ------------------------------------------------------------------ 规划决策留痕
    def _record_decision(self, record: TaskRecord, task_id: str, decision) -> None:
        """把一次规划决策同时写进交付物留痕与前端事件流。

        模型参与决策必须看得见：否则「智能体自主规划了什么」无法回答，
        出了问题也追不到是哪一步的决策导致。
        """

        record.extra.setdefault("planning_decisions", []).append(
            {"kind": decision.kind, "source": decision.source, "detail": decision.detail}
        )
        self.bus.emit(
            "plan_decided",
            task_id,
            {"kind": decision.kind, "source": decision.source, "detail": decision.detail},
        )

    @staticmethod
    def _decision_lines(record: TaskRecord, kind: str) -> list[str]:
        """某一类决策的留痕行（报告与过程流同一句话）。"""

        return [
            f"· [{item.get('source')}] {item.get('detail')}"
            for item in (record.extra.get("planning_decisions") or [])
            if item.get("kind") == kind
        ]

    # ------------------------------------------------------------------ 模型状态
    def _snapshot_llm_usage(self, record: TaskRecord) -> None:
        """把当前累计的模型调用/失败次数写进任务（早退分支也要写，否则会被当成「没调用」）。"""

        record.extra["llm_calls"] = getattr(self.llm, "calls", 0) if self.llm else 0
        record.extra["llm_failures"] = getattr(self.llm, "failures", 0) if self.llm else 0
        record.extra["llm_retries"] = getattr(self.llm, "retries", 0) if self.llm else 0
        record.extra["llm_last_failure"] = (
            getattr(self.llm, "last_failure", "") if self.llm else ""
        )
        record.extra["llm_configured"] = self.llm_configured
        # 逐次调用明细（环节 / 耗时 / token）：与成本行同源，供报告附录与过程留痕核对
        record.extra["llm_call_log"] = [
            dict(item) for item in (getattr(self.llm, "call_log", None) or [])
        ]

    def _emit_llm_state_on_stop(self, task_id: str, reason: str) -> None:
        """流程在「调模型之前」结束时，立刻把真实状态推给前端。

        注意：案情理解那一步可能已经调过模型（calls >= 1），
        所以不能说「未调用」，要说清「只用于理解案情、后续未再调用」。
        """

        self.bus.emit("llm_state", task_id, self._stopped_llm_state(reason))

    def _stopped_llm_state(self, reason: str) -> dict:
        calls = getattr(self.llm, "calls", 0) if self.llm else 0
        failures = getattr(self.llm, "failures", 0) if self.llm else 0
        if not self.llm_configured:
            return {"status": "offline", "text": "未配置大模型，本次为规则版流程"}
        if failures and not calls:
            return {
                "status": "degraded",
                "text": f"大模型 {failures} 次调用全部失败，已退回规则版",
            }
        if not calls:
            return {
                "status": "skipped",
                "text": f"本次未调用大模型（{reason}）",
            }
        return {
            "status": "intake_only",
            "text": f"大模型仅用于理解案情（已调用 {calls} 次），{reason}后未再调用",
        }

    def _checkpoint(self, record: TaskRecord) -> None:
        self.state_store.save(
            record.task_id,
            record.state,
            {
                "role": record.role.value,
                "artifacts": [item.kind for item in record.artifacts],
                "findings": len(record.findings),
            },
        )

    def subscribe(self, handler) -> None:
        self.bus.subscribe(handler)

    def render_report(self, record: TaskRecord) -> str:
        lines: list[str] = []
        for index, artifact in enumerate(record.artifacts):
            lines.append(f"===== {section_number(index)}、{artifact.title} =====")
            lines.append(artifact.body)
            lines.append("")
        return "\n".join(lines)

    # ------------------------------------------------------------------ 交付物
    def _build_artifacts(
        self,
        record,
        research_bullets,
        debate,
        judge,
        findings,
        expectation,
        strategies,
        requests=None,
        action_decision: PlanningDecision | None = None,
    ) -> list[Artifact]:
        profile = record.profile
        assessment = record.assessment
        verified = [c for c in record.citations if c.verified]
        artifacts: list[Artifact] = []

        def review_model_text(text) -> str:
            """Model article mentions stay out of conclusions until content is verified."""
            text = str(text or "")
            timing = record.extra.get("limitation") or {}
            if timing and text == f"适用{timing.get('rule')}；{timing.get('note')}":
                return text  # Deterministic tool output, not a model legal assertion.
            if scan_text(text, self.law_store):
                return "该段法条观点待人工核验，未作为结论依据；条号检查见「法条与类案依据」。"
            return text

        # 汇集**模型自由撰写**的全部文本：论证要点、策略、评估、风险提示。
        # 检索链路的引用由 CitationVerifier 管（但它验的是自洽性），
        # 而模型在正文里提到的法条从不进 citations 列表——这一段此前完全没有核验。
        model_texts: list[str] = []
        for result in getattr(record, "agent_results", []) or []:
            if getattr(result, "summary", ""):
                model_texts.append(str(result.summary))
            model_texts.extend(str(line) for line in (getattr(result, "bullets", []) or []))
        for item in findings or []:
            detail = getattr(item, "detail", "")
            basis = getattr(item, "basis", "")
            if detail:
                model_texts.append(str(detail))
            if basis:
                model_texts.append(str(basis))

        artifacts.append(
            Artifact(
                kind="summary",
                title="结论摘要",
                body=str(record.extra.get("summary", "")),
            )
        )

        if requests:
            artifacts.append(
                Artifact(
                    kind="evidence_request",
                    title="需要你补充的证据",
                    body=render_requests(requests, record.role),
                )
            )

        strategy_lines = []
        for index, item in enumerate(strategies, start=1):
            from_opponent = record.role == Role.DEFENDANT
            if item.materials:
                # 被告视角下，质证类策略的 materials 是「要向对方调取的东西」，
                # 写「需要：误工证明与流水」会被读成「你自己要交这份材料」——
                # 方向正好反了，而这正是责任方向识别一直在防的那类错误。
                label = "向对方调取" if from_opponent else "需要"
                materials = f"｜{label}：{'、'.join(item.materials)}"
            else:
                materials = ""
            strategy_lines.append(
                f"{index}. [{item.priority}] {item.action}\n"
                f"   理由：{item.reason}\n"
                f"   预期：{item.expected}{materials}"
            )
        artifacts.append(
            Artifact(
                kind="strategy",
                title="策略建议（按优先级）",
                body="\n".join(strategy_lines) or "暂无可执行建议。",
            )
        )

        # 文书草稿紧跟策略建议：这是用户真正要拿去用的东西，不能压到报告最后。
        # 按身份出具——主张方=起诉状、抗辩方=答辩状、法官视角=模拟裁判推演。
        # 金额只取评估结果，类案只引真实来源案例；无类案时如实声明。
        document_citations = [
            c for c in verified if c.source_type == "case" and c.grade == "authoritative"
        ]
        document_title, document_body = render_document(
            profile,
            assessment,
            record.role,
            document_citations,
            judgment_renderer=render_judgment,
        )
        artifacts.append(
            Artifact(kind="document", title=document_title, body=document_body)
        )

        # 立场分析：同一份材料，三种身份要看的重点不同
        def bullets_of(result) -> list[str]:
            if not result or not result.bullets:
                return ["· 暂无"]
            return [f"· {review_model_text(line)}" for line in result.bullets]

        claimant = next((r for r in debate if r.agent == Role.CLAIMANT.value), None)
        defendant = next((r for r in debate if r.agent == Role.DEFENDANT.value), None)
        if record.role == Role.DEFENDANT:
            stance_title = "我方抗辩要点与对方主张"
            stance_body = "\n".join(
                ["【我方抗辩要点】"]
                + bullets_of(defendant)
                + ["", "【对方可能的主张】"]
                + bullets_of(claimant)
                + ["", "【中立评估】"]
                + bullets_of(judge)
            )
        elif record.role == Role.JUDGE:
            stance_title = "中立评估与双方要点"
            stance_body = "\n".join(
                ["【中立评估】"]
                + bullets_of(judge)
                + ["", "【主张方要点】"]
                + bullets_of(claimant)
                + ["", "【抗辩方要点】"]
                + bullets_of(defendant)
            )
        else:
            stance_title = "我方主张与对方可能的抗辩"
            stance_body = "\n".join(
                ["【我方主张要点】"]
                + bullets_of(claimant)
                + ["", "【对方可能的抗辩】"]
                + bullets_of(defendant)
                + ["", "【中立评估】"]
                + bullets_of(judge)
            )
        artifacts.append(
            Artifact(kind="stance", title=stance_title, body=stance_body)
        )

        # ---- 用户提到、但本系统没有计算规则的项目：必须让用户看见 ----
        # 静默丢弃是法律 AI 最危险的失败模式：报告看起来完全正常，
        # 却漏掉了用户专门来说的那件事，用户会以为系统算过了。
        unrecognized = list(profile.extra.get("unrecognized_claims") or [])
        unrecognized_lines: list[str] = []
        if unrecognized:
            unrecognized_lines = [
                f"你在描述中提到了以下项目，但**本系统当前没有对应的计算规则**，"
                f"因此它们没有出现在上方的金额计算与区间中：{'、'.join(unrecognized)}。",
                "这不是遗漏：与其给一个我们算不准的数字，不如明说算不了。",
                "这类项目通常需要额外的证据与法律判断（例如伤残鉴定、精神损害的",
                "因果关系与主观过错认定），建议咨询执业律师；部分项目可通过补充材料后重新分析。",
            ]
        else:
            unrecognized_lines = [
                "你描述中提及的赔偿项目均已纳入上方计算；如有遗漏，请在补充细节中说明。"
            ]

        artifacts.append(
            Artifact(
                kind="unrecognized",
                title="你提到但本次未纳入计算的项目",
                body="\n".join(unrecognized_lines),
            )
        )

        # 结构化质证：逐条落到「项目+证据+异议类型+金额+成立后果」，按身份给不同打法
        challenges = build_challenges(profile)
        record.extra["challenges"] = [item.to_dict() for item in challenges]
        pending_items = list(profile.extra.get("unquantified_items") or []) + list(
            (profile.blocked_items or {}).keys()
        )
        artifacts.append(
            Artifact(
                kind="cross_exam",
                title="质证争点清单",
                body=render_challenges(
                    challenges, record.role, pending_note="、".join(pending_items)
                ),
            )
        )

        artifacts.append(
            Artifact(
                kind="analysis",
                title="案件分析",
                body="\n".join(
                    [
                        f"案由：{profile.cause}",
                        f"你的原话：{profile.description or profile.summary}",
                        f"案情理解方式：{'大模型抽取' if profile.intake_source == 'llm' else '规则抽取'}",
                        f"争议焦点：{'、'.join(profile.disputed_points)}",
                        (
                            f"责任比例：{profile.responsibility_ratio:.0%}"
                            if (profile.extra or {}).get("responsibility_applies", True)
                            else "责任比例：不适用（该案由不按责任比例分摊，按 100% 计）"
                        ),
                        _render_evidence_split(profile),
                        "时间线：" + ("；".join(profile.timeline) or "未从描述中识别"),
                    ]
                ),
            )
        )

        if assessment is None:  # pragma: no cover - 防御性分支
            artifacts.append(
                Artifact(kind="feasibility", title="诉求可行性评估", body="评估未生成")
            )
        else:
            labels = {
                Role.DEFENDANT: ("对方主张", "可能被支持的金额", "你的合理赔付预期"),
                Role.JUDGE: ("本案标的", "按现有证据可支持", "合理裁判区间"),
                Role.CLAIMANT: ("你的期望", "逐项材料条件计算", "个案预测状态"),
            }[record.role]
            if assessment.provisional:
                feasible = "暂不下结论（待补证）"
            elif assessment.has_synthetic or assessment.low_sample:
                feasible = "类案不足以判断本案结果"
            else:
                feasible = "可以支持" if assessment.expectation_supported else "与预期存在差距"
            region_line = (
                f"适用地区：{assessment.region}（本地区样本 {assessment.region_sample_size} 件）"
                if assessment.region
                else "适用地区：未指定"
            )
            gate_line = (
                f"结论状态：证据不充分（充分度 {assessment.sufficiency:.0%}，"
                f"约 {assessment.blocked_amount:.0f} 元因缺证据未计入），"
                "本次不给结论性的赔付数字，补齐证据后重新评估"
                if assessment.provisional
                else f"结论状态：证据充分度 {assessment.sufficiency:.0%}，仅列材料条件估算，成立条件仍待核"
            )
            if assessment.calculation_pending:
                evidence_pending = assessment.sufficiency < MIN_SUFFICIENCY or (
                    assessment.claimed_amount > 0 and assessment.blocked_amount / assessment.claimed_amount >= MAX_BLOCKED_SHARE
                )
                prefix = '结论状态：证据不充分；' if evidence_pending else '结论状态：'
                gate_line = prefix + (assessment.pending_reason + '；不输出最终赔付结论。' if assessment.pending_reason else f"保险条件尚未核对，材料充分度 {assessment.sufficiency:.0%}；只列未分层责任情景，不给最终赔付金额。")
            # 实证感知：非演示样本即人工核验的实证类案，亮 🟢；纯演示时维持原警告
            real_sample = assessment.sample_size - assessment.synthetic_sample_size
            if assessment.magnitude_mismatch:
                nature_line = (
                    "样本性质：现有样本与本案损失量级（"
                    + (assessment.case_magnitude_label or "未标注")
                    + "）不匹配，已停止区间外推（诚实降级，不编造落点）"
                )
            elif assessment.has_synthetic:
                nature_line = (
                    "样本性质：含演示数据，仅用于演示检索与计算流程，不是真实裁判结果"
                    + (f"（其中真实来源 {real_sample} 件）" if real_sample else "")
                )
            elif real_sample:
                nature_line = (
                    f"样本性质：🟢 实证类案 {real_sample} 件（人工核验，附来源链接）"
                )
            else:
                nature_line = "样本性质：真实来源案例"
            if assessment.magnitude_mismatch:
                range_line = "同类案例区间：暂不提供（样本与本案损失量级不匹配）"
            else:
                range_line = (
                    f"同类案例区间：约 {format_range(assessment.case_low, assessment.case_high)} 元"
                    f"（中位数 {_fmt(assessment.case_median)} 元，样本 {assessment.sample_size} 件）"
                )
            likely_text = approx_range(assessment.likely_low, assessment.likely_high)
            if assessment.has_synthetic or assessment.low_sample:
                cap_line = f"{labels[1]}：{'待补证；已计入项目' if assessment.provisional else '已覆盖项目估算'}约 {assessment.legal_cap:.0f} 元"
                likely_line = f"{labels[2]}：{'暂不定' if assessment.provisional else '暂不提供'}（演示样本或可靠样本不足，统计区间不代表个案预测）"
            elif assessment.magnitude_mismatch:
                cap_line = f"{labels[1]}：约 {assessment.legal_cap:.0f} 元"
                likely_line = (
                    f"{labels[2]}：暂不提供（现有样本与本案损失量级不匹配，"
                    "以「可支持金额」为主参考）"
                )
            elif assessment.provisional:
                cap_line = (
                    f"{labels[1]}：待补证（按现有证据约 {assessment.legal_cap:.0f} 元）"
                )
                likely_line = f"{labels[2]}：暂不定（证据补齐后可参考{likely_text}）"
            else:
                cap_line = f"{labels[1]}：约 {assessment.legal_cap:.0f} 元"
                likely_line = f"{labels[2]}：{likely_text}"
            if not assessment.prediction_calibrated:
                likely_line = '个案预测：暂不提供；' + assessment.prediction_notice
                feasible = '的总体可行性尚需逐项法律适用核验；不能用样本分布判定'
            artifacts.append(
                Artifact(
                    kind="feasibility",
                    title="诉求可行性评估",
                    body="\n".join(
                        [
                            f"{labels[0]}：{assessment.expectation:.0f} 元",
                            cap_line,
                            range_line,
                            region_line,
                            "样本构成：" + assessment.sample_note,
                            nature_line,
                            sample_tier_line(assessment),
                            likely_line,
                            f"结论：{labels[0]}{feasible}",
                            gate_line,
                            "金额口径：除期望 / 主张 / 标的这类由你自己提出的数额外，"
                            "本报告的金额都是按现有材料估算的大致数，实际以证据和裁判认定为准。",
                            "差距原因：" + ("；".join(assessment.gap_reasons) or "无"),
                            "提升路径：" + ("；".join(assessment.uplift_paths) or "无"),
                        ]
                    ),
                )
            )

        artifacts.append(
            Artifact(
                kind="evidence",
                title="证据清单与补强建议",
                body="\n".join(
                    ["已上传或确认持有："]
                    + [
                        f"  - {item}（{profile.evidence_sources.get(item, '来源待确认')}）"
                        for item in profile.extra.get("held_evidence", [])
                    ]
                    + ["仅提及，尚未确认持有："]
                    + [f"  - {item}（待补材料）" for item in profile.extra.get("mentioned_evidence", [])]
                    + ["缺口："]
                    + [f"  - {item}（缺失，直接影响可支持金额）" for item in profile.missing_evidence]
                    + (["说明："] + [f"  - {note}" for note in profile.evidence_notes]
                       if profile.evidence_notes else [])
                ),
            )
        )

        case_lines = [
            f"- {c.label}：{c.note}" for c in verified if c.source_type == "case"
        ] or ["- 未检索到可用类案，已标注样本不足"]
        law_lines = [f"- {c.label}：{c.note}" for c in verified if c.source_type == "law"]

        law_source_lines: list[str] = []
        for entry in record.extra.get("law_sources") or []:
            name = entry.get("law_name") or ""
            if entry.get("error"):
                law_source_lines.append(f"- 《{name}》：{entry['error']}")
                continue
            if entry.get("found"):
                cached = "（缓存）" if entry.get("from_cache") else ""
                law_source_lines.append(
                    f"- 《{entry.get('official_title') or name}》：官方库已收录，"
                    f"公布 {entry.get('publish_date') or '—'}、"
                    f"施行 {entry.get('effective_date') or '—'}"
                    f"，出处 {entry.get('detail_url') or '国家法律法规数据库'}{cached}"
                )
            else:
                law_source_lines.append(f"- 《{name}》：官方库未检索到，引用前需人工复核")

        # ---- 模型自由文本里的法条引用：CitationVerifier 管不到的那一段 ----
        # 检索链路的引用是代码构造的（source_id 来自检索结果），核验它等于
        # 验证「我抄的和我自己存的是不是一样」。但模型在论证、策略、风险提示
        # 里自由撰写的法条引用根本不进 citations 列表，此前无任何核验。
        scanned_lines: list[str] = []
        scanned_all: list = []
        if model_texts:
            scanned_all = scan_text("\n".join(model_texts), self.law_store)
        if scanned_all:
            unverifiable = [
                item for item in scanned_all
                if item.grade != GRADE_AUTHORITATIVE
            ]
            ok_count = sum(1 for item in scanned_all if item.grade == GRADE_AUTHORITATIVE)
            scanned_lines.append(
                f"本次分析中模型共提及法条 {len(scanned_all)} 处："
                f"条号在内置现行条文中存在 {ok_count} 处（不等于引文或适用观点已核验），"
                f"系统无法验证 {len(unverifiable)} 处。"
            )
            scanned_lines.append(
                "核验范围说明：条号匹配不能证明模型观点正确；含法条提及的论证转入待核验记录，不作为结论依据。库外条文无法判断真伪，"
                "请以国家法律法规数据库（flk.npc.gov.cn）为准。"
            )
            for item in scanned_all:
                scanned_lines.append(f"  · {item.label} —— 【{item.grade_label}】{item.note}")
        else:
            scanned_lines.append("本次分析未出现需要单独核验的法条提及。")

        # ---- 硬约束：依据非「现行有效」的条文不得进入交付物 ----
        stale = [
            p for p in getattr(self.law_store, "provisions", [])
            if getattr(p, "timeliness", "") and p.timeliness != "现行有效"
        ]
        total_laws = len(getattr(self.law_store, "provisions", []) or [])
        if stale:
            stale_lines = [
                f"内置法条库中有 {len(stale)} 条尚未完成时效核验，"
                "系统已禁止它们作为结论依据，仅可在「需人工复核」时引用："
            ]
            for p in stale:
                stale_lines.append(
                    f"  · {p.law_name} {p.article}（时效：{p.timeliness}，"
                    f"效力位阶：{p.effectiveness}）"
                )
        else:
            stale_lines = [
                f"内置法条库 {total_laws} 条已全部完成时效与效力位阶核验，无待核验依据。"
            ]

        sample_lines: list[str] = []
        case_citations = [item for item in verified if item.source_type == "case"]
        if assessment is not None and len(case_citations) != assessment.sample_size:
            sample_lines.append(
                f"检索命中 {len(case_citations)} 件类案，本次区间只采用其中 "
                f"{assessment.sample_size} 件（本地区优先，其余只作参照）。"
            )
        if assessment is not None and assessment.sample_size:
            sample_lines.append(f"样本构成：{assessment.sample_note}")
        if assessment is not None and assessment.has_synthetic:
            sample_lines.append(
                "注意：上述类案中有演示数据，仅用于演示检索与计算流程，不是真实裁判结果，不得作为法律依据。"
            )
        if assessment is not None and assessment.cross_region_sample_size:
            sample_lines.append(
                f"其中 {assessment.cross_region_sample_size} 件来自其他省份，"
                "各地裁判尺度存在差异，跨省区间只能作弱参照。"
            )

        official_lines: list[str] = []
        for item in record.extra.get("official_cases") or []:
            source = item.get("source_url") or ""
            fetched = (item.get("fetched_at") or "")[:10]
            official_lines.append(
                f"- {item.get('case_id')}｜{item.get('dispute')}\n"
                f"    案号：{item.get('case_no') or '（官方页面未列明）'}"
                f"；来源：{item.get('source_name') or '最高人民法院官网'}"
                f"（{source}{'，抓取于 ' + fetched if fetched else ''}）\n"
                f"    裁判要点：{(item.get('holding') or '')[:200]}"
            )
        if not official_lines:
            official_lines = [
                "- 未检索到可比的官方案例（真实来源）。"
                "注意：类案区间使用的是标注为演示数据的样本，两者不能混为一谈。"
            ]

        # 官方发布案例（省高院／最高法典型案例稿）：补的是「官方案例缓存里一件交通事故都没有」
        # 的窟窿。它们是发布稿不是判决书，所以其中的金额只作旁证列出，不参与任何金额计算。
        published_lines: list[str] = []
        raw_published = record.extra.get("published_cases") or []
        if raw_published:
            published_lines = render_reference_lines(
                [case_from_dict(item) for item in raw_published]
            )
        published_block: list[str] = []
        if published_lines:
            published_block = [
                "",
                "官方发布案例参照（省高院／最高法发布的典型案例稿，非判决书全文；"
                "其中金额只作旁证，不参与上方金额区间与最可能落点的计算）：",
            ] + published_lines

        artifacts.append(
            Artifact(
                kind="research",
                title="法条与类案依据",
                body="\n".join(
                    ["法条依据："] + (law_lines or ["- 暂无通过核验的法条依据"])
                    + (["", "官方库核对（仅证明该法存在，不代替条文正文核验）："] + law_source_lines
                       if law_source_lines else [])
                    + [
                        "",
                        "类案参照："
                        + (
                            "（因损失量级不匹配，以下样本仅作流程演示留痕，未被区间采用）"
                            if getattr(assessment, "magnitude_mismatch", False)
                            else ""
                        ),
                    ]
                    + case_lines
                    + ["", "官方真实案例参照（最高人民法院指导性案例缓存）："] + official_lines
                    + published_block
                    + ([""] + sample_lines if sample_lines else [])
                    + (["", "模型提及的法条及其核验状态："] + scanned_lines)
                    + (["", "依据时效核验："] + stale_lines)
                    + (
                        ["", "检索决策留痕："]
                        + self._decision_lines(record, "research_keywords")
                        if self._decision_lines(record, "research_keywords")
                        else []
                    )
                ),
            )
        )

        findings_list = profile.item_findings or []
        if findings_list:
            calc_lines = ["逐项材料条件计算（原件、关联性、责任与法律适用仍须核对）：", ""]
            for index, item in enumerate(findings_list, start=1):
                status = STATUS_LABEL.get(item.status, item.status)
                if item.status == "supported":
                    calc_lines.append(
                        f"{index}. {item.item}：主张 {item.claimed:.0f} 元 → 待核计算基数 "
                        f"{item.counted:.0f} 元"
                    )
                else:
                    calc_lines.append(
                        f"{index}. {item.item}：主张 {item.claimed:.0f} 元 → {status}，暂不计入金额"
                    )
                calc_lines.append(f"   依据：{item.basis}")
                if item.standard:
                    calc_lines.append(f"   标准：{item.standard}")
                if item.missing_params:
                    calc_lines.append(f"   还缺参数：{'、'.join(item.missing_params)}")
                    # 缺的参数凡是有官方标准的，直接给出真实数字与出处；
                    # 查不到标准（或地区不在表内）就维持原样，不硬凑数字
                    for param in item.missing_params:
                        standard_desc = self.standards.describe_param(param, region=profile.region)
                        if standard_desc:
                            calc_lines.append(f"   标准参考：{standard_desc}")
                        # 数据来源可查：给出完整来源链（数值/年度/地区/法律依据/数据出处）
                        prov = self.standards.provenance(
                            PARAM_TO_KEY.get(param, ""), region=profile.region
                        )
                        if prov:
                            calc_lines.append(f"   数据来源（可核对）：{prov}")
                            url = self.standards.source_url(
                                PARAM_TO_KEY.get(param, ""), region=profile.region
                            )
                            if url:
                                calc_lines.append(f"   官方/汇编出处：{url}")
                if item.note:
                    calc_lines.append(f"   提示：{item.note}")
            counted = sum(item.counted for item in findings_list if item.status == "supported")
            insurance_calc = profile.extra.get('insurance', {})
            if insurance_calc.get('status') == 'scenario':
                calculation_line = '以下损失合计仅为分层输入，不能整体乘过错比例。\n' + render_insurance(insurance_calc)
            elif profile.cause == '消费维权':
                calculation_line = '已列交易价款仅为退款基础金额；退款依据与欺诈要件另核，增加赔偿仅作成立后条件计算，不能将价款直接当应退款金额。'
            else:
                calculation_line = (f"再乘以责任比例 {profile.responsibility_ratio:.0%}，未分层责任情景约为 "
                    f"{counted * profile.responsibility_ratio:,.0f} 元；交通事故仍需核对保险，不能作为最终赔付金额。"
                    if profile.cause == '交通事故人身损害赔偿' else
                    f"按当前计算口径，已覆盖项目估算 {assessment.legal_cap:,.0f} 元。")
            calc_lines += [
                "",
                f"待核计算基数合计：约 {counted:.0f} 元",
                calculation_line,
                "",
                "计算方式说明：",
                "· 逐项列出材料条件计算基数；持有凭证不等于请求成立，缺条件先待核，不按材料比例折算金额；",
                "· 事实存在但缺凭证、且法律规定了计算标准的，按法定标准计算，并列出所需参数；",
                "· 缺材料、成立条件或参数的项目暂不计入，不表示已判定不予支持；",
                "· 金额由确定性规则计算，不由大模型生成，保证可复现、可解释。",
                "· 本节每一个引用到的标准数据都附有年度、地区、法律依据与数据出处，可逐项核对。",
                "",
                f"标准口径：{self.standards.region_coverage(profile.region)}",
                "· 结论里的金额均为按现有材料估算的约数（已用「约」标注），"
                "最终以证据和裁判认定为准。",
            ]
            artifacts.append(
                Artifact(
                    kind="calculation",
                    title="金额计算说明",
                    body="\n".join(calc_lines),
                )
            )

        artifacts.append(
            Artifact(
                kind="risk",
                title="复核意见与风险清单",
                body="\n".join(
                    f"[{f.severity.value}] {f.category}：{review_model_text(f.detail)}（依据：{review_model_text(f.basis)}）"
                    + ("　→ 已修订" if f.resolved else "")
                    for f in findings
                ),
            )
        )

        revisions = record.extra.get("revisions") or []
        revision_lines = [
            "多轮对抗的结果：复核意见提出后会逐条回应，不是一次定稿。",
            "",
        ]
        if not revisions:
            revision_lines.append(
                "首轮复核后没有未解决的中/高危问题，因此未触发第二轮修订"
                "（有需要修订的问题时才会追加一轮「修订 → 对方反驳 → 再复核」）。"
            )
        if revisions:
            for item in revisions:
                revision_lines.append(f"第 {item['round']} 轮修订：{item['summary']}")
                for change in item.get("changes") or []:
                    action = ACTION_LABEL.get(str(change.get("action")), str(change.get("action")))
                    revision_lines.append(
                        f"  · [{action}] {change.get('category')}：{change.get('detail')}"
                    )
                revision_lines.append("")
            unresolved = [
                item
                for item in findings
                if not item.resolved and item.severity in {Severity.HIGH, Severity.MEDIUM}
            ]
            if unresolved:
                revision_lines.append("仍未解决（需要你补材料或人工核实）：")
                revision_lines += [
                    f"  · {item.category}：{item.detail}" for item in unresolved
                ]
            else:
                revision_lines.append("仍未解决（需要你补材料或人工核实）：无")
        round_decisions = self._decision_lines(record, "continue_round")
        if round_decisions:
            revision_lines += ["", "轮次决策留痕："] + round_decisions
        artifacts.append(
            Artifact(
                kind="revision",
                title="修订说明与遗留问题",
                body="\n".join(revision_lines),
            )
        )

        artifacts.append(
            Artifact(
                kind="actions",
                title="维权路径对照",
                body="\n".join(
                    [render_actions(action_decision)]
                    + (
                        ["", "排序依据：" + decision_line(action_decision)]
                        if action_decision is not None
                        else []
                    )
                ),
            )
        )

        # Revision summaries and proposed actions can also contain model legal assertions.
        for artifact in artifacts:
            if artifact.kind in {"revision", "strategy", "actions"}:
                artifact.body = "\n".join(review_model_text(line) for line in artifact.body.splitlines())
        return artifacts


def _fmt(value: float | None) -> str:
    return "无数据" if value is None else f"{value:.0f}"
