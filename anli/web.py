"""最小可用的 Web 界面：三栏布局 + 阶段进度流。

设计取舍：进度推送用 SSE，而不是 WebSocket。
本场景只需要服务端单向推事件（阶段、工具调用、核验结果），
SSE 更简单，不需要心跳与重连管理；需要双向交互时再升级到 WebSocket。
"""

from __future__ import annotations

import json
import os
import queue
import re
import secrets
import math
from http.cookies import SimpleCookie, CookieError
import threading
import uuid
import webbrowser
import base64
from dataclasses import asdict
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .events import Event
from . import __version__
from .evidence_chain import QUALITY_QUESTIONS
from .intake import extract_expectation
from .llm import LLMClient, candidate_env_files
from .llm_intake import build_profile_llm
from .materials import load_facts, parse_material
from .workspace import WorkStore, changes_between
from .case_review import CaseReviewService
from .case_search import search as search_cases
from .external_sources import ExternalSources
from .models import Role, TaskState
from .orchestrator import Orchestrator
from .published_cases import PublishedCaseStore
from .standards import StandardsStore
from .exporter import build_csv_export, export_model_from_record, export_model_from_view, render_markdown
from .docx_export import build_docx
from urllib.parse import parse_qs, quote as _urlquote, urlparse
from .paths import resource_path, user_root
from .retrieval_flk import LawSourceChecker
from .regions import DEFAULT_REGION, REGIONS, normalize_region
from .scope import detect_out_of_scope
from .scenarios import (
    car_accident_description,
    car_accident_files,
    consumption_description,
    consumption_files,
)
from .state import StateStore
from .stores import CaseStore, LawStore
from .collection import CollectionService
from .paths import bundle_root

ROOT = user_root()
DATA = resource_path("data")
WEB = resource_path("web")

SAMPLES = {
    "car": (car_accident_description, car_accident_files),
    "consumption": (consumption_description, consumption_files),
}

TASKS: dict[str, dict] = {}
# 最近一次任务的模型使用结果：用于页面刷新后仍能显示真实状态
# （/api/health 只能判断「有没有配置密钥」，测不出连通性）
LAST_LLM_RUN: dict = {}
MAX_UPLOAD_BYTES = 8 * 1024 * 1024
# 人工补证最多20轮，智能体内部复核轮次仍由Budget分别限制。
MAX_ROUNDS = 20
_INDEX_CACHE: dict[str, str] = {}
_COLLECTION_SERVICE = None
TASK_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,40}$")


def collection_service():
    global _COLLECTION_SERVICE
    if _COLLECTION_SERVICE is None or _COLLECTION_SERVICE.root != ROOT:
        _COLLECTION_SERVICE = CollectionService(ROOT, bundle_root())
    return _COLLECTION_SERVICE


# ------------------------------------------------------------------ 本地服务安全
MAX_BODY_BYTES = 16 * 1024 * 1024   # 请求体总量上限（与上传上限同量级）
MAX_TASKS = 200                      # 进程内最多任务数（每条压着完整报告全文）

_ACCESS_TOKEN = secrets.token_urlsafe(32)   # 启动时一次性生成，进程结束即失效
_ALLOWED_ORIGIN_HOSTS = {"127.0.0.1", "localhost", "[::1]", "::1"}


def _token_matches(supplied: str) -> bool:
    return secrets.compare_digest(supplied or "", _ACCESS_TOKEN)


def _origin_allowed(origin: str, port: int | None = None) -> bool:
    """来源必须是本机正在监听的端口；拒绝 opaque/null 来源。"""
    if not origin:
        return True
    try:
        parts = urlparse(origin)
        expected = port if port is not None else int(os.environ.get("ANLI_PORT", "8765"))
        return (parts.scheme == "http" and parts.hostname in _ALLOWED_ORIGIN_HOSTS
                and (parts.port or 80) == expected and not parts.username
                and not parts.password and not parts.path and not parts.query and not parts.fragment)
    except ValueError:
        return False


def _remember_task(task_id: str, entry: dict) -> dict:
    """登记任务并淘汰最旧副本，只留 MAX_TASKS 条；磁盘检查点不受影响。"""
    TASKS[task_id] = entry
    while len(TASKS) > MAX_TASKS:
        oldest = next(iter(TASKS))
        if oldest == task_id:
            break
        TASKS.pop(oldest, None)
    return entry


def _split_task_path(path: str) -> tuple[str, str] | None:
    """把 /api/tasks/<任务号>[/<动作>] 拆成 (任务号, 动作)；形态不对返回 None。

    任务号会被拼进 state/ 文件名、内存字典与上传目录名，一律先过白名单。
    校验放在 do_GET / do_POST 分发处：新增端点自动受保护。
    """
    tail = path[len("/api/tasks/"):]
    if "/" in tail:
        task_id, _, action = tail.partition("/")
        if "/" in action:
            return None
    else:
        task_id, action = tail, ""
    if not TASK_ID_PATTERN.match(task_id or ""):
        return None
    return task_id, action




def build_view(record, report: str = "", error: str = "") -> dict:
    """把任务结果整理成前端要的结构；检查点也存这一份，重启后可恢复。"""

    # 转人工且用户还没确认时，行动方案不能出现在返回结果里（闸门要真的挡住）
    human_pending = bool(
        record and record.extra.get("human_review") and not record.extra.get("approved")
    )
    # 超出覆盖范围（刑事/行政）：连「民事分析」的字段都不返回。
    # 之前这里会把「案由：一般民事纠纷 / 责任比例：100% / 争议焦点」这类民事分析
    # 一起发给前端，等于对刑事案件做了民事分析，既没意义也踩红线。
    out_of_scope = bool(record and record.extra.get("out_of_scope"))
    profile_extra = (record.profile.extra or {}) if record and record.profile else {}
    from .exporter import report_sections
    from .presentation import decision_fields
    return {
        "code": 0,
        "state": record.state.value,
        "role": record.role.value,
        "error": error or (record.extra.get("error", "") if record else ""),
        "summary": record.extra.get("summary", "") if record else "",
        "decision": decision_fields(record),
        "report_sections": report_sections(record),
        "strategies": []
        if human_pending or out_of_scope
        else [
            asdict(item) for item in (record.extra.get("strategies") or [])
        ]
        if record
        else [],
        "assessment": asdict(record.assessment)
        if record and record.assessment and not out_of_scope
        else None,
        "item_findings": [
            asdict(item)
            for item in (record.profile.item_findings if record and record.profile else [])
        ]
        if not out_of_scope
        else [],
        "understanding": {
            "cause": record.profile.cause,
            "cause_review": profile_extra.get('cause_review', {}),
            "region": record.profile.region or DEFAULT_REGION,
            "responsibility_ratio": None if profile_extra.get("responsibility_review", {}).get("ratio", 1) is None else record.profile.responsibility_ratio,
            "responsibility_review": profile_extra.get("responsibility_review", {}),
            "claim_items": record.profile.claim_items,
            "claimed_items": {
                item.item: item.claimed for item in (record.profile.item_findings or [])
            },
            "evidence": record.profile.evidence_sources,
            "timeline": record.profile.timeline,
            "disputed_points": record.profile.disputed_points,
        }
        if record and record.profile and not out_of_scope
        else None,
        "evidence_request": record.extra.get("evidence_request", [])
        if record and not out_of_scope
        else [],
        "law_sources": record.extra.get("law_sources", []) if record else [],
        "official_cases": record.extra.get("official_cases", []) if record else [],
        "evidence_sufficiency": record.extra.get("evidence_sufficiency")
        if record
        else None,
        # 上传材料的正文解析结果：哪些真的读到了、哪些读不到、为什么
        "materials": profile_extra.get("material_facts", []) if not out_of_scope else [],
        "unrecognized_claims": profile_extra.get("unrecognized_claims", []) if not out_of_scope else [],
        "material_summary": profile_extra.get("material_summary", {}) if not out_of_scope else {},
        "facts": profile_extra.get('facts', []) if not out_of_scope else [],
        "unquantified_items": profile_extra.get('unquantified_items', []) if not out_of_scope else [],
        "editable_description": record.profile.description if record and record.profile and not out_of_scope else '',
        "case_outline": profile_extra.get('case_outline', {}) if not out_of_scope else {},
        "fact_guards": profile_extra.get('fact_guards', []) if not out_of_scope else [],
        "contradictions": profile_extra.get('contradictions', []) if not out_of_scope else [],
        "insurance": profile_extra.get('insurance') if not out_of_scope else None,
        "fraud_review": profile_extra.get('fraud_review') if not out_of_scope else None,
        "issues": record.extra.get('issues', []) if record and not out_of_scope else [],
        "issue_debate": record.extra.get('issue_debate', []) if record and not out_of_scope else [],
        "supplement_changes": record.extra.get('supplement_changes') if record and not out_of_scope else None,
        "external_results": record.extra.get('external_results', []) if record and not out_of_scope else [],
        # 对外发送前的脱敏说明（哪些个人信息被打码）
        "redaction_note": profile_extra.get("redaction_note", "") if record else "",
        "sent_raw_text": bool(profile_extra.get("sent_raw_text")) if record else False,
        "intake_source": record.extra.get("intake_source", "") if record else "",
        "llm_status": record.extra.get("llm_status", "") if record else "",
        "llm_status_text": record.extra.get("llm_status_text", "") if record else "",
        "llm_calls": record.extra.get("llm_calls", 0) if record else 0,
        "llm_failures": record.extra.get("llm_failures", 0) if record else 0,
        "llm_retries": record.extra.get("llm_retries", 0) if record else 0,
        "llm_last_failure": record.extra.get("llm_last_failure", "") if record else "",
        # 逐次调用明细（环节 / 耗时 / token）：与成本行同源，供留痕核对
        "llm_call_log": record.extra.get("llm_call_log", []) if record else [],
        # 成本与耗时：结论摘要末尾已含同一句话，这里再给一份结构化数据
        "cost": record.extra.get("cost") or {} if record else {},
        "report": report,
        "findings": [dict(asdict(item), id=item.finding_id) for item in record.findings] if record else [],
        "citations": [asdict(item) for item in record.citations] if record else [],
        "human_review": record.extra.get("human_review", []) if record else [],
        "human_channels": record.extra.get("human_channels", []) if record else [],
        "out_of_scope": (record.extra.get("out_of_scope") or None) if record else None,
        "revisions": record.extra.get("revisions", []) if record else [],
        # 规划决策留痕：哪些步骤是模型决定的、哪些退回了规则版
        "planning_decisions": record.extra.get("planning_decisions", []) if record else [],
        "rounds": record.extra.get("rounds", []) if record else [],
        "max_rounds": MAX_ROUNDS,
        "approved": bool(record.extra.get("approved")) if record else False,
    }


def render_index() -> str:
    """把 Bootstrap 样式内联进页面。

    之前用外链，浏览器一旦在服务重启的瞬间请求样式就会失败，
    整页变成裸 HTML。内联之后页面不再有第二个请求，样式不可能丢。
    """

    path = WEB / "index.html"
    mtime = path.stat().st_mtime
    if _INDEX_CACHE.get("mtime") == mtime and "html" in _INDEX_CACHE:
        return _INDEX_CACHE["html"]
    html = path.read_text(encoding="utf-8")
    link = '<link rel="stylesheet" href="/vendor/bootstrap.min.css">'
    css_path = WEB / "vendor" / "bootstrap.min.css"
    if link in html and css_path.exists():
        css = css_path.read_text(encoding="utf-8")
        html = html.replace(link, "<style>\n" + css + "\n</style>")
    _INDEX_CACHE["html"] = html
    _INDEX_CACHE["mtime"] = mtime
    return html


def _build_orchestrator(
    on_event, llm=None, llm_configured: bool | None = None
) -> Orchestrator:
    # 官方库核对：离线环境用 ANLI_DISABLE_WEB=1 关掉，此时干脆不注册该工具
    checker = None
    if os.environ.get("ANLI_DISABLE_WEB") != "1":
        checker = LawSourceChecker(cache_path=ROOT / "cache" / "law_sources.json")
    orchestrator = Orchestrator(
        law_store=LawStore.load(DATA / "laws.seed.json"),
        case_store=CaseStore.load(
            DATA / "cases.seed.json",
            DATA / "cases.official.json",
            [
                DATA / "real_cases.json",
                ROOT / "state/real_cases.json",
            ],
        ),
        state_store=StateStore(ROOT / "state"),
        llm=llm,
        law_checker=checker,
        llm_configured=llm_configured,
        standards_store=StandardsStore.load(DATA / "standards.json"),
        published_store=collection_service().published_store(PublishedCaseStore.load(DATA / "cases.published.json")),
    )
    orchestrator.subscribe(on_event)
    return orchestrator


def _load_checkpoint(task_id: str) -> dict | None:
    """从落盘的检查点取回前端视图；取不到返回 None。"""

    payload = _load_checkpoint_payload(task_id)
    if not payload:
        return None
    view = payload.get("view")
    return view if isinstance(view, dict) else None


def health_payload() -> dict:
    """健康检查：把「配置层」和「运行层」两个状态一起给出。

    只看「有没有密钥」会自相矛盾：密钥配着但调用全失败时，
    页面会同时显示「大模型已连接」和「已掉线」。所以这里把最近一次真实运行的结果带上，
    运行层优先——最近一次跑失败了，就不要宣称已连接。
    """

    disabled = os.environ.get("ANLI_DISABLE_LLM") == "1"
    llm = None if disabled else LLMClient()
    last = dict(LAST_LLM_RUN) if LAST_LLM_RUN else None
    configured = bool(llm and llm.available)
    if disabled:
        status = "offline"
    elif last and last.get("status") in {"degraded", "offline"}:
        status = last["status"]
    elif last and last.get("status") == "online":
        status = "online"
    elif last and last.get("status") == "skipped":
        # 上次任务是「提前结束、没调模型」：既不是掉线，也还没验证过连通性
        status = "skipped"
    elif configured:
        status = "configured"
    else:
        status = "offline"
    return {
        "code": 0,
        "version": __version__,
        "llm": configured,
        "configured": configured,
        "disabled": disabled,
        "status": status,
        "model": llm.model if llm else "",
        "last_run": last,
        "env_files": [str(item) for item in candidate_env_files()],
        "data_dir": str(user_root()),
        # 本次启动的本地访问令牌：页面取回后放在请求头里。
        "access_token": _ACCESS_TOKEN,
    }


def llm_status_for(
    llm_configured: bool, calls: int, failures: int, stopped_early: bool,
    last_failure: str = "",
) -> tuple[str, str]:
    """判定一次任务的模型使用状态，返回 (status, 说明文字)。

    status 取值：
    - `offline`    未配置密钥 / 已用 ANLI_DISABLE_LLM=1 关闭；
    - `degraded`   发起了调用但有失败；
    - `skipped`    **一次调用都没发起**（流程在调模型之前就结束了，例如超范围拦停、信息不足）；
    - `online`     调用成功且没有失败。

    `skipped` 是这次修的关键：刑事案件、信息不足这类"提前结束"的任务，
    llm_calls 同样是 0，之前被误判成「大模型调用全部失败，已自动退回规则版」，
    于是页面一边显示「大模型已连接」、一边显示「已掉线」，自相矛盾。
    """

    if not llm_configured:
        return "offline", "未连接大模型（未配置密钥或已用 ANLI_DISABLE_LLM=1 关闭），本次为规则版分析"
    if failures:
        text = (
            f"大模型有 {failures} 次调用失败，相关环节已退回规则版；其余 {calls} 次调用正常"
            if calls
            else "大模型调用全部失败，已自动退回规则版分析；请检查密钥、网络或模型名"
        )
        if last_failure:
            text += f"。最近失败原因：{last_failure}"
        return "degraded", text
    if calls == 0:
        return (
            "skipped",
            "本次流程在调用大模型之前就结束了（例如超出覆盖范围或信息不足），未使用大模型",
        )
    return "online", f"大模型版分析（调用 {calls} 次）"


def plan_intake(description: str) -> tuple[bool, str]:
    """开跑前先判断：这次要不要调用大模型做案情理解。

    超范围（刑事/行政）的咨询在分析阶段一定会被拦停，
    那就没必要先花一次模型调用去做案情理解——直接走规则版理解 + 拦停提示。
    这样「本次未调用大模型」这句话从一开始就是真的，不用等跑完才知道。
    """

    scope = detect_out_of_scope(description or "")
    if scope is not None:
        return False, f"判定为{scope.kind}案件，直接在进入分析前拦停，不调用大模型"
    return True, ""


def _load_checkpoint_payload(task_id: str) -> dict | None:
    """取回检查点里保存的整份 payload（视图 + 原始请求参数）。"""

    saved = StateStore(ROOT / "state").load(task_id)
    if not saved:
        return None
    payload = saved.get("payload") or {}
    return payload if isinstance(payload, dict) else None


def _run_task(
    task_id: str,
    description: str,
    evidence_names: list[str],
    role: str,
    expectation: float,
    confirmed_evidence: list[str] | None = None,
    waived_evidence: list[str] | None = None,
    quality_answers: dict[str, list[str]] | None = None,
    region: str = DEFAULT_REGION,
    approved: bool = False,
    request: dict | None = None,
    waive_all: bool = False,
    material_facts: list | None = None,
    fact_reviews: dict | None = None,
) -> None:
    events: queue.Queue = TASKS[task_id]["events"]

    def on_event(event: Event) -> None:
        events.put(event)

    try:
        llm = None
        if os.environ.get("ANLI_DISABLE_LLM") != "1":
            llm = LLMClient()
            if not llm.available:
                llm = None
        # 开跑前先判断这次到底要不要调用大模型（超范围案件不浪费调用）
        configured = llm is not None
        use_llm, skip_reason = plan_intake(description)
        if not use_llm:
            llm = None
        orchestrator = _build_orchestrator(
            on_event, llm=llm, llm_configured=configured
        )
        profile = build_profile_llm(
            description,
            evidence_names,
            llm=llm,
            region=region or DEFAULT_REGION,
            confirmed_evidence=confirmed_evidence or [],
            waived_evidence=waived_evidence or [],
            quality_answers=quality_answers or {},
            waive_all=waive_all,
            material_facts=load_facts(material_facts),
            # 「我」是谁取决于用户选的身份：责任方向的判断依赖它
            role=role,
        )
        profile.extra['fact_reviews'] = dict(fact_reviews or {})
        if skip_reason:
            profile.extra["intake_note"] = skip_reason
        elif llm is not None:
            # 「这次会调用大模型」在开跑瞬间就已经确定，直接告诉前端，不等第一次调用返回
            orchestrator.bus.emit(
                "llm_state",
                task_id,
                {"status": "calling", "text": "本次将调用大模型理解案情"},
            )
        if not expectation:
            expectation = profile.extra.get("expectation") or extract_expectation(description)
        record = orchestrator.run(
            task_id=task_id,
            role=Role(role),
            profile=profile,
            expectation=expectation,
            approved=approved,
        )
        # 把对话历史挂到结果上：前端要显示「我提交了什么」，检查点也要能恢复
        record.extra["rounds"] = [dict(item) for item in TASKS[task_id].get("rounds", [])]
        # 记录这次到底是「大模型版」「规则版」「提前结束没用模型」还是「配置了但没调通」
        calls = int(record.extra.get("llm_calls") or 0)
        failures = int(record.extra.get("llm_failures") or 0)
        status, status_text = llm_status_for(
            llm_configured=bool(record.extra.get("llm_configured", llm is not None)),
            calls=calls,
            failures=failures,
            last_failure=str(record.extra.get("llm_last_failure") or ""),
            stopped_early=bool(record.extra.get("out_of_scope"))
            or record.state == TaskState.NEEDS_HUMAN,
        )
        record.extra["llm_status"] = status
        record.extra["llm_status_text"] = status_text
        LAST_LLM_RUN.update(
            {
                "status": record.extra["llm_status"],
                "text": record.extra["llm_status_text"],
                "calls": calls,
                "failures": failures,
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        )
        TASKS[task_id]["record"] = record
        TASKS[task_id]["report"] = orchestrator.render_report(record)
        previous = TASKS[task_id].pop('previous_view', None)
        if previous:
            record.extra['supplement_changes'] = changes_between(previous, build_view(record))
        # 检查点存一份前端视图：服务重启后仍能取回这次任务的结果
        try:
            StateStore(ROOT / "state").save(
                task_id,
                record.state,
                {
                    "view": build_view(record, TASKS[task_id]["report"]),
                    "request": request or {},
                },
            )
        except OSError:
            pass
    except Exception as exc:  # noqa: BLE001 - 后台线程异常必须可见
        TASKS[task_id]["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        events.put(None)


def _start_task(
    task_id: str,
    description: str,
    evidence_names: list[str],
    role: str,
    expectation: float,
    confirmed_evidence: list[str] | None = None,
    waived_evidence: list[str] | None = None,
    quality_answers: dict[str, list[str]] | None = None,
    region: str = DEFAULT_REGION,
    approved: bool = False,
    waive_all: bool = False,
    material_facts: list | None = None,
    fact_reviews: dict | None = None,
) -> None:
    """启动（或重启）一次分析，重置事件队列供前端重新订阅。"""

    if TASKS[task_id].get('record'):
        TASKS[task_id]['previous_view'] = build_view(TASKS[task_id]['record'])
    TASKS[task_id]["events"] = queue.Queue()
    TASKS[task_id]["record"] = None
    TASKS[task_id]["report"] = ""
    request = {
        "description": description,
        "evidence_names": evidence_names,
        "role": role,
        "expectation": expectation,
        "region": region or DEFAULT_REGION,
        "approved": bool(approved),
        "waive_all": bool(waive_all),
        "confirmed_evidence": list(confirmed_evidence or []),
        "waived_evidence": list(waived_evidence or []),
        "quality_answers": {
            key: list(value) for key, value in (quality_answers or {}).items()
        },
        # 材料正文解析结果随请求进检查点：补交轮次直接复用，不重复解析
        "material_facts": [dict(item) for item in (material_facts or [])],
        "fact_reviews": dict(fact_reviews or {}),
    }
    TASKS[task_id]["request"] = request
    # 第 1 轮 = 初次提交；后续轮次由补交接口追加，避免重复计数
    rounds = TASKS[task_id].setdefault("rounds", [])
    if not rounds:
        rounds.append(
            {
                "round": 1,
                "message": description,
                "files": list(evidence_names),
                "confirmed": list(confirmed_evidence or []),
                "region": region or DEFAULT_REGION,
                "role": role,
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        )
    threading.Thread(
        target=_run_task,
        args=(
            task_id,
            description,
            evidence_names,
            role,
            expectation,
            list(confirmed_evidence or []),
            list(waived_evidence or []),
            {key: list(value) for key, value in (quality_answers or {}).items()},
            region or DEFAULT_REGION,
            bool(approved),
            request,
            bool(waive_all),
            list(material_facts or []),
            dict(fact_reviews or {}),
        ),
        daemon=True,
    ).start()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:  # noqa: A002 - 保持安静
        return

    # ------------------------------------------------------------------ GET
    def _reject(self, code: int, msg: str) -> None:
        self.close_connection = True
        self._json({"code": code, "msg": msg}, status=code)

    def _cors_headers(self) -> None:
        origin = self.headers.get("Origin")
        if origin and _origin_allowed(origin, self.server.server_port):
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Vary", "Origin")
        # 不回显任意来源：否则跨站可读本服务响应

    def _origin_from_headers(self) -> bool:
        origin = self.headers.get("Origin")
        if not origin:
            return True   # 同源 fetch 通常不带 Origin
        return _origin_allowed(origin, self.server.server_port)

    def _need_token_for(self, path: str) -> bool:
        """所有 API 数据接口要求会话认证，健康检查负责本机客户端引导。"""
        if not path.startswith("/api/"):
            return False
        if path == "/api/health":
            return False
        return True

    def _guard(self, need_token: bool = True) -> bool:
        if not self._origin_from_headers():
            self._reject(403, "跨站请求已拒绝")
            return False
        if need_token:
            supplied = self.headers.get("X-Anli-Token") or ""
            if not supplied:
                try:
                    cookie = SimpleCookie(self.headers.get("Cookie") or "")
                    name = f"anli_session_{self.server.server_port}"
                    supplied = cookie[name].value if name in cookie else ""
                except CookieError:
                    supplied = ""
            if not _token_matches(supplied):
                self._reject(403, "缺少或错误的本地访问令牌")
                return False
        return True

    def _session_cookie(self) -> None:
        self.send_header("Set-Cookie", f"anli_session_{self.server.server_port}={_ACCESS_TOKEN}; Path=/; HttpOnly; SameSite=Strict")

    def _read_json_body(self) -> dict | None:
        body = self._read_body()
        if body is None:
            return None
        try:
            payload = json.loads(body or b"{}")
            if not isinstance(payload, dict):
                raise ValueError("请求体必须是 JSON 对象")
            for field in ("description", "note", "role", "region"):
                if field in payload and not isinstance(payload[field], str):
                    raise ValueError()
            for field in ("files", "file_names", "confirmed", "waived"):
                if field in payload and not isinstance(payload[field], list):
                    raise ValueError()
            if any(not isinstance(f, dict) for f in payload.get("files", [])):
                raise ValueError()
            if "quality" in payload and (not isinstance(payload["quality"], dict)
                    or any(not isinstance(v, list) for v in payload["quality"].values())):
                raise ValueError()
            return payload
        except ValueError:
            self._reject(400, "请求体必须是合法 JSON 对象")
            return None

    def _read_body(self) -> bytes | None:
        """带上限的请求体读取；超限直接 413，不给解析机会。"""
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except (TypeError, ValueError):
            self._reject(400, "Content-Length 非法")
            return None
        if length > MAX_BODY_BYTES:
            self._reject(413, f"请求体超过 {MAX_BODY_BYTES // (1024 * 1024)}MB 限制")
            return None
        if length < 0:
            self._reject(400, "Content-Length 非法")
            return None
        if length == 0:
            return b""
        try:
            return self.rfile.read(length)
        except Exception:  # noqa: BLE001
            self._reject(400, "请求体读取失败")
            return None

    def do_GET(self) -> None:  # noqa: N802
        if not self._guard(need_token=self._need_token_for(self.path.split("?")[0])):
            return
        path = self.path.split("?")[0]
        if path in ("/", "/index.html"):
            self._send_text(render_index(), "text/html; charset=utf-8")
        elif path.startswith("/vendor/"):
            self._send_vendor(path[len("/vendor/") :])
        elif path == "/api/samples":
            self._json(
                {
                    "code": 0,
                    "samples": [
                        {
                            "key": key,
                            "description": description_factory(),
                            "files": files_factory(),
                        }
                        for key, (description_factory, files_factory) in SAMPLES.items()
                    ],
                }
            )
        elif path == "/api/health":
            self._json(health_payload())
        elif path == "/api/evidence-schema":
            self._json({"code": 0, "schema": QUALITY_QUESTIONS})
        elif path == "/api/regions":
            self._json({"code": 0, "default": DEFAULT_REGION, "regions": REGIONS})
        elif path == "/api/collection":
            self._json({'code': 0, **collection_service().overview()})
        elif path == "/api/library":
            params = parse_qs(urlparse(self.path).query)
            try:
                lower = int(params['year_from'][0]) if params.get('year_from') else None
                upper = int(params['year_to'][0]) if params.get('year_to') else None
                rows = search_cases(collection_service().records(), params.get('q', [''])[0], params.get('cause', [''])[0], params.get('region', [''])[0], params.get('court', [''])[0], lower, upper, params.get('stage', [''])[0])
                self._json({'code': 0, 'cases': rows})
            except ValueError as error:
                self._json({'code':400, 'msg':str(error)}, status=400)
        elif path == '/api/case-review':
            records = CaseReviewService(ROOT/'state').list()
            self._json({'code': 0, 'records': records})
        elif path == '/api/external-sources':
            self._json({'code': 0, 'sources': ExternalSources(ROOT).status()})
        elif path == '/api/history':
            paths = sorted((ROOT/'state').glob('*.json'), key=lambda p: p.stat().st_mtime, reverse=True)[:60]
            history = []
            for item in paths:
                saved = StateStore(ROOT/'state').load(item.stem)
                view = ((saved or {}).get('payload') or {}).get('view') or {}
                if view:
                    history.append({'task_id': item.stem, 'state': view.get('state'),
                                    'cause': (view.get('understanding') or {}).get('cause', '未分类'),
                                    'summary': str(view.get('summary', ''))[:120]})
            self._json({'code': 0, 'history': history})
        elif path == "/api/library/download":
            archive = DATA / 'collected_sources_seed.zip'
            if archive.is_file():
                self._send_file(archive, 'application/zip')
            else:
                self._json({'code': 404, 'msg': '原文数据包不存在'}, status=404)
        elif path.startswith('/api/collection/'):
            job_id = path.split('/')[3]
            job = collection_service().job(job_id)
            if job is None:
                self._json({'code': 404, 'msg': '采集任务不存在'}, status=404)
            elif path.endswith('/download'):
                archive = collection_service().jobs / job_id / 'sources.zip'
                if archive.is_file():
                    self._send_file(archive, 'application/zip')
                else:
                    self._json({'code': 404, 'msg': '数据包尚未生成'}, status=404)
            else:
                self._json({'code': 0, **job})
        elif path.startswith("/api/tasks/"):
            parsed = _split_task_path(path)
            if parsed is None:
                self._json({"code": 400, "msg": "非法任务号"}, status=400)
                return
            task_id, action = parsed
            if action == "stream":
                self._stream(task_id)
            elif action == "export":
                self._export(task_id)
            elif action == "":
                self._task(task_id)
            elif action == 'workspace':
                self._workspace(task_id)
            elif action == 'material':
                self._material_download(task_id)
            else:
                self._json({"code": 404, "msg": "未找到"}, status=404)
            return
        else:
            self._json({"code": 404, "msg": "未找到"}, status=404)

    # ------------------------------------------------------------------ POST
    def do_POST(self) -> None:  # noqa: N802
        if not self._guard():
            return
        path = self.path.split("?")[0]
        if path == '/api/collection':
            origin = self.headers.get('Origin')
            if origin and urlparse(origin).netloc != self.headers.get('Host'):
                self._json({'code': 403, 'msg': '请从本地工作台启动采集'}, status=403)
                return
            try:
                length = int(self.headers.get('Content-Length') or 0)
                if not 0 < length <= 4096:
                    raise ValueError('请求过大或为空')
                payload = json.loads(self.rfile.read(length))
                if not isinstance(payload, dict) or not isinstance(payload.get('refresh', False), bool):
                    raise ValueError('采集参数无效')
                job = collection_service().start(payload.get('sources'), payload.get('mode', 'auto'), payload.get('refresh', False))
            except (ValueError, TypeError) as error:
                self._json({'code': 400, 'msg': str(error)}, status=400)
                return
            self._json({'code': 0, **job}, status=202)
            return
        path = self.path.split("?")[0]
        if path == '/api/case-review' or path.startswith('/api/case-review/'):
            payload = self._read_json_body()
            if payload is None:
                return
            try:
                service = CaseReviewService(ROOT/'state')
                data = service.submit(payload) if path == '/api/case-review' else service.verify(path.split('/')[3], payload)
                self._json({'code': 0, 'record': data})
            except (ValueError, TypeError, AttributeError) as error:
                self._json({'code': 400, 'msg': str(error)}, status=400)
            return
        if path.startswith('/api/collection/') and path.endswith('/resume'):
            try:
                self._json({'code': 0, **collection_service().resume(path.split('/')[3])}, status=202)
            except ValueError as error:
                self._json({'code': 400, 'msg': str(error)}, status=400)
            return
        if path.startswith("/api/tasks/"):
            parsed = _split_task_path(path)
            if parsed is None:
                self._json({"code": 400, "msg": "非法任务号"}, status=400)
                return
            task_id, action = parsed
            if action == 'workspace':
                self._workspace(task_id, save=True)
                return
            if action == "evidence":
                self._continue_with_evidence(task_id)
                return
            if action == "approve":
                self._approve(task_id)
                return
            self._json({"code": 404, "msg": "未找到"}, status=404)
            return
        if path != "/api/tasks":
            self._json({"code": 404, "msg": "未找到"}, status=404)
            return
        payload = self._read_json_body()
        if payload is None:
            return
        if not isinstance(payload.get("description", ""), str):
            self._reject(400, "案情描述必须是文本")
            return
        description = (payload.get("description") or "").strip()
        file_names = payload.get("file_names") or []
        files = payload.get("files") or []
        role = payload.get("role", Role.CLAIMANT.value)
        try:
            expectation = float(payload.get("expectation") or 0)
            if not math.isfinite(expectation) or expectation < 0:
                raise ValueError()
        except (TypeError, ValueError):
            self._reject(400, "金额必须是非负有限数值")
            return
        region = normalize_region((payload.get("region") or "")[:20])
        if role not in {item.value for item in Role}:
            self._json({"code": 400, "msg": "未知身份"}, status=400)
            return
        if not description:
            self._json({"code": 400, "msg": "请先描述你的纠纷"}, status=400)
            return

        task_id = uuid.uuid4().hex[:12]
        _remember_task(task_id, {"events": queue.Queue(), "record": None, "report": ""})
        saved = self._save_uploads(task_id, files)
        if saved.get("error"):
            self._json({"code": 400, "msg": saved["error"]}, status=400)
            return
        evidence_names = list(file_names) + list(saved.get("names") or [])
        confirmed = [str(name) for name in (payload.get("confirmed") or [])]
        waived = [str(name) for name in (payload.get("waived") or [])]
        quality = {
            str(name): [str(answer) for answer in (answers or [])]
            for name, answers in (payload.get("quality") or {}).items()
        }
        _start_task(
            task_id,
            description,
            evidence_names,
            role,
            expectation,
            confirmed,
            waived,
            quality,
            region,
            material_facts=list(saved.get("facts") or []),
        )
        self._json({"code": 0, "task_id": task_id})

    def _approve(self, task_id: str) -> None:
        """用户确认风险后继续：重跑一次，这次不再被转人工闸门拦住。"""

        task = TASKS.get(task_id)
        out_of_scope = False
        if task and "request" in task:
            record = task.get("record")
            out_of_scope = bool(record is not None and record.extra.get("out_of_scope"))
        else:
            # 服务重启后内存里没有任务：从检查点取回原始请求参数继续跑
            payload = _load_checkpoint_payload(task_id)
            request = (payload or {}).get("request")
            view = (payload or {}).get("view") or {}
            if not request:
                self._json({"code": 404, "msg": "任务不存在"}, status=404)
                return
            out_of_scope = bool(view.get("out_of_scope"))
            task = _remember_task(
                task_id,
                {
                    "events": queue.Queue(),
                    "record": None,
                    "report": "",
                    "request": request,
                },
            )
        if out_of_scope:
            self._json(
                {"code": 400, "msg": "该案情超出覆盖范围，不能继续分析"}, status=400
            )
            return
        payload = self._read_json_body()
        if payload is None:
            return
        request = dict(task["request"])
        task['previous_view'] = build_view(task['record']) if task.get('record') else {}
        request["approved"] = True
        note = (payload.get("note") or "").strip()
        if note:
            request["description"] = f"{request['description']}\n补充说明：{note}"
        _start_task(task_id, **request)
        self._json({"code": 0, "task_id": task_id})

    def _continue_with_evidence(self, task_id: str) -> None:
        """用户补交材料后，带着更完整的证据链重算一次。"""

        task = TASKS.get(task_id)
        if not task:
            checkpoint = _load_checkpoint_payload(task_id)
            if checkpoint and checkpoint.get('request') and checkpoint.get('view'):
                view = checkpoint['view']
                task = _remember_task(task_id, {'events': queue.Queue(), 'record': None, 'report': view.get('report', ''),
                    'request': checkpoint['request'], 'rounds': list(view.get('rounds') or []), 'previous_view': view, 'restored': True})
        if not task or "request" not in task:
            self._json({"code": 404, "msg": "任务不存在"}, status=404)
            return
        if task.get('record') is None and not task.get('restored'):
            self._json({'code':409, 'msg':'本轮仍在分析，请完成后再补充，避免覆盖进行中的任务'}, status=409)
            return
        rounds = task.get("rounds") or []
        if len(rounds) >= MAX_ROUNDS:
            self._json(
                {
                    "code": 400,
                    "msg": f"已经补交 {len(rounds) - 1} 轮，达到上限（{MAX_ROUNDS - 1} 轮）。"
                    "如仍有新材料，请新建一次咨询。",
                },
                status=400,
            )
            return
        payload = self._read_json_body()
        if payload is None:
            return
        from .fact_review import validate_reviews
        current_view = build_view(task['record']) if task.get('record') else task.get('previous_view', {})
        try:
            reviews = validate_reviews(payload.get('fact_reviews', {}), {f['id'] for f in current_view.get('facts', [])})
            replacement = payload.get('replacement_description')
            if replacement is not None and (not isinstance(replacement, str) or not replacement.strip() or len(replacement)>12000):
                raise ValueError('修改后的案情需为1至12000字的文本')
        except ValueError as error:
            self._json({'code':400, 'msg':str(error)}, status=400)
            return
        saved = self._save_uploads(task_id, payload.get("files") or [])
        if saved.get("error"):
            self._json({"code": 400, "msg": saved["error"]}, status=400)
            return
        request = dict(task["request"])
        request['fact_reviews'] = {**request.get('fact_reviews', {}), **reviews}
        if replacement is not None:
            request['description'] = replacement.strip()
        request["evidence_names"] = list(request.get("evidence_names") or []) + list(
            saved.get("names") or []
        )
        # 新材料解析结果并进已有结果（按文件名去重），补交轮次不重复解析旧材料
        existing_facts = list(request.get("material_facts") or [])
        known_names = {str(item.get("name")) for item in existing_facts}
        for fact in saved.get("facts") or []:
            # 同名新材料也保留：旧文件并未被覆盖，不能仅按用户文件名丢弃解析结果。
            existing_facts.append(fact)
        request["material_facts"] = existing_facts
        confirmed = list(request.get("confirmed_evidence") or []) + [
            str(name) for name in (payload.get("confirmed") or [])
        ]
        request["confirmed_evidence"] = sorted(set(confirmed))
        merged_quality = {
            str(key): list(value)
            for key, value in (request.get("quality_answers") or {}).items()
        }
        for name, answers in (payload.get("quality") or {}).items():
            existing = set(merged_quality.get(str(name)) or [])
            merged_quality[str(name)] = sorted(
                existing | {str(item) for item in (answers or [])}
            )
        request["quality_answers"] = merged_quality
        if payload.get("waive_all"):
            # 用户明确表示拿不出材料：把上次列出的缺口全部标记为「无法提供」
            request["waive_all"] = True
            record = task.get("record")
            gaps: list[str] = []
            if record is not None:
                for item in record.extra.get("evidence_request") or []:
                    gaps.extend(str(name) for name in (item.get("missing") or []))
            request["waived_evidence"] = sorted(
                set(list(request.get("waived_evidence") or []) + gaps)
            )
        note = (payload.get("note") or payload.get("message") or "").strip()
        if note:
            request["description"] = f"{request['description']}\n补充说明：{note}"
        rounds.append(
            {
                "round": len(rounds) + 1,
                "message": note,
                "files": list(saved.get("names") or []),
                "confirmed": [str(name) for name in (payload.get("confirmed") or [])],
                "waived": bool(payload.get("waive_all")),
                "fact_reviews": reviews,
                "replaced_description": replacement is not None,
                "previous_description": task['request']['description'] if replacement is not None else '',
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            }
        )
        task["rounds"] = rounds
        task.pop('restored', None)
        _start_task(task_id, **request)
        self._json({"code": 0, "task_id": task_id})

    def _save_uploads(self, task_id: str, files: list) -> dict:
        """把用户上传的材料落盘，并**立刻读一遍正文**。

        以前这里只返回文件名，正文从未被打开（P0-4）。
        现在落盘后当场解析：证据识别用正文里的线索，金额还要跟用户自述对一遍。
        客户端可以只报名单（字符串）：只登记不落盘，自然也无正文可读。
        """

        if not files:
            return {}
        upload_dir = ROOT / "cases" / task_id / "uploads"
        upload_dir.mkdir(parents=True, exist_ok=True)
        names: list[str] = []
        facts: list[dict] = []
        total = 0
        for item in files:
            # 客户端可以只报名单（字符串），也可以带内容（{name, data}）；
            # 字符串以外的非字典写法按「只有文件名」处理，不能让它把请求打崩
            if isinstance(item, dict):
                name = str(item.get("name") or "材料")
                data = item.get("data") or ""
            else:
                name, data = str(item or "材料"), ""
            if not data:
                names.append(name)
                continue
            try:
                raw = base64.b64decode(data, validate=False)
            except Exception:  # noqa: BLE001
                return {"error": f"材料 {name} 解析失败"}
            total += len(raw)
            if total > MAX_UPLOAD_BYTES:
                return {"error": "上传材料总体积超过 8MB 限制"}
            upload_id = uuid.uuid4().hex
            suffix = Path(name).suffix.lower()
            suffix = suffix if re.fullmatch(r'\.[a-z0-9]{1,10}', suffix) else '.bin'
            target = upload_dir / (upload_id+suffix)
            target.write_bytes(raw)
            names.append(name)
            parsed = parse_material(target, name)
            parsed.upload_id, parsed.storage_name = upload_id, target.name
            facts.append(parsed.to_dict())
        return {"names": names, "facts": facts}

    def _material_download(self, task_id):
        material_id = parse_qs(urlparse(self.path).query).get('id', [''])[0]
        if not re.fullmatch(r'[0-9a-f]{32}', material_id):
            self._json({'code':400, 'msg':'材料编号无效'}, status=400)
            return
        task = TASKS.get(task_id) or {}
        request = task.get('request') or (_load_checkpoint_payload(task_id) or {}).get('request', {})
        material = next((f for f in request.get('material_facts', []) if f.get('upload_id') == material_id), None)
        storage = material.get('storage_name', '') if material else ''
        if not re.fullmatch(re.escape(material_id)+r'\.[a-z0-9]{1,10}', storage):
            self._json({'code':404, 'msg':'材料不属于本任务或原文件索引缺失'}, status=404)
            return
        directory = (ROOT/'cases'/task_id/'uploads').resolve()
        path = (directory/storage).resolve()
        if path.parent != directory or not path.is_file():
            self._json({'code':404, 'msg':'原文件已不在本机目录'}, status=404)
            return
        raw = path.read_bytes()
        self.send_response(200)
        self.send_header('Content-Type', 'application/octet-stream')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Disposition', "attachment; filename=material.bin; filename*=UTF-8''"+_urlquote(str(material['name'])))
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    # ------------------------------------------------------------------ 内部
    def _workspace(self, task_id, save=False):
        task = TASKS.get(task_id) or {}
        saved = StateStore(ROOT/'state').load(task_id) or {}
        view = build_view(task['record'], task.get('report', '')) if task.get('record') else (saved.get('payload') or {}).get('view')
        if not view:
            self._json({'code': 404, 'msg': '任务不存在'}, status=404)
            return
        store = WorkStore(ROOT/'state/workspaces')
        try:
            if save:
                payload = self._read_json_body()
                if payload is None:
                    return
                data = store.save(task_id, payload, view.get('report', ''), view.get('strategies', []))
            else:
                data = store.load(task_id, view.get('report', ''), view.get('strategies', []))
            self._json({'code': 0, **data})
        except FileExistsError as error:
            self._json({'code': 409, 'msg': str(error)}, status=409)
        except ValueError as error:
            self._json({'code': 400, 'msg': str(error)}, status=400)

    def _stream(self, task_id: str) -> None:
        task = TASKS.get(task_id)
        if not task:
            self._json({"code": 404, "msg": "任务不存在"}, status=404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()
        events: queue.Queue = task["events"]
        while True:
            event = events.get()
            if event is None:
                break
            chunk = (
                f"event: {event.type}\n"
                f"data: {json.dumps(event.payload, ensure_ascii=False)}\n\n"
            )
            try:
                self.wfile.write(chunk.encode("utf-8"))
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                return

    def _export(self, task_id: str) -> None:
        """导出交付物（默认 Word；?format=md 分析报告、?format=csv 金额认定表）。

        服务重启后进程内没有记录：退回检查点里的前端视图重建文档，
        用户不需要因为"重启过"而重新跑一遍。
        """

        fmt = (
            parse_qs(urlparse(self.path).query).get("format", ["docx"])[0].lower().strip()
        )
        if fmt not in {"md", "csv", "docx"}:
            self._json({"code": 400, "msg": f"不支持的导出格式：{fmt}"}, status=400)
            return
        task = TASKS.get(task_id)
        record = (task or {}).get("record")
        source = record
        if record is not None:
            model = export_model_from_record(record, task_id)
        else:
            view = _load_checkpoint(task_id)
            if view is None:
                self._json(
                    {"code": 404, "msg": "任务不存在或尚未完成，请刷新页面后重试"},
                    status=404,
                )
                return
            source = view
            model = export_model_from_view(view, task_id)

        if fmt == "md":
            body = render_markdown(model).encode("utf-8")
            content_type = "text/markdown; charset=utf-8"
            extension = "md"
        elif fmt == "csv":
            # BOM 是给 Excel 用的：没有它中文表头在中文 Windows 上会乱码
            body = build_csv_export(source, task_id).encode("utf-8-sig")
            content_type = "text/csv; charset=utf-8"
            extension = "csv"
        else:
            body = build_docx(model)
            content_type = (
                "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            )
            extension = "docx"
        name = (
            f"案理金额认定表-{task_id}.{extension}"
            if extension == "csv"
            else f"案理法律分析报告-{task_id}.{extension}"
        )
        filename = _urlquote(name)
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header(
            "Content-Disposition",
            f"attachment; filename=report-{task_id}.{extension}; filename*=UTF-8''{filename}",
        )
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _task(self, task_id: str) -> None:
        if not TASK_ID_PATTERN.match(task_id or ""):
            self._json({"code": 400, "msg": "非法任务号"}, status=400)
            return
        task = TASKS.get(task_id)
        if not task:
            # 进程内没有：尝试从检查点恢复（服务重启后仍能取回上次的结果）
            restored = _load_checkpoint(task_id)
            if restored is None:
                self._json({"code": 404, "msg": "任务不存在"}, status=404)
                return
            restored["restored"] = True
            self._json(restored)
            return
        record = task["record"]
        if record is None:
            self._json(
                {
                    "code": 0,
                    "state": "RUNNING",
                    "error": task.get("error", ""),
                    "restored": False,
                }
            )
            return
        view = build_view(record, task.get("report", ""), task.get("error", ""))
        view["restored"] = False
        self._json(view)

    def _send_file(self, path: Path, content_type: str) -> None:
        if not path.exists():
            self._json({"code": 404, "msg": "文件不存在"}, status=404)
            return
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        if content_type.startswith("text/html"):
            # 界面改动频繁，禁止浏览器缓存旧页面
            self.send_header("Cache-Control", "no-store, must-revalidate")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _send_vendor(self, relative: str) -> None:
        """只允许读取 web/vendor 目录下的静态资源。"""

        base = (WEB / "vendor").resolve()
        target = (base / relative).resolve()
        if base != target and base not in target.parents:
            self._json({"code": 403, "msg": "非法路径"}, status=403)
            return
        suffix = target.suffix.lower()
        content_type = {
            ".css": "text/css; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".svg": "image/svg+xml",
            ".woff2": "font/woff2",
        }.get(suffix, "application/octet-stream")
        self._send_file(target, content_type)

    def _json(self, payload: dict, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        if self.path.split("?")[0] == "/api/health" and status == 200:
            self._session_cookie()
        self.send_header("Cache-Control", "no-store")
        self._cors_headers()
        self.end_headers()
        self.wfile.write(body)

    def _send_text(self, text: str, content_type: str) -> None:
        body = text.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "no-store, must-revalidate")
        self.send_header("Content-Length", str(len(body)))
        if self.path.split("?")[0] in ("/", "/index.html"):
            self._session_cookie()
        self._cors_headers()
        self.end_headers()
        self.wfile.write(body)


def main(host: str = "127.0.0.1", port: int = 8765, open_browser: bool = True) -> None:
    """启动服务；端口被占用时自动顺延，并打开浏览器。"""

    port = int(os.environ.get("ANLI_PORT", port))
    if os.environ.get("ANLI_NO_BROWSER") == "1":
        open_browser = False

    server = None
    for candidate in range(port, port + 10):
        try:
            server = ThreadingHTTPServer((host, candidate), Handler)
            port = candidate
            break
        except OSError:
            continue
    if server is None:
        print("端口被占用，未能启动服务。请关闭其他案理窗口后重试。")
        return

    url = f"http://{host}:{port}"
    from .collection import write_json
    write_json(ROOT / 'state/service.json', {'url': url, 'pid': os.getpid(), 'version': __version__})
    print(f"案理服务已启动：{url}")
    print(f"页面与数据目录：{user_root()}")
    print("保持本窗口开着；关闭窗口即停止服务。")
    if open_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("已停止服务。")
    finally:
        server.server_close()


if __name__ == "__main__":  # pragma: no cover
    main()
