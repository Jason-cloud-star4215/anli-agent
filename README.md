<div align="center">

# 案理 · Anli-Agent (`v0.7.5`)

**面向普通人的可验证民事纠纷多智能体决策系统 ——「大模型提议，确定性代码裁决」**  
**Verifiable Multi-Agent Civil Dispute Decision System — *"LLM Proposes, Deterministic Code Adjudicates"***

[![Python](https://img.shields.io/badge/Python-%E2%89%A53.11-3776AB?logo=python&logoColor=white)](./pyproject.toml)
[![Zero Runtime Deps](https://img.shields.io/badge/Runtime_Deps-0_(Stdlib_Only)-2EA043)](./pyproject.toml)
[![Tests](https://img.shields.io/badge/Tests-692_(683_Pass_%7C_9_Browser_Skip)-1B365D)](#测试与质量基线)
[![Verified Laws](https://img.shields.io/badge/Verified_Laws-23%2F23-0E7490)](./TRUST.md)
[![SSE Events](https://img.shields.io/badge/SSE_Events-19_Structured_Types-6366F1)](#五项核心可靠性设计)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)

**[⚡ 在线免 Key 交互式架构沙盒 (Live Sandbox)](https://jason-cloud-star4215.github.io/anli-agent/) · [简体中文](#-简体中文) · [English](#-english) · [数据与核验边界 (TRUST.md)](./TRUST.md)**

</div>

---

> **所获荣誉 / Recognition**
> - **2026 年海峡大学生人工智能创意大赛 本科组二等奖**（单人独立完成，作品「案理」，2026-12-03 组委会公示）
> - **2026「AI 杭州·码动未来」AI 模型智能体创新大赛 全国 TOP100 入围**（510 件作品，入围率 19.6%）

---

## ⚡ 免 Key 交互式架构沙盒（Interactive Architecture Explorer）

不想配环境、不想填 API Key 也想 1 分钟看懂整套六层架构与四道确定性防线？直接点开在线版 **[Live Architecture Sandbox](https://jason-cloud-star4215.github.io/anli-agent/)**（源码位于 [`docs/index.html`](./docs/index.html)，纯离线单文件零 CDN）：

- 动态演示 **六层单向依赖流转** 与 **「钱不进大模型」双轨分流**
- 实时体验 **PII 打码对照** 与 **19 类 SSE 结构化事件帧**
- 一键开启 **红队破坏模式**：主动注入捏造法条、篡改金额、未脱敏泄漏或越界承诺，现场观看确定性防线拦截
- 点击架构图任意模块直接展开对应源码文件与设计取舍说明

> 说明：[`docs/index.html`](./docs/index.html) 为纯前端离线架构模拟，逻辑对齐 `anli/` 源码，无需调用真实后端或 LLM API；如需运行完整本地后端、17 章 Word/MD/CSV 导出与事实工作台，请按下方[快速开始](#快速开始)执行 `python -m anli.web`。

---

## 🇨🇳 简体中文

### 一句话定位

普通人面对小额民事纠纷时，请律师成本高，问通用大模型又常遇到「法条乱编、案号幻觉、赔多少靠拍脑袋」。**案理（`anli-agent` v0.7.5）**接收大白话案情与手头材料，驱动五角色多智能体完成检索、对抗质证、红队复核与多轮修订，并由**确定性规则引擎**完成事实确认、要件核对、逐项认定、保险分层、金额区间与四道安全闸门判定——做到**「钱不进大模型」、23/23 法条逐字核验、三层递归 PII 脱敏、证据不足拒拍脑袋、断网仍可降级运行**。

> **为什么是「核心零第三方运行时依赖」？**  
> 整个核心引擎（`anli/` 53 个模块）仅依赖 Python ≥ 3.11 标准库——从支持 **Cost-Aware 分级模型路由（`fast`/`strong` + `fallback` 自动降级）** 与熔断重试的 OpenAI 兼容客户端、**轨迹评测与失败回归闭环（`trajectory_eval.py`）**、本地 `ThreadingHTTPServer` + 进程会话认证 + 19 类 SSE、国家法律法规数据库回查、17 章手写 OOXML Word（`.docx`）与带 BOM CSV 导出，到 MCP 工具入口（`tools/mcp_server.py`），全部零外部运行时依赖开箱即跑，可一键打包为单文件离线可执行程序。

---

### 核心架构：Plan + ReAct 混合范式与六层边界

大模型只负责**理解口语案情、多角色对抗说理、以及白名单内的规划排序**；所有金额核算、责任方向换算、四道安全闸门、引用核验、事实工作副本与隐私脱敏全部由**确定性代码**兜底裁决。

```mermaid
flowchart TD
    UI["接入层: 本地 Web (127.0.0.1 + 会话令牌/Cookie + 19类 SSE) / CLI / MCP / 单文件离线包"]
    INTAKE["案情与材料层: llm_intake + intake + materials + fact_review + redact (三层递归脱敏)"]
    TASK["任务与状态机: 13状态流转 · Budget 硬上限 · 脱敏磁盘检查点 (state.py, events.py, workspace.py)"]
    ORCH["编排与白名单规划: Orchestrator + 3处受控 Planner (orchestrator.py, planner.py)"]
    AGENTS["五角色多智能体 (agents.py): Researcher · Claimant/Defendant · Judge · Revision · RedTeam"]
    GATES["确定性裁决与四道闸门: Scope · Evidence(70%/40%) · Magnitude · HumanReview + ItemAssessment + Insurance"]
    DATA["三层隔离可信数据层: 23/23核验法条 · 6条人工核验实证判决 · 95最高法/79发布稿 · 13条浙闽标准 · FLK回源"]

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
| **1. 钱不进大模型** | 金额、责任比例、保险分层与区间计算全由确定性代码完成，**摒弃「金额 × 证据系数」打折算法**；法定标准表覆盖**浙江 + 福建（13 条）**并严格按省级匹配，未收录地区退回公式绝不跨省冒充；大模型连续 2 次失败自动熔断降级离线规则版 | `anli/item_assessment.py` `anli/insurance.py` `anli/applicability.py`<br>`anli/feasibility.py` `anli/standards.py` `anli/llm.py` |
| **2. 四道确定性闸门** | **范围闸门**：拦刑事/行政，不出任何民事分析且确认也不可放行<br>**证据闸门**：充分度 `< 70%` **或** 未计入金额占比 `≥ 40%` 拒给结论性数字，改输出按金额降序补证清单<br>**量级闸门**：分 4 档（`2万以下 / 2–10万 / 10–50万 / 50万以上`），同档样本 `< 3` 拒绝区间外推<br>**转人工闸门**：标的 `≥ 50万` / 时效 `≤ 90天` / 涉人身安全词，剥离行动方案与文书直到人工确认 | `anli/scope.py` `anli/feasibility.py`<br>`anli/evidence_chain.py` `anli/orchestrator.py` |
| **3. 确定性检索与引用核验** | **零向量 RAG 幻觉风险**：采用可解释多信号打分（主题标签 + 原文子串 + 二元切片 bigram + 证据 Jaccard 相似度）；**23/23 条法条全部对照官方原文核验入库**；结构化引用逐字校验 + 自由文本法条扫描双重把关；支持回源国家法律法规数据库（`flk.npc.gov.cn`，7 天 TTL 缓存） | `anli/stores.py` `anli/citation_scan.py`<br>`anli/retrieval_flk.py` `data/laws.seed.json`（23/23 核验） |
| **4. 三层案例数据物理隔离** | 🟢 **6 条人工核验实证判决**（`real_cases.json`，同案由满 3 件自动切换驱动类案区间，演示样本自动退出）<br>🟠 **官方案例参照**（最高法指导性案例 95 件 + 省高院/最高法发布稿 79 件，仅作文字旁证，**绝不参与金额区间**）<br>🟡 **虚构演示样本**（`cases.seed.json` 8 件，全程强制 `synthetic=true` 标注） | `anli/real_cases.py` `anli/published_cases.py`<br>`anli/case_search.py` `anli/stores.py` |
| **5. 三层递归 PII 脱敏、本地鉴权与 19 类 SSE** | 脱敏覆盖 **发送大模型前、检查点落盘前、报告（MD/Word/CSV）导出前** 三层，含身份证/手机/银行卡/护照驾照/邮箱/详细住址/带标签编号及高精度中文姓名语境规则（容忍全角数字与连字符）；Web 服务仅绑定 `127.0.0.1`，启用**进程会话令牌 / `HttpOnly; SameSite=Strict` Cookie** 与 `16 MB` 请求体上限；**19 类结构化 SSE 事件**全程透明推送，前端配 150ms/40px 流式防抢夺滚动与 7 档边缘渐隐交互 | `anli/redact.py` `anli/state.py` `anli/exporter.py`<br>`anli/events.py`（19 类 `EVENT_TYPES`）`anli/web.py` |
| **6. Harness 分级路由与轨迹评测闭环** | 轻量抽取/规划走 `fast` 档、核心辩论/质证/中立评估走 `strong` 档（未单配时平滑回落主模型），429/5xx/超时可自动切换 `ANLI_LLM_FALLBACK_MODEL` 兜底并按档位核算节省率；**轨迹评测门禁（`--fail-on-trace`）**校验过程不变量，失败用例可自动导出 Golden Regression 回归记录 | `anli/llm.py` `anli/cost.py`<br>`anli/trajectory_eval.py`<br>`tools/evaluate_quality.py` |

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

# 启动本地三栏 Web 界面（默认 http://127.0.0.1:8765，支持 SSE 过程流与 17 章 Word/MD/CSV 导出）
python -m anli.web
```

> 浏览器演示参数：`?demo=car` 载入交通事故主线案例，`&role=defendant` / `&role=judge` 切换抗辩方/法官视角，`?task=<任务号>` 恢复历史检查点。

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

# 方式二：pytest 运行（含 308+ 子断言统计）
python -B -m pytest -p no:cacheprovider -q
```

- **当前 `main` 分支实测基线（v0.7.5，2026-12-07 实机复验）**：
  - **代码规模**：`anli/` 53 文件 · `tests/` 67 文件 · `tools/` 34 文件 · `data/` 14 文件 · `web/` 3 文件 · `docs/` 交互架构沙盒
  - **测试实跑**：`unittest` **692 tests（683 passed + 9 conditional skip，0 failed）**；40 题离线轨迹门禁（`python -B tools/evaluate_quality.py --mode rules --limit 40 --fail-on-trace`）**40/40 终态 + 40/40 轨迹双 100% 通过**
  - **CI 自动化**：已配置 [`.github/workflows/ci.yml`](./.github/workflows/ci.yml)（Python 3.11 / 3.12 零依赖矩阵实跑）

---

### 仓库结构

```text
anli-agent/
├── anli/                        # 核心多智能体与确定性规则引擎（53 模块，纯标准库）
│   ├── orchestrator.py          # 编排层：13 状态机、多轮对抗、四道闸门与交付物组装
│   ├── planner.py               # 白名单规划：检索词 / 复核轮次 / 行动路径排序
│   ├── agents.py                # 五角色执行：Researcher / Advocacy / Judge / Revision / RedTeam
│   ├── item_assessment.py       # 逐项三态认定（supported / standard / unsupported）
│   ├── applicability.py / insurance.py / fact_review.py / issue_debate.py  # 要件、保险分层与事实核对
│   ├── feasibility.py / scope.py / evidence_chain.py                       # 四道安全闸门与补证清单
│   ├── intake.py / llm_intake.py / materials.py / material_text.py         # 案情与材料解析
│   ├── redact.py / state.py / exporter.py / docx_export.py                 # 三层递归脱敏与 17 章导出
│   ├── stores.py / citation_scan.py / retrieval_flk.py / real_cases.py     # 检索、核验与三层案例隔离
│   ├── llm.py / cost.py / trajectory_eval.py                               # 分级路由/降级、分档成本与轨迹评测门禁
│   ├── standards.py / workspace.py / web.py / cli.py / events.py           # 浙闽标准、本地鉴权与 19 SSE
├── docs/                        # 免 Key 离线交互式架构沙盒（GitHub Pages 入口 index.html）
├── web/                         # 本地三栏 Web 前端（index.src.html + 自包含 index.html）
├── data/                        # 23/23 核验法条、6 实证判决、95 最高法、79 发布稿、13 浙闽标准等 14 份数据
├── tests/                       # 67 个测试文件，692 项自动化测试
├── tools/                       # 自检、数据采集、判决书提取、MCP Server 与打包脚本（34 文件）
├── TRUST.md                     # 数据来源、核验范围、隐私边界与残余局限诚实声明
├── .github/workflows/ci.yml     # Python 3.11 / 3.12 零依赖 CI
└── app.py                       # PyInstaller 单文件离线可执行程序入口
```

---

### 已知边界与诚实披露（详见 [`TRUST.md`](./TRUST.md)）

1. **验证边界**：692 项自动化测试以规则模式、虚构案情与协议契约为主；另留存真实 LLM 冻结链路证据。自动化通过率不代表经执业律师复核的法律结论准确率。
2. **脱敏边界**：正则 + 语境姓名规则覆盖三层（LLM 输入 / 检查点 / 报告导出），但非完整 NER 模型，宁可不误吃原话也不宣称 100% 识别任意自然人姓名。
3. **AI-Assisted Development 披露**：本项目在需求梳理、代码实现、测试覆盖与多轮交叉审计中深度使用了 AI 编程工具链；全部架构红线（「钱不进大模型」、四道确定性闸门、三层案例隔离、引用核验规则）与法条/判决数据均经人工审定并实跑复验。
4. **法律免责声明**：本系统输出仅供民事纠纷前期信息整理与预期校准参考，不构成正式法律意见或司法裁判结论；重大、紧急或涉刑事/行政案件请及时咨询执业律师或拨打 12348。

---

## 🇬🇧 English

### Overview

When individuals face small-to-medium civil disputes (e.g., traffic injuries, e-commerce consumer fraud, wage arrears), hiring a lawyer is often cost-prohibitive, while general-purpose LLMs frequently hallucinate statutes, fabricate case numbers, and guess settlement figures.

**Anli-Agent (`anli-agent` v0.7.5)** is a **verifiable multi-agent civil dispute decision engine** built on one engineering invariant:

> **"LLM Proposes, Deterministic Code Adjudicates."**

Given a plain-language dispute description and optional evidence files, Anli-Agent orchestrates five specialized agents (Researcher, Claimant/Defendant Advocacy, Neutral Judge, Revision, and RedTeam Critic) alongside a **100% deterministic rule engine** handling fact verification, legal applicability checks, insurance layering, claim assessment, monetary intervals, citation checking, and four hard safety gates.

- **Zero Runtime Dependencies**: All 53 core modules in `anli/` run strictly on the **Python ≥ 3.11 standard library**—including the OpenAI-compatible HTTP client with **cost-aware tiered routing (`fast`/`strong`), automatic fallback**, and circuit breaker, **trajectory evaluation & regression capture (`anli/trajectory_eval.py`)**, local `ThreadingHTTPServer` with session-token / `HttpOnly; SameSite=Strict` Cookie auth and 19-event SSE stream, live `flk.npc.gov.cn` statutory lookup with 7-day disk cache, and hand-crafted 17-chapter OOXML `.docx` report generation.
- **Interactive Architecture Sandbox (Zero API Key)**: Try the **[Live Architecture Sandbox](https://jason-cloud-star4215.github.io/anli-agent/)** (source in [`docs/index.html`](./docs/index.html)) directly in any browser with zero setup to explore the 6-layer dataflow, live PII redaction, dual-track monetary engine, 19 SSE events, and red-team hallucination injection.
- **Graceful Offline Degradation**: Works out of the box with no API key or internet access by seamlessly falling back to its deterministic rule engine.

---

### Five Core Reliability Guarantees

| Guarantee | Hard Invariant | Verified Implementation |
| --- | --- | --- |
| **Money Never Enters LLM** | No LLM calculates totals, liability shares, insurance tiers, or payout intervals. Uses 3-state judicial item assessment (`supported` / `standard` / `unsupported`)—rejecting arbitrary percentage discounting—and strict per-province statutory lookup (Zhejiang + Fujian, 13 entries; zero cross-province fallback). Circuit breaker trips after 2 consecutive LLM failures. | `anli/item_assessment.py`<br>`anli/insurance.py`, `anli/feasibility.py`<br>`anli/standards.py`, `anli/llm.py` |
| **Four Deterministic Safety Gates** | **Scope Gate**: Hard-stops criminal/admin cases with zero civil output (non-overridable).<br>**Evidence Gate**: Refuses definitive payout numbers when `sufficiency < 70%` **or** `blocked_share >= 40%`; outputs value-ranked evidence checklist.<br>**Magnitude Gate**: Buckets claims (`<20k`, `20k–100k`, `100k–500k`, `≥500k` CNY); refuses interval extrapolation if same-bucket `n < 3`.<br>**Human-Review Gate**: Pauses action plans & legal drafts for claims `≥500k`, limitation `≤90 days`, or bodily-safety triggers until explicit risk confirmation. | `anli/scope.py`<br>`anli/feasibility.py`<br>`anli/evidence_chain.py`<br>`anli/orchestrator.py` |
| **Deterministic Retrieval & Dual Citation Checks** | **Zero Vector RAG**: Interpretable multi-signal scoring (topic tags + substring + character bigram + evidence Jaccard similarity). **23/23 statutes verified** against official text; enforces structured verbatim checks + free-text statute scanning, plus optional live lookup against China's National Laws Database (`flk.npc.gov.cn`). | `anli/stores.py`, `anli/citation_scan.py`<br>`anli/retrieval_flk.py`<br>`data/laws.seed.json` (`23/23` verified) |
| **3-Tier Case Data Isolation** | Strictly separates 🟢 **6 human-verified full judgments** (`real_cases.json`, sole empirical interval driver once `n ≥ 3`), 🟠 court-published digests & SPC guiding cases (`95` + `79` text-only references, never mixed into money intervals), and 🟡 synthetic demo samples (`8`, forcibly tagged `synthetic=true`). | `anli/real_cases.py`, `anli/published_cases.py`<br>`anli/case_search.py`, `anli/stores.py` |
| **3-Layer Recursive PII Redaction & 19-Event Observability** | Redacts ID cards, mobile numbers, bank cards, passports/licenses, emails, street-level addresses (preserving jurisdiction), labeled IDs, and high-precision contextual Chinese names across **LLM prompts, disk checkpoints, and MD/DOCX/CSV exports**. Binds strictly to `127.0.0.1` with session-token/Cookie auth, `16 MB` body cap, and **19 structured SSE event types**. | `anli/redact.py`, `anli/state.py`<br>`anli/exporter.py`, `anli/events.py`<br>`anli/web.py` |

---

### Quick Start

```bash
# 1. Clone (Python >= 3.11, zero pip install required for runtime)
git clone https://github.com/Jason-cloud-star4215/anli-agent.git
cd anli-agent

# 2. Run the verified test suite with zero external dependencies
python -B -m unittest discover -s tests -q        # 692 tests (683 passed, 9 browser-conditional skip)

# 3. Run the deterministic CLI demo (offline, no API key required)
python -m anli.cli demo --no-llm --no-web

# 4. Launch the local 3-column Web UI (http://127.0.0.1:8765)
python -m anli.web
```

To enable LLM-enhanced intake, adversarial argumentation, and whitelisted planning, copy `.env.example` to `.env` and configure `ANLI_LLM_API_KEY`, `ANLI_LLM_BASE_URL`, and `ANLI_LLM_MODEL`.

---

### Trust Boundaries, AI Disclosure & License

- **Full Trust & Boundary Spec**: See [`TRUST.md`](./TRUST.md) for complete provenance, verification scope, privacy boundaries, and known limitations.
- **AI-Assisted Development Disclosure**: AI coding tools were heavily utilized for specification refinement, implementation, test generation, and cross-audit review. All architectural invariants ("Money Never Enters LLM", four deterministic gates, 3-tier data isolation, citation verification) and datasets were manually verified and executed on real inputs.
- **Legal Disclaimer**: Outputs are strictly for educational organization and expectation calibration—not formal legal advice or judicial rulings.
- **License**: [MIT License](./LICENSE)
