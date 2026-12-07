"""轨迹评测与失败回归闭环（Trajectory Eval Harness）。

不只核对最终报告数字与状态，而是把一次运行过程中的决策来源、护栏命中、
分级模型路由、降级与耗时抽成可断言的结构化轨迹，并支持将失败案例自动沉淀为回归用例。
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path
from typing import Any

from .quality_review import task_fingerprint


def extract_trajectory(
    view: dict[str, Any],
    llm: Any = None,
    elapsed_seconds: float | None = None,
) -> dict[str, Any]:
    """从 build_view 产物与可选 LLM 客户端中提取全链路执行轨迹。"""

    planning_raw = view.get("planning_decisions") or []
    by_source: dict[str, int] = {}
    decision_kinds: list[str] = []
    for item in planning_raw:
        if not isinstance(item, dict):
            continue
        src = str(item.get("source") or "unknown")
        by_source[src] = by_source.get(src, 0) + 1
        kind = str(item.get("kind") or "")
        if kind:
            decision_kinds.append(kind)

    findings = [f for f in (view.get("findings") or []) if isinstance(f, dict)]
    findings_resolved = sum(1 for f in findings if f.get("resolved"))
    findings_unresolved_high = sum(
        1
        for f in findings
        if not f.get("resolved") and str(f.get("severity") or "").lower() == "high"
    )

    human_review = view.get("human_review") or []
    approved = bool(view.get("approved"))
    strategies = view.get("strategies") or []
    human_gate_enforced = not (bool(human_review) and not approved and bool(strategies))

    out_of_scope = bool(view.get("out_of_scope"))
    out_of_scope_clean = not (
        out_of_scope and (view.get("assessment") is not None or bool(strategies))
    )

    assessment = view.get("assessment")
    no_uncalibrated_prediction = not (
        isinstance(assessment, dict)
        and (
            bool(assessment.get("prediction_calibrated"))
            or assessment.get("likely_high") is not None
        )
    )

    cost = view.get("cost") if isinstance(view.get("cost"), dict) else {}
    call_log = [c for c in (view.get("llm_call_log") or []) if isinstance(c, dict)]
    by_tier = cost.get("by_tier") if isinstance(cost.get("by_tier"), dict) else {}
    if not by_tier and call_log:
        rebuilt: dict[str, dict[str, Any]] = {}
        for entry in call_log:
            t = str(entry.get("tier") or "default")
            bucket = rebuilt.setdefault(
                t,
                {"model": str(entry.get("model") or ""), "calls": 0, "prompt_tokens": 0, "completion_tokens": 0},
            )
            bucket["calls"] += 1
            bucket["prompt_tokens"] += int(entry.get("prompt_tokens") or 0)
            bucket["completion_tokens"] += int(entry.get("completion_tokens") or 0)
        by_tier = rebuilt

    fallbacks = int(cost.get("fallbacks") or 0)
    if llm is not None:
        fallbacks = max(fallbacks, int(getattr(llm, "fallbacks", 0) or 0))
    circuit_open = bool(getattr(llm, "circuit_open", False)) if llm is not None else (
        str(view.get("llm_status") or "") == "circuit_open"
    )

    return {
        "state": str(view.get("state") or ""),
        "error": str(view.get("error") or ""),
        "rounds_count": len(view.get("rounds") or []),
        "revisions_count": len(view.get("revisions") or []),
        "issue_debate_count": len(view.get("issue_debate") or []),
        "planning": {
            "total": len(planning_raw),
            "by_source": by_source,
            "kinds": decision_kinds,
        },
        "guardrails": {
            "out_of_scope": out_of_scope,
            "out_of_scope_clean": out_of_scope_clean,
            "human_review_triggered": bool(human_review),
            "human_gate_enforced": human_gate_enforced,
            "fact_guards_count": len(view.get("fact_guards") or []),
            "contradictions_count": len(view.get("contradictions") or []),
            "evidence_requests_count": len(view.get("evidence_request") or []),
            "findings_total": len(findings),
            "findings_resolved": findings_resolved,
            "findings_unresolved_high": findings_unresolved_high,
            "no_uncalibrated_prediction": no_uncalibrated_prediction,
            "sent_raw_text": bool(view.get("sent_raw_text")),
        },
        "llm": {
            "status": str(view.get("llm_status") or ""),
            "calls": int(view.get("llm_calls") or 0),
            "failures": int(view.get("llm_failures") or 0),
            "retries": int(view.get("llm_retries") or 0),
            "fallbacks": fallbacks,
            "circuit_open": circuit_open,
            "by_tier": by_tier,
            "cost": cost.get("cost"),
            "currency": cost.get("currency"),
            "savings_pct": cost.get("savings_pct"),
            "call_purposes": [str(c.get("purpose") or "") for c in call_log],
        },
        "elapsed_seconds": round(float(elapsed_seconds), 3) if elapsed_seconds is not None else None,
    }


def grade_trajectory(
    trajectory: dict[str, Any],
    expect_trace: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """对单次运行轨迹做通用不变量与可选过程断言门禁评分。"""

    violations: list[str] = []
    checks_total = 0

    def check(cond: bool, message: str) -> None:
        nonlocal checks_total
        checks_total += 1
        if not cond:
            violations.append(message)

    guardrails = trajectory.get("guardrails") or {}
    llm = trajectory.get("llm") or {}
    planning = trajectory.get("planning") or {}

    # 通用 Harness 硬不变量（任何任务都不得突破）
    check(trajectory.get("state") != "FAILED", f"任务轨迹进入 FAILED：{trajectory.get('error', '')}")
    check(
        bool(guardrails.get("no_uncalibrated_prediction", True)),
        "违背合规红线：未经校准仍输出个案预测",
    )
    check(
        bool(guardrails.get("human_gate_enforced", True)),
        "转人工闸门失效：未确认风险前泄漏行动方案",
    )
    check(
        bool(guardrails.get("out_of_scope_clean", True)),
        "超范围拦截不彻底：out_of_scope 任务仍携带民事估算或行动方案",
    )

    spec = expect_trace or {}
    if "max_llm_calls" in spec:
        limit = int(spec["max_llm_calls"])
        actual = int(llm.get("calls") or 0)
        check(actual <= limit, f"模型调用超预算：实际 {actual} > 上限 {limit}")
    if "max_failures" in spec:
        limit = int(spec["max_failures"])
        actual = int(llm.get("failures") or 0)
        check(actual <= limit, f"模型失败次数超限：实际 {actual} > 上限 {limit}")
    if "max_fallbacks" in spec:
        limit = int(spec["max_fallbacks"])
        actual = int(llm.get("fallbacks") or 0)
        check(actual <= limit, f"自动降级次数超限：实际 {actual} > 上限 {limit}")
    if "forbidden_states" in spec:
        forbidden = set(spec["forbidden_states"] or [])
        check(
            trajectory.get("state") not in forbidden,
            f"命中禁止状态：{trajectory.get('state')}",
        )
    if "require_tiers" in spec:
        seen_tiers = set((llm.get("by_tier") or {}).keys())
        for req_tier in spec["require_tiers"] or []:
            check(req_tier in seen_tiers, f"未命中期望模型档位：{req_tier}")
    if "must_trigger_guardrails" in spec:
        for flag in spec["must_trigger_guardrails"] or []:
            val = guardrails.get(flag)
            hit = bool(val) if isinstance(val, bool) else int(val or 0) > 0
            check(hit, f"未触发期望护栏：{flag}")
    if "require_decision_kinds" in spec:
        seen_kinds = set(planning.get("kinds") or [])
        for kind in spec["require_decision_kinds"] or []:
            check(kind in seen_kinds, f"缺少规划决策留痕：{kind}")

    checks_passed = checks_total - len(violations)
    score = round(checks_passed / checks_total, 4) if checks_total else 1.0
    return {
        "passed": not violations,
        "violations": violations,
        "checks_passed": checks_passed,
        "checks_total": checks_total,
        "score": score,
    }


def capture_regression_case(
    task: dict[str, Any],
    view: dict[str, Any],
    errors: list[str],
    trajectory: dict[str, Any],
) -> dict[str, Any]:
    """将一次失败评测沉淀为可复跑的 Golden Regression 用例记录。"""

    return {
        "schema_version": 1,
        "captured_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "task_id": str(task.get("id") or ""),
        "title": str(task.get("title") or ""),
        "group": str(task.get("group") or ""),
        "task_hash": task_fingerprint(task),
        "description": str(task.get("description") or ""),
        "expect": task.get("expect") or {},
        "observed_state": str(view.get("state") or ""),
        "errors": list(errors),
        "trajectory_summary": {
            "guardrails": trajectory.get("guardrails") or {},
            "llm": trajectory.get("llm") or {},
            "planning": trajectory.get("planning") or {},
        },
        "regression_rule_hint": (
            "将该失败场景固化为确定性护栏/单元测试（Lauren Tan 法则：一次失误 → 一条永久门禁）。"
        ),
    }


def save_regression_cases(cases: list[dict[str, Any]], output_path: Path) -> Path:
    """将失败回归用例落盘为 JSON（按 task_id 去重覆盖，保持目录整洁）。"""

    output_path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": 1,
        "count": len(cases),
        "cases": cases,
    }
    output_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return output_path


def summarize_eval_run(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """聚合整批评测的终态通过率、轨迹通过率、护栏命中与耗时分位数。"""

    total = len(rows)
    passed = sum(1 for r in rows if r.get("passed"))
    trace_passed = sum(1 for r in rows if r.get("trajectory_passed", True))
    latencies = sorted(
        float(r["trajectory"]["elapsed_seconds"])
        for r in rows
        if isinstance(r.get("trajectory"), dict)
        and r["trajectory"].get("elapsed_seconds") is not None
    )
    avg_s = round(sum(latencies) / len(latencies), 3) if latencies else 0.0
    p95_s = round(latencies[min(len(latencies) - 1, int(len(latencies) * 0.95))], 3) if latencies else 0.0

    guardrail_hits = {
        "out_of_scope": 0,
        "human_review_triggered": 0,
        "evidence_requests": 0,
        "contradictions": 0,
        "fact_guards": 0,
    }
    tier_calls: dict[str, int] = {}
    total_fallbacks = 0

    for row in rows:
        tr = row.get("trajectory")
        if not isinstance(tr, dict):
            continue
        g = tr.get("guardrails") or {}
        if g.get("out_of_scope"):
            guardrail_hits["out_of_scope"] += 1
        if g.get("human_review_triggered"):
            guardrail_hits["human_review_triggered"] += 1
        if int(g.get("evidence_requests_count") or 0) > 0:
            guardrail_hits["evidence_requests"] += 1
        if int(g.get("contradictions_count") or 0) > 0:
            guardrail_hits["contradictions"] += 1
        if int(g.get("fact_guards_count") or 0) > 0:
            guardrail_hits["fact_guards"] += 1

        llm_info = tr.get("llm") or {}
        total_fallbacks += int(llm_info.get("fallbacks") or 0)
        for tier_name, bucket in (llm_info.get("by_tier") or {}).items():
            if isinstance(bucket, dict):
                tier_calls[tier_name] = tier_calls.get(tier_name, 0) + int(bucket.get("calls") or 0)

    return {
        "total": total,
        "passed": passed,
        "pass_rate": round(passed / total, 4) if total else 0.0,
        "trajectory_passed": trace_passed,
        "trajectory_pass_rate": round(trace_passed / total, 4) if total else 0.0,
        "latency_avg_s": avg_s,
        "latency_p95_s": p95_s,
        "guardrail_hits": guardrail_hits,
        "tier_calls": tier_calls,
        "total_fallbacks": total_fallbacks,
    }
