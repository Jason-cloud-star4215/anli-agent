<div align="center">

# 案理 · Anli-Agent

**面向普通人的可验证民事纠纷多智能体决策系统 ——「大模型提议，确定性代码裁决」**  
**Verifiable Multi-Agent Civil Dispute Decision System — *"LLM Proposes, Deterministic Code Adjudicates"***

[![Python](https://img.shields.io/badge/Python-%E2%89%A53.11-3776AB?logo=python&logoColor=white)](./pyproject.toml)
[![Zero Runtime Deps](https://img.shields.io/badge/Runtime_Deps-0_(Stdlib_Only)-2EA043)](./pyproject.toml)
[![Tests](https://img.shields.io/badge/Tests-473_Passed_(123_Subtests)-1B365D)](#测试与质量基线)
[![SSE Events](https://img.shields.io/badge/SSE_Events-19_Structured_Types-0E7490)](#五项核心可靠性设计)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)

**[⚡ 免 Key 交互式架构沙盒（Interactive Sandbox）](./docs/index.html) · [简体中文](#-简体中文) · [English](#-english)**

</div>

---

> **所获荣誉 / Recognition**
> - **2026 年海峡大学生人工智能创意大赛 本科组二等奖**（单人独立参赛，作品「案理」，2026-12-03 组委会公示）
> - **2026「AI 杭州·码动未来」AI 模型智能体创新大赛 全国 TOP100 入围**（510 件作品，入围率 19.6%）

---

## ⚡ 免 Key 交互式架构沙盒（Interactive Architecture Explorer）

不想配环境、不想填 API Key 也想 1 分钟看懂整套六层架构与四道闸门？仓库内置了零依赖单文件前端模拟器 **[`docs/index.html`](./docs/index.html)**（在仓库 Settings → Pages 启用 `main / docs` 即可直接在线访问）：

- 动态演示 **六层单向依赖流转** 与 **「钱不进大模型」双轨分流**
- 实时体验 **6 条正则 PII 打码**（与 `anli/redact.py` 逐字对齐）与 **19 类 SSE 结构化事件帧**
- 一键开启 **红队破坏模式**：主动注入捏造法条、篡改金额、未脱敏泄漏或越界承诺，现场观看确定性防线拦截
- 点击架构图任意模块直接展开对应源码文件与设计取舍说明

> 说明：[`docs/index.html`](./docs/index.html) 为纯前端离线架构模拟，逻辑对齐 `anli/` 源码，无需调用真实后端或 LLM API；如需运行完整本地后端与 Word/CSV 导出，请按下方[快速开始](#快速开始)执行 `python -m anli.web`。

---

## 🇨🇳 简体中文

### 一句话定位

普通人面对小额民事纠纷时，请律师成本高，问通用大模型又常遇到「法条乱编、案号幻觉、赔多少靠拍脑袋」。**案理（`anli-agent`）**接收大白话案情与手头材料，驱动五角色多智能体完成检索、对抗质证、红队复核与多轮修订，并由**确定性规则引擎**完成逐项认定、金额区间与四道安全闸门判定——做到**「钱不进大模型」、每条引用逐字核验、证据不足拒拍脑袋、断网仍可降级运行**。

> **为什么是「零第三方运行时依赖」？**  
> 整个核心引擎（`anli/` 36 个模块、10,588 行 Python）仅依赖 Python ≥ 3.11 标准库——从 OpenAI 兼容客户端、熔断重试、本地 HTTP + SSE 服务、国家法律法规数据库回查，到纯手写 OOXML Word（`.docx`）与带 BOM CSV 导出，全部零外部依赖开箱即跑，可一键打包为单文件离线可执行程序。

---

### 核心架构：Plan + ReAct 混合范式与六层边界

大模型只负责**理解口语案情、多角色对抗说理、以及白名单内的规划排序**；所有金额核算、责任方向换算、四道安全闸门、引用核验与隐私打码全部由**确定性代码**兜底裁决。

```mermaid
flowchart TD
    UI["接入层: 本地 Web (ThreadingHTTPServer + 19类 SSE) / CLI / 单文件离线包"]
    INTAKE["案情入口与脱敏: llm_intake.py + intake.py + materials.py + redact.py"]
    TASK["任务与状态机: 13状态流转 · Budget 硬上限 · 磁盘检查点 (state.py, events.py)"]
    ORCH["编排与白名单规划: Orchestrator + 3处受控 Planner (orchestrator.py, planner.py)"]
    AGENTS["五角色多智能体 (agents.py): Researcher · Claimant/Defendant · Judge · Revision · RedTeam"]
    GATES["四道确定性闸门与算账引擎: Scope · Evidence(70%/40%) · Magnitude · HumanReview + ItemAssessment"]
    DATA["三层隔离可信数据层: 20/23核验法条 · 95最高法/79发布稿/8演示样本 · 浙江赔偿标准表 · FLK回源"]

    UI --> INTAKE --> TASK --> ORCH
    ORCH --> AGENTS
    ORCH --> GATES
    AGENTS --> GATES
    GATES --> DATA
```

---

### 五项核心可靠性设计

| 机制 | 设计红线 | 源码实证与精确机制 |
| --- | --- | --- |
| **1. 钱不进大模型** | 金额、责任比例与区间计算全由确定性代码完成，**摒弃「金额 × 证据系数」打折算法**；法定标准表严格按省级地区匹配，未收录地区退回公式绝不跨省套用；大模型连续 2 次失败自动熔断降级离线规则版 | `anli/item_assessment.py`（三态判定 `supported / standard / unsupported`）<br>`anli/feasibility.py`（四分位区间）`anli/standards.py` `anli/llm.py`（`breaker_threshold=2`） |
| **2. 四道确定性闸门** | **范围闸门**：拦刑事/行政，不出任何民事分析且确认也不可放行<br>**证据闸门**：充分度 `< 70%` **或** 未计入金额占比 `≥ 40%` 拒给结论性数字，改输出按金额降序补证清单<br>**量级闸门**：分 4 档（`2万以下 / 2–10万 / 10–50万 / 50万以上`），同档样本 `< 3` 拒绝区间外推<br>**转人工闸门**：标的 `≥ 50万` / 时效 `≤ 90天` / 涉人身安全词，剥离行动方案与文书直到人工确认 | `anli/scope.py`（`MAJOR_AMOUNT=500_000`, `LIMITATION_ALERT_DAYS=90`）<br>`anli/feasibility.py`（`MIN_SUFFICIENCY=0.7`, `MAX_BLOCKED_SHARE=0.4`, `MIN_SAMPLE=3`）<br>`anli/evidence_chain.py` `anli/orchestrator.py`（`SAFE_ARTIFACT_KINDS`） |
| **3. 确定性检索与引用逐字核验** | **零向量 RAG 幻觉风险**：采用「主题标签 + 原文子串 + 二元切片（bigram）+ 证据 Jaccard 相似度」确定性打分；每条引用经去空白逐字比对，未核验占位条文自动拦截；支持回源国家法律法规数据库（`flk.npc.gov.cn`）核对收录与施行日期（7 天 TTL 缓存） | `anli/stores.py`（`LawStore`, `CaseStore`, `CitationVerifier`）<br>`anli/retrieval_flk.py` `data/laws.seed.json`（23 条：20 条核验入库 + 3 条待核验占位拒引） |
| **4. 三层案例数据物理隔离** | 🟢 人工核验实证判决（`real_cases.json`，同案由 `≥ 3` 条自动切换驱动区间）<br>🟠 官方案例参照（最高法指导性案例 95 件 + 省高院/最高法发布稿 79 件，仅作文字旁证，**绝不参与金额区间**）<br>🟡 虚构演示样本（`cases.seed.json` 8 件，全程强制 `synthetic=true` 标注） | `anli/real_cases.py` `anli/published_cases.py` `anli/stores.py` |
| **5. 隐私脱敏、接口加固与 19 类透明事件流** | 6 类结构化 PII 正则打码（身份证号、手机号、银行卡号、邮箱、保留省市区的详细住址、带标签账号/保单号）覆盖**案情理解送 LLM 前、多角色对抗送 LLM 前、上传材料摘录入视图前**；上传原件留本机，Web 服务默认仅监听 `127.0.0.1` 并对全接口强制 `TASK_ID_PATTERN` 校验与 `16 MB` 请求体上限；**19 类结构化 SSE 事件**实时推送检索、核验、规划决策与质证过程 | `anli/redact.py` `anli/llm_intake.py` `anli/agents.py` `anli/materials.py`<br>`anli/events.py`（19 类 `EVENT_TYPES`）`anli/web.py` |

---

### 内置演示场景与确定性输出基线

运行离线规则版即可在 1 秒内 100% 复现以下四组对照口径（同输入永同数字）：

| URL 参数 / 场景 | 终态 | 交付物 | 可支持金额 | 证据充分度 | 类案区间 (样本) | 演示重点 |
| --- | --- | ---: | ---: | ---: | --- | --- |
| `?demo=car`（交通事故·缺证） | `NEEDS_EVIDENCE` | 14 项 | 约 `2,240` 元 | `62.1%` | `5,125–5,675` (n=4) | 触发证据闸门，拒给结论性落点，输出补证清单 |
| `?demo=carFull`（交通事故·齐证） | `DELIVERED` | 13 项 | 约 `7,400` 元 | `100.0%` | `5,125–5,675` (n=4) | 证据充分放行，输出完整可行性落点与起诉状草稿 |
| `?demo=consumption`（网购翻新机） | `DELIVERED` | 13 项 | 约 `11,996` 元 | `100.0%` | `6,000–11,996` (n=3) | 退一赔三不按责任比例打折，全额支持 |
| `?demo=atFault`（我方全责） | `DELIVERED` | 13 项 | `0` 元 | `64.0%` | `5,125–5,675` (n=4) | 责任方向识别被告 `0%`，不误导补证，改给复核指引 |

> 切换 `&role=defendant`（抗辩方）或 `&role=judge`（法官中立视角），结论摘要、金额标签、策略建议、质证清单与文书草稿（起诉状 / 答辩状 / 模拟裁判推演）同步切换。

---

### 快速开始

#### 1. 克隆并直接运行（Python ≥ 3.11，无需 `pip install` 任何运行时依赖）

```bash
git clone https://github.com/Jason-cloud-star4215/anli-agent.git
cd anli-agent

# 命令行跑通主线演示案例（无需 API Key，自动走离线确定性规则版）
python -m anli.cli demo --no-llm --no-web

# 自定义案情提问
python -m anli.cli ask --desc "6月10号骑电动车被小轿车撞了，对方主要责任，医疗费3200元，要求赔12000元" --expect 12000 --no-llm

# 启动本地三栏 Web 界面（默认 http://127.0.0.1:8765，支持 SSE 过程流与 Word/MD/CSV 导出）
python -m anli.web
```

#### 2. 启用大模型增强（可选，支持任意 OpenAI 兼容接口）

```bash
cp .env.example .env
# 在 .env 中填入 ANLI_LLM_BASE_URL / ANLI_LLM_MODEL / ANLI_LLM_API_KEY
```

不配置密钥、设置 `ANLI_DISABLE_LLM=1` 或上游接口连续 2 次失败触发熔断时，全流程无缝降级为纯规则引擎；断网环境可加 `ANLI_DISABLE_WEB=1` 跳过官方库实时回查。

---

### 测试与质量基线

```bash
# 方式一：纯标准库运行（零第三方依赖）
python -B -m unittest discover -s tests -q

# 方式二：pytest 运行（含 123 个子测试统计）
python -B -m pytest -p no:cacheprovider -q
```

- **当前 `main` 分支实测基线**（2026-12-06 实机复验）：
  - 代码规模：`anli/` 36 文件 10,588 行 · `tests/` 51 文件 6,842 行 · `tools/` 18 文件（12 `.py` + 6 `.js`，4,090 行）· `data/` 6 JSON 文件 4,645 行 · `docs/` 交互架构沙盒
  - 测试实跑：`unittest` **473 tests OK** / `pytest` **473 passed, 123 subtests passed**（0 failed）
  - CI 自动化：已配置 [`.github/workflows/ci.yml`](./.github/workflows/ci.yml)（Python 3.11 / 3.12 零依赖矩阵实跑）

---

### 仓库结构

```text
anli-agent/
├── anli/                        # 核心多智能体与规则引擎（36 模块，纯标准库）
│   ├── orchestrator.py          # 编排层：状态机、多轮对抗、闸门与 13/14 项交付物组装
│   ├── planner.py               # 白名单规划：检索词 / 复核轮次 / 行动路径排序
│   ├── agents.py                # 五角色执行：Researcher / Advocacy / Judge / Revision / RedTeam
│   ├── item_assessment.py       # 逐项三态认定（supported / standard / unsupported）
│   ├── feasibility.py           # 可行性四分位评估 + 证据闸门 + 量级闸门
│   ├── scope.py                 # 范围闸门（刑事/行政拦停）+ 转人工闸门
│   ├── evidence_chain.py        # 按金额排序补证清单 + 证据细节质量分
│   ├── intake.py / llm_intake.py# 规则与大模型案情抽取 + 责任方向交叉校验 + 后置否定否决
│   ├── materials.py / redact.py # 上传材料正文解析（txt/docx/pdf文本层）与 6 类 PII 打码
│   ├── stores.py / retrieval_flk.py / published_cases.py / real_cases.py  # 检索与核验
│   ├── standards.py / cost.py   # 法定赔偿标准表（严格按省匹配）与诚实成本统计
│   ├── cross_exam.py / documents.py / judgment.py / strategy.py           # 质证、文书与策略
│   └── web.py / cli.py / events.py / state.py / exporter.py / docx_export.py
├── docs/                        # 免 Key 离线交互式架构沙盒（GitHub Pages 入口 index.html）
├── web/                         # 本地三栏 Web 前端（index.src.html + 自包含 index.html）
├── data/                        # 23 条法条、8 演示样本、95 最高法案例、79 发布稿、10 浙江标准
├── tests/                       # 51 个测试文件，473 项单元测试（123 子测试）
├── tools/                       # 数据抓取、判决书提取、端到端自检与打包脚本（18 文件）
├── .github/workflows/ci.yml     # Python 3.11 / 3.12 零依赖 CI
└── app.py                       # PyInstaller 单文件离线可执行程序入口
```

---

### 已知边界与诚实披露

1. **数据边界**：当前 `main` 分支 `data/real_cases.json` 为空（0 条），金额区间由明确标注 `synthetic=true` 的演示样本驱动；按 [`实证案例录入指南.md`](./实证案例录入指南.md) 录入同案由 ≥ 3 条 `human_verified` 真实判决后会自动切换。
2. **解析边界**：上传材料支持 `txt/md/csv/json/docx` 与含文本层 `pdf`，图片与扫描件无 OCR 能力且会明确标注「未解析」。
3. **脱敏边界**：当前 `main` 分支对 6 类结构化敏感字段（身份证/手机/银行卡/邮箱/详细住址/带标签编号）在**发送大模型前与材料摘录阶段**执行打码，不包含中文人名 NER；如需发送原文给模型需显式设置 `ANLI_SEND_RAW_TEXT=1`。
4. **AI-Assisted Development 披露**：本项目在需求梳理、代码实现、测试覆盖与多轮交叉审计中深度使用了 AI 编程工具链；全部架构红线（「钱不进大模型」、四道确定性闸门、三层案例隔离、引用核验规则）与法条原文均经人工审定并通过自动化测试实跑验证。
5. **法律免责声明**：本系统输出仅供民事纠纷前期信息整理与预期校准参考，不构成正式法律意见或司法裁判结论；重大、紧急或涉刑事/行政案件请及时咨询执业律师或拨打 12348。

---

## 🇬🇧 English

### Overview

When individuals face small-to-medium civil disputes (e.g., traffic injuries, e-commerce consumer fraud, wage arrears), hiring a lawyer is often cost-prohibitive, while general-purpose LLMs frequently hallucinate statutes, fabricate case numbers, and guess settlement figures.

**Anli-Agent (`anli-agent`)** is a **verifiable multi-agent civil dispute decision engine** built on a single engineering thesis:

> **"LLM Proposes, Deterministic Code Adjudicates."**

Given a plain-language dispute description and optional evidence files, Anli-Agent orchestrates five specialized agents (Researcher, Claimant/Defendant Advocacy, Neutral Judge, Revision, and RedTeam Critic) alongside a **100% deterministic rule engine** that computes claim eligibility, monetary intervals, citation verification, and four hard safety gates.

- **Zero Runtime Dependencies**: All 36 core modules (`10,588` LOC in `anli/`) run strictly on the **Python ≥ 3.11 standard library**—including the OpenAI-compatible HTTP client with circuit breaker, `ThreadingHTTPServer` + 19-event SSE stream, live `flk.npc.gov.cn` statutory lookup with 7-day disk cache, and hand-crafted OOXML `.docx` report generation.
- **Interactive Architecture Sandbox (Zero API Key)**: Open [`docs/index.html`](./docs/index.html) directly in any browser (or enable GitHub Pages on `main / docs`) to explore the 6-layer dataflow, live 6-regex PII redaction, dual-track monetary engine, 19 SSE events, and red-team hallucination injection without configuring any API key.
- **Graceful Offline Degradation**: Works out of the box with no API key or internet access by seamlessly falling back to its deterministic rule engine.

---

### Architecture: Bounded Plan + ReAct over Six Layers

```mermaid
flowchart TD
    UI["Access Layer: Local Web (REST + 19 SSE Events) / CLI / Single-File Exe"]
    INTAKE["Intake & Redaction: llm_intake.py + intake.py + materials.py + redact.py"]
    STATE["Task State Machine: 13 States · Hard Budget Limits · Disk Checkpoints"]
    ORCH["Lead Orchestrator & Whitelisted Planner: Keywords / Rounds / Action Order"]
    AGENTS["5-Role Multi-Agent Runtime: Researcher · Advocacy · Judge · Revision · RedTeam"]
    GATES["Deterministic Adjudication & 4 Safety Gates: Scope · Evidence · Magnitude · HumanReview"]
    DATA["3-Tier Isolated Data Layer: 20/23 Verified Laws · 95 SPC / 79 Published / 8 Demo · Standards"]

    UI --> INTAKE --> STATE --> ORCH
    ORCH --> AGENTS
    ORCH --> GATES
    AGENTS --> GATES
    GATES --> DATA
```

---

### Five Core Reliability Guarantees

| Guarantee | Hard Invariant | Verified Implementation |
| --- | --- | --- |
| **Money Never Enters LLM** | No LLM calculates totals, liability shares, or payout intervals. Uses 3-state judicial item assessment (`supported` / `standard` / `unsupported`)—rejecting arbitrary percentage discounting—strict per-province statutory lookup (no silent cross-province fallback), and deterministic quartile statistics. Circuit breaker trips after 2 consecutive LLM failures. | `anli/item_assessment.py`<br>`anli/feasibility.py`<br>`anli/standards.py`, `anli/llm.py` |
| **Four Deterministic Safety Gates** | **Scope Gate**: Hard-stops criminal/admin cases with zero civil output (non-overridable).<br>**Evidence Gate**: Refuses definitive payout numbers when `sufficiency < 70%` **or** `blocked_share >= 40%`; outputs value-ranked evidence checklist.<br>**Magnitude Gate**: Buckets claims (`<20k`, `20k–100k`, `100k–500k`, `≥500k` CNY); refuses interval extrapolation if same-bucket `n < 3`.<br>**Human-Review Gate**: Pauses action plans & legal drafts for claims `≥500k`, limitation `≤90 days`, or 21 bodily-safety triggers until explicit risk confirmation. | `anli/scope.py`<br>`anli/feasibility.py`<br>`anli/evidence_chain.py`<br>`anli/orchestrator.py` |
| **Deterministic Retrieval & Verbatim Citation Check** | **Zero Vector RAG**: Uses interpretable multi-signal scoring (topic tags + substring + character bigram + evidence Jaccard similarity). Every citation passes whitespace-normalized verbatim verification; unverified placeholder statutes are excluded. Optional live check against China's National Laws Database (`flk.npc.gov.cn`). | `anli/stores.py`<br>`anli/retrieval_flk.py`<br>`data/laws.seed.json` (`20` verified + `3` blocked placeholders) |
| **3-Tier Case Data Isolation** | Strictly separates 🟢 human-verified full judgments (`real_cases.json`, sole empirical driver once `n ≥ 3`), 🟠 court-published digests & SPC guiding cases (`95` + `79` text-only references, never mixed into money intervals), and 🟡 synthetic demo samples (`8`, forcibly tagged `synthetic=true`). | `anli/real_cases.py`<br>`anli/published_cases.py`<br>`anli/stores.py` |
| **PII Redaction, Route Hardening & 19-Event Observability** | 6 structured regex redactors (ID card, mobile, bank card, email, street-level address preserving jurisdiction, labeled account/policy IDs) run before LLM intake, before multi-agent LLM prompts, and on parsed file excerpts. Binds strictly to `127.0.0.1`, validates `TASK_ID_PATTERN` across all task routes with a `16 MB` POST limit, and streams **19 structured SSE event types** end-to-end. | `anli/redact.py`, `anli/events.py`<br>`anli/web.py`, `anli/materials.py` |

---

### Quick Start

```bash
# 1. Clone (Python >= 3.11, zero pip install required for runtime)
git clone https://github.com/Jason-cloud-star4215/anli-agent.git
cd anli-agent

# 2. Run the verified test suite with zero external dependencies
python -B -m unittest discover -s tests -q        # 473 tests OK
# Or with pytest (includes 123 subtests):
python -B -m pytest -p no:cacheprovider -q        # 473 passed, 123 subtests passed

# 3. Run the deterministic CLI demo (offline, no API key required)
python -m anli.cli demo --no-llm --no-web

# 4. Launch the local 3-column Web UI (http://127.0.0.1:8765)
python -m anli.web
```

To enable LLM-enhanced intake, adversarial argumentation, and whitelisted planning, copy `.env.example` to `.env` and configure `ANLI_LLM_API_KEY`, `ANLI_LLM_BASE_URL`, and `ANLI_LLM_MODEL`.

---

### Verified Benchmarks & Quality Baseline

- **Current `main` Baseline (verified 2026-12-06)**:
  - **Codebase**: `36` stdlib backend modules (`10,588` LOC), `51` test modules (`6,842` LOC), `18` CLI/automation tools (`12` Python + `6` CDP JS), `6` structured JSON datasets, plus standalone `docs/index.html` Architecture Sandbox.
  - **Tests**: **473 / 473 passed** via both `unittest` (zero third-party deps) and `pytest` (`123` subtests passed).
  - **Deterministic Scenarios**: `car` (`2,240` CNY / `62.1%` sufficiency / `NEEDS_EVIDENCE` / `14` artifacts), `carFull` (`7,400` CNY / `100%` / `DELIVERED` / `13` artifacts), `consumption` (`11,996` CNY / `100%`), `atFault` (`0` CNY / liability-basis override).

---

### Known Limitations, AI Disclosure & License

- **Known Limitations**: `data/real_cases.json` ships empty on `main` (intervals rely on transparently tagged `synthetic=true` samples until `≥ 3` human-verified judgments are imported); uploaded images/scans do not have OCR and are explicitly flagged as unparsed; PII redaction covers 6 structured ID/contact patterns (no Chinese person-name NER on `main`).
- **AI-Assisted Development Disclosure**: AI coding tools were heavily utilized for specification refinement, implementation, test generation, and cross-audit review. All architectural invariants ("Money Never Enters LLM", four deterministic gates, 3-tier data isolation, verbatim citation checks) and test baselines were manually verified and executed on real inputs.
- **Legal Disclaimer**: Outputs are strictly for educational organization and expectation calibration—not formal legal advice or judicial rulings.
- **License**: [MIT License](./LICENSE)
