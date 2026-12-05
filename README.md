# 案理（anli-agent）

**面向普通人的可验证民事纠纷多智能体咨询系统 ——「大模型提议，确定性代码裁决」**

[![Python](https://img.shields.io/badge/Python-%E2%89%A53.11-3776AB?logo=python&logoColor=white)](./pyproject.toml)
[![Zero Runtime Deps](https://img.shields.io/badge/Runtime_Deps-0_(Stdlib_Only)-2EA043)](./pyproject.toml)
[![Tests](https://img.shields.io/badge/Tests-466_Passed_(main)_%7C_683_(Haixia)-1B365D)](#测试与质量保证)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](./LICENSE)

> **所获荣誉**
> - **2026 年海峡大学生人工智能创意大赛 本科组二等奖**（单人独立参赛，作品「案理」，2026-12-03 组委会公示）
> - **2026「AI 杭州·码动未来」AI 模型智能体创新大赛 全国 TOP100 入围**（510 件作品，入围率 19.6%）

---

## 一句话定位

普通人面对小额民事纠纷时，问律师贵、问通用大模型容易遇到“一本正经胡说八道”。**案理**接收大白话案情与手头材料，通过五角色多智能体完成检索、对抗质证与复核，并由**确定性规则引擎**计算金额区间与证据闸门——做到**「钱不进大模型」、每条引用可核验、材料不全拒拍脑袋、断网仍可降级运行**。

---

## 核心架构：大模型提议，确定性代码裁决

系统采用 **Plan + ReAct 混合范式** 与六层单向依赖结构：大模型负责案情理解、多轮质证与白名单规划决策，所有金额计算、责任比例、闸门判定与隐私脱敏均由确定性代码完成。

```mermaid
flowchart TD
    UI["接入层: 本地 Web (REST + SSE 事件流) / CLI / 单文件离线包"]
    TASK["任务层: 状态机 · 幂等检查点 (anli/state.py, anli/events.py)"]
    ORCH["编排层: 规划 · 对抗编排 · 预算控制 (anli/orchestrator.py, anli/planner.py)"]
    AGENTS["五角色执行层 (anli/agents.py): Researcher / Advocacy / Judge / Revision / RedTeam"]
    GATES["确定性规则引擎与安全闸门: 范围 · 证据(70%阈值) · 量级 · 转人工 + 三层 PII 脱敏"]
    DATA["可信数据层: 23/23 核验法条 · 最高法/法院公开案例 · 赔偿标准表"]

    UI --> TASK --> ORCH
    ORCH --> AGENTS
    ORCH --> GATES
    AGENTS --> GATES
    GATES --> DATA
```

### 五项核心可靠性设计

| 机制 | 设计红线 | 对应实现 |
| --- | --- | --- |
| **钱不进大模型** | 所有赔偿项、责任比例与区间计算全由确定性代码执行，同输入永同口径；LLM 不可用时自动熔断降级至离线规则版 | `anli/feasibility.py` `anli/item_assessment.py` `anli/standards.py` |
| **四道确定性闸门** | 范围闸门（拦刑事/行政）、证据闸门（充分度 `<70%` 拒给单一结论数字，改输出保守区间 + 按金额优先级排序的补证清单）、量级闸门、转人工闸门 | `anli/scope.py` `anli/evidence_chain.py` `anli/feasibility.py` |
| **引用逐字核验** | 内置 `23/23` 条法条全部对照官方原文核验并附来源链接，支持回源国家法律法规数据库核对收录状态；演示样本强制标注 `synthetic=true` | `data/laws.seed.json` `anli/retrieval_flk.py` `anli/stores.py` |
| **三层隐私脱敏** | 发送至大模型前、检查点落盘前、报告导出前递归脱敏 PII（姓名/电话/身份证号等）；原始上传材料仅留本机，服务仅监听 `127.0.0.1` | `anli/redact.py` `anli/web.py` |
| **诚实成本与状态** | 页头常驻标注当前是「大模型连接」还是「离线规则版」；未配单价时只报调用次数与耗时，绝不编造费用估算 | `anli/cost.py` `anli/llm.py` |

---

## 快速开始（Python ≥ 3.11，运行时零第三方依赖）

```bash
# 1. 克隆仓库（无需安装任何第三方运行时依赖）
git clone https://github.com/Jason-cloud-star4215/anli-agent.git
cd anli-agent

# 2. 命令行秒级复跑主线演示案例（不配 API Key 也可自动走离线规则版）
python -m anli.cli demo

# 3. 启动本地 Web 服务（默认 http://127.0.0.1:8765，支持 SSE 过程流与多格式导出）
python -m anli.web
```

> 如需启用大模型增强（案情理解、对抗质证与白名单规划），复制 `.env.example` 为 `.env` 并填入 OpenAI 兼容接口配置即可（`ANLI_LLM_API_KEY` / `ANLI_LLM_BASE_URL` / `ANLI_LLM_MODEL`）；不配置或断网时自动降级为纯规则引擎，全流程不中断。

---

## 测试与质量保证

```bash
# 运行完整自动化测试套件（需安装 pytest）
python -B -m pytest -q
```

- **当前 `main` 分支实测基线**（2026-10-01 杭州赛终封基线）：
  - 代码规模：`anli/` 36 文件 10,517 行 · `tests/` 50 文件 6,726 行 · `tools/` 15 文件 3,643 行
  - 测试实跑：**466 passed, 93 subtests passed**（约 3.3s，0 失败）
  - 联网端到端性能基线：12 次模型调用 / 36.8s（2026-10-01 终封版本）
- **版本演进说明**：
  - 后续面向 **2026 海峡杯二等奖** 的迭代版本将自动化测试扩展至 **683 项**（674 通过 + 9 浏览器用例跳过，8.1s 复跑 0 失败），并补充了福建赔偿标准与 6 条人工核验法院实证判决；该迭代分支计划在 2026-12-09 赛果公示期满后整理合入公开仓。

---

## 仓库结构与文档地图

```text
anli-agent/
├── anli/          # 核心后端与多智能体引擎（36 模块，纯标准库）
│   ├── orchestrator.py / planner.py / agents.py   # 编排层、白名单规划与五角色执行
│   ├── feasibility.py / evidence_chain.py / scope.py  # 规则引擎与安全闸门
│   ├── cross_exam.py / judgment.py / redact.py    # 质证、推演草稿与三层 PII 脱敏
│   ├── web.py / events.py / cli.py / exporter.py  # REST/SSE 服务、CLI 与多格式导出
├── web/           # 内置单页前端静态资源
├── data/          # 23 条核验法条库、最高法指导性案例与赔偿标准表
├── tests/         # 自动化测试套件（50 个测试文件）
├── tools/         # 案例抓取、演示录制与自检工具脚本
└── app.py         # PyInstaller 单文件离线包入口
```

| 规范文档 | 说明 |
| --- | --- |
| [PRD.md](./PRD.md) | 产品需求、场景边界与验收标准 |
| [BACKEND_STRUCTURE.md](./BACKEND_STRUCTURE.md) | 后端六层架构、模块契约与数据流 |
| [APP_FLOW.md](./APP_FLOW.md) | 端到端交互流、状态机与异常处理 |
| [FRONTEND_GUIDELINE.md](./FRONTEND_GUIDELINE.md) | 单页前端设计规范与组件约定 |
| [实证案例录入指南.md](./实证案例录入指南.md) | 真实裁判文书线索来源与人工核验铁律 |
| [PROGRESS.md](./PROGRESS.md) | 版本演进与里程碑真相来源 |

---

## 进阶使用与运维说明

<details>
<summary>展开查看：环境变量、单价配置、URL 快捷参数、官方案例抓取与打包命令</summary>

### 1. 环境变量开关

| 变量 | 作用 |
| --- | --- |
| `ANLI_LLM_API_KEY` / `ANLI_LLM_BASE_URL` / `ANLI_LLM_MODEL` | 大模型接口配置，缺失时自动降级规则版 |
| `ANLI_DISABLE_LLM=1` | 强制不调用大模型（纯规则模式） |
| `ANLI_DISABLE_WEB=1` | 禁用「官方库核对」联网工具（断网演示模式） |
| `ANLI_PORT` / `ANLI_NO_BROWSER` | 指定服务端口 / 启动时不自动拉起浏览器 |

运行时仅在本地写入 `state/`（任务检查点）与 `cache/`（官方库核对缓存），两者均已加入 `.gitignore`。

### 2. 成本与单价配置

在根目录放置 `pricing.json` 或设置 `ANLI_PRICE_INPUT_PER_MILLION` / `ANLI_PRICE_OUTPUT_PER_MILLION` 后，报告末尾会自动计算单次运行费用；未配置时仅输出调用次数与耗时：

```json
{
  "input_per_million": 2,
  "output_per_million": 8,
  "currency": "CNY"
}
```

### 3. 本地 Web 快捷参数与启动方式

- 双击 `启动案理.cmd` 或运行 `python -m anli.web` 启动服务（端口占用时自动顺延至 `8766`）。
- 常用 URL 参数：
  ```text
  http://127.0.0.1:8765/?task=<task_id>                # 恢复历史任务
  http://127.0.0.1:8765/?demo=car&role=defendant&region=江苏省
  http://127.0.0.1:8765/?fresh=1                       # 从空白任务开始
  ```

### 4. 更新最高法指导性案例缓存

```powershell
python tools/fetch_cases.py             # 默认抓 12 页列表
python tools/fetch_cases.py --pages 34  # 抓更多页
python tools/fetch_cases.py --list-only # 仅查看列表
```

### 5. 打包 Windows 单文件可执行程序

```powershell
python -m PyInstaller --noconfirm --onefile --console --name 案理 `
  --add-data "web;web" --add-data "data;data" app.py
```

</details>

---

## 协作说明与 AI-Assisted 披露

- **项目协作**：由案理项目组协作完成（详见 [LICENSE](./LICENSE) 与 Git 提交记录）。前期杭州赛阶段两人协作开发，后续海峡杯阶段独立迭代并完成决赛答辩。
- **AI-Assisted Development**：本项目在需求分析、代码实现、测试用例编写与多轮交叉审计环节深度使用了 AI 编码工具链；所有架构红线（「钱不进大模型」、四道确定性闸门、三层 PII 脱敏）、法条原文核验及自动化测试验收均由人工逐项审定并经实机复跑确认。
- **免责声明**：本系统输出仅供民事维权前期信息整理与预期校准参考，不构成正式法律意见或司法裁判结论；重大或紧急纠纷请及时咨询执业律师。
- **许可证**：[MIT License](./LICENSE)
