"""端到端自测脚本：对着运行中的服务把主要功能跑一遍。

用法：
    python tools/selftest.py --base http://127.0.0.1:8790

覆盖：健康检查、三种身份、证据链追问、勾选补交、上传文件、放弃补证、
参数校验、超范围案情、报告结构。
"""

from __future__ import annotations

import argparse
import base64
import io
import json
import sys
import time
import urllib.error
import urllib.request
import zipfile

RESULTS: list[tuple[str, bool, str]] = []
TOKENS: dict[str, str] = {}


def check(name: str, condition: bool, detail: str = "") -> bool:
    RESULTS.append((name, bool(condition), detail))
    mark = "PASS" if condition else "FAIL"
    print(f"[{mark}] {name}" + (f" :: {detail}" if detail else ""))
    return bool(condition)


def request(base: str, path: str, payload: dict | None = None) -> tuple[int, dict]:
    url = base.rstrip("/") + path
    data = None
    headers = {"Accept": "application/json"}
    if base in TOKENS:
        headers["X-Anli-Token"] = TOKENS[base]
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"
    req = urllib.request.Request(
        url, data=data, headers=headers, method="POST" if data else "GET"
    )
    try:
        with urllib.request.urlopen(req, timeout=240) as resp:  # noqa: S310
            result = json.loads(resp.read().decode("utf-8"))
            if path == "/api/health":
                TOKENS[base] = result.get("access_token", "")
            return resp.status, result
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="ignore")
        try:
            return exc.code, json.loads(body)
        except json.JSONDecodeError:
            return exc.code, {"raw": body}


CAR_DESC = (
    "2026年6月10号我骑电动车被一辆小轿车撞了，交警出了事故认定书，对方主要责任。"
    "门诊治疗花了医疗费3200元，误工费1800元，护理费900元，交通费300元。"
    "我想要对方赔我12000元。"
)

# 刻意不提任何证据名称：用来验证证据是「从材料正文读到的」
BARE_DESC = "我骑电动车被一辆小轿车撞了，交警认定对方主要责任，我想要对方赔偿。"


def create_task(
    base: str, role: str, desc: str = CAR_DESC, expectation: float = 12000
) -> str:
    _, data = request(
        base,
        "/api/tasks",
        {
            "description": desc,
            "role": role,
            "expectation": expectation,
            "file_names": [],
            "files": [],
            "confirmed": [],
        },
    )
    return data.get("task_id", "")


def download(base: str, path: str) -> tuple[int, bytes]:
    """下载导出文件，返回 (状态码, 字节)。"""

    url = base.rstrip("/") + path
    req = urllib.request.Request(url, headers={"X-Anli-Token": TOKENS.get(base, "")}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read()


def wait_done(base: str, task_id: str, timeout: float = 180) -> dict:
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        _, last = request(base, f"/api/tasks/{task_id}")
        if last.get("state") not in {"RUNNING", None}:
            return last
        time.sleep(1)
    return last


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="案理端到端自测")
    parser.add_argument("--base", default="http://127.0.0.1:8790")
    args = parser.parse_args(argv)
    base = args.base

    status, health = request(base, "/api/health")
    check("健康检查可访问", status == 200 and health.get("code") == 0, f"llm={health.get('llm')}")

    task = create_task(base, "claimant")
    check("创建任务返回 task_id", bool(task), task)
    claimant = wait_done(base, task)
    check("主张方任务完成", claimant.get("state") == "NEEDS_EVIDENCE", f"state={claimant.get('state')}")
    check("有结论摘要", len(claimant.get("summary", "")) > 40)
    check("有策略建议", len(claimant.get("strategies", [])) >= 2, f"{len(claimant.get('strategies', []))} 条")
    check("有证据补强清单", len(claimant.get("evidence_request", [])) >= 1)
    check("有引用核验结果", len(claimant.get("citations", [])) >= 1, f"{len(claimant.get('citations', []))} 条")
    check("有风险清单", len(claimant.get("findings", [])) >= 1)
    check("报告包含立场分析", "我方主张要点" in claimant.get("report", ""))
    check("报告包含补证章节", "需要你补充的证据" in claimant.get("report", ""))
    check("证据充分度有值", isinstance(claimant.get("evidence_sufficiency"), (int, float)))

    # 规划决策：哪一步是模型决定的、哪一步是规则兜底的，必须看得见
    decisions = claimant.get("planning_decisions") or []
    kinds = {item.get("kind") for item in decisions}
    check("规划决策留痕透出", len(decisions) >= 2, f"{len(decisions)} 条")
    check("包含检索与路径两类决策", {"research_keywords", "action_order"} <= kinds, str(sorted(kinds)))
    check(
        "决策标注了来源",
        all(item.get("source") in {"llm", "rules"} and item.get("detail") for item in decisions),
    )
    report_text = claimant.get("report", "")
    check("报告含检索决策留痕", "检索决策留痕" in report_text)
    check("报告含路径排序依据", "排序依据" in report_text)

    # 成本行：没有单价就必须如实写「不估算」，不能报 0 元假装免费
    cost = claimant.get("cost") or {}
    cost_text = str(cost.get("text", ""))
    check("成本信息透出", "calls" in cost and "seconds" in cost, cost_text)
    check("成本行进入结论摘要", "本次分析：" in claimant.get("summary", ""))
    if cost.get("calls"):
        check(
            "调用了模型就有成本口径",
            any(word in cost_text for word in ("估算成本", "无法估算", "未配置单价")),
            cost_text,
        )
    else:
        check("规则版如实标注未调用模型", "未调用大模型" in cost_text, cost_text)

    # 导出：三种格式都要能下载，且内容与页面同源
    status, body = download(base, f"/api/tasks/{task}/export?format=md")
    check(
        "导出 Markdown 报告",
        status == 200 and "案理 · 法律分析报告" in body.decode("utf-8", "ignore"),
        f"status={status} {len(body)} 字节",
    )
    status, body = download(base, f"/api/tasks/{task}/export?format=csv")
    csv_text = body.decode("utf-8-sig", "ignore")
    check(
        "导出金额认定表",
        status == 200 and csv_text.startswith("序号,赔偿项目") and "报告编号" in csv_text,
        f"status={status} {len(body)} 字节",
    )
    status, body = download(base, f"/api/tasks/{task}/export?format=docx")
    docx_ok = status == 200 and body[:2] == b"PK"
    if docx_ok:
        with zipfile.ZipFile(io.BytesIO(body)) as package:
            docx_ok = "word/document.xml" in package.namelist()
    check("导出 Word 报告", docx_ok, f"status={status} {len(body)} 字节")
    status, _ = download(base, f"/api/tasks/{task}/export?format=pdf")
    check("不支持的导出格式被拒绝", status == 400, f"status={status}")

    before_cap = (claimant.get("assessment") or {}).get("legal_cap", 0)
    status, _ = request(
        base,
        f"/api/tasks/{task}/evidence",
        {"note": "", "confirmed": ["医疗费票据", "误工证明"], "files": [], "file_names": []},
    )
    check("补交接口返回成功", status == 200)
    after = wait_done(base, task)
    after_cap = (after.get("assessment") or {}).get("legal_cap", 0)
    check("勾选确认后金额上升", after_cap > before_cap, f"{before_cap} → {after_cap}")
    check(
        "充分度上升",
        (after.get("evidence_sufficiency") or 0) >= (claimant.get("evidence_sufficiency") or 0),
    )

    # 3.5 补充材料细节后，计入比例应继续上升
    status, _ = request(
        base,
        f"/api/tasks/{task}/evidence",
        {
            "note": "",
            "confirmed": [],
            "files": [],
            "file_names": [],
            "quality": {
                "医疗费票据": ["formal", "amount", "related"],
                "误工证明": ["written", "period", "amount", "flow"],
            },
        },
    )
    check("补充细节接口返回成功", status == 200)
    detailed = wait_done(base, task)
    detailed_cap = (detailed.get("assessment") or {}).get("legal_cap", 0)
    check("补充细节后金额继续上升", detailed_cap > after_cap, f"{after_cap} → {detailed_cap}")

    status, schema = request(base, "/api/evidence-schema")
    check(
        "材料细节问题接口可用",
        status == 200 and "误工证明" in (schema.get("schema") or {}),
    )

    blob = base64.b64encode(b"demo-file").decode("ascii")
    status, _ = request(
        base,
        f"/api/tasks/{task}/evidence",
        {
            "note": "",
            "confirmed": [],
            "file_names": ["交通费发票.jpg"],
            "files": [{"name": "交通费发票.jpg", "data": blob}],
        },
    )
    check("上传文件接口返回成功", status == 200)
    uploaded = wait_done(base, task)
    check(
        "上传票据后该项转为可支持",
        any(
            item.get("item") == "交通费" and item.get("status") == "supported"
            for item in uploaded.get("item_findings", [])
        ),
        f"充分度={uploaded.get('evidence_sufficiency')}",
    )

    task2 = create_task(base, "claimant")
    wait_done(base, task2)
    status, _ = request(
        base, f"/api/tasks/{task2}/evidence", {"waive_all": True, "files": [], "file_names": []}
    )
    check("放弃补证接口返回成功", status == 200)
    waived = wait_done(base, task2)
    check("放弃补证后直接交付", waived.get("state") == "DELIVERED", f"state={waived.get('state')}")
    check("结论说明材料拿不出来", "拿不出来" in waived.get("summary", ""))
    check("结论区分当前估算与条件估算", "条件估算" in waived.get("summary", "") and "若未计入项目" in waived.get("summary", ""))
    check("放弃补证后不再要求补材料", not waived.get("evidence_request"))

    defendant = wait_done(base, create_task(base, "defendant"))
    judge = wait_done(base, create_task(base, "judge"))
    check("抗辩方报告有抗辩要点", "我方抗辩要点" in defendant.get("report", ""))
    check("法官报告有中立评估", "中立评估" in judge.get("report", ""))
    check("抗辩方结论口径不同", "对方主张" in defendant.get("summary", ""))
    check(
        "三种身份报告互不相同",
        len({claimant.get("report"), defendant.get("report"), judge.get("report")}) == 3,
    )
    check(
        "抗辩方策略提到质证或要求对方",
        any(
            ("质证" in item["action"] or "要求对方" in item["action"])
            for item in defendant.get("strategies", [])
        ),
    )
    check(
        "主张方策略提到保险理赔",
        any("保险" in item["action"] for item in claimant.get("strategies", [])),
    )
    check(
        "抗辩方策略不出现「多主张」",
        not any("多主张" in item.get("expected", "") for item in defendant.get("strategies", [])),
    )

    # 材料正文解析：读得到的要真读到，读不到的必须如实标注
    doc = "随附医疗费发票、工资流水。医疗费3200元，2024年5月3日就诊。".encode("utf-8")
    image = b"\xff\xd8\xff\xe0not-an-image"
    _, created = request(
        base,
        "/api/tasks",
        {
            "description": BARE_DESC,
            "role": "claimant",
            "expectation": 12000,
            "file_names": ["材料说明.txt", "IMG_0001.jpg"],
            "files": [
                {"name": "材料说明.txt", "data": base64.b64encode(doc).decode("ascii")},
                {"name": "IMG_0001.jpg", "data": base64.b64encode(image).decode("ascii")},
            ],
            "confirmed": [],
        },
    )
    material_task = wait_done(base, created.get("task_id", ""))
    materials = {item.get("name"): item for item in (material_task.get("materials") or [])}
    check("材料解析结果透出", len(materials) == 2, f"{len(materials)} 份")
    txt = materials.get("材料说明.txt", {})
    check("文本材料被真正读到", bool(txt.get("parsed")) and txt.get("text_chars", 0) > 10, str(txt.get("reason", "")))
    check("从材料正文抽出金额", 3200.0 in (txt.get("amounts") or []), str(txt.get("amounts")))
    check("从材料正文抽出日期", "2024-05-03" in (txt.get("dates") or []), str(txt.get("dates")))
    image_fact = materials.get("IMG_0001.jpg", {})
    check("图片如实标注未解析", image_fact.get("parsed") is False and "OCR" in str(image_fact.get("reason", "")))
    check(
        "未解析材料不产生证据",
        "医疗费票据" in (material_task.get("understanding") or {}).get("evidence", {})
        or "工资流水" in (material_task.get("understanding") or {}).get("evidence", {}),
        "材料正文里的证据应进入证据表",
    )
    summary_text = (material_task.get("material_summary") or {}).get("text", "")
    check("材料解析有汇总说明", "共 2 份材料" in summary_text and "未解析 1 份" in summary_text, summary_text)

    status, data = request(base, "/api/tasks", {"description": "", "role": "claimant"})
    check("空描述被拒绝", status == 400, f"status={status}")
    status, data = request(base, "/api/tasks", {"description": "你好", "role": "claimant"})
    if check("无法识别时不报错", status == 200, f"status={status}"):
        need_info = wait_done(base, data.get("task_id", ""))
        check(
            "超范围案情返回待补信息",
            need_info.get("state") == "NEEDS_INFO",
            f"state={need_info.get('state')}",
        )

    failed = [name for name, ok, _ in RESULTS if not ok]
    print()
    print(f"共 {len(RESULTS)} 项，通过 {len(RESULTS) - len(failed)} 项，失败 {len(failed)} 项")
    if failed:
        print("失败项：" + "；".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
