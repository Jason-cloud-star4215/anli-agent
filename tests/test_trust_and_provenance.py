"""借鉴清单落地后的回归测试（2026-10-01 竞品调研批次）。

锁住这轮加的五件事，防止被改回去：
  ① 报告页眉「本案处理说明」——来源/可复算/欢迎挑错
  ② 金额计算说明里的「数据来源（可核对）」与「官方/汇编出处」
  ③ 地区口径：浙江省必须命中浙江标准（不归一会误报"未入库"）
  ④ 转人工的「补齐清单」——拒绝是分流不是赶客
  ⑤ 「你提到但本次未纳入计算的项目」这一节必须在转人工状态下也出现
"""

from __future__ import annotations

import unittest
from datetime import date
from pathlib import Path

from anli.models import LegalProvision, Role
from anli.standards import StandardsStore, normalize_region
import sys as _sys
from pathlib import Path as _Path
_root = _Path(__file__).resolve().parent.parent
if str(_root) not in _sys.path:
    _sys.path.insert(0, str(_root))

ROOT = Path(__file__).resolve().parent.parent
CAR = (
    "6月10号我骑电动车被一辆小轿车撞了，交警出了事故认定书，对方主要责任。"
    "门诊治疗花了医疗费3200元，因为养伤误工费大概1800元，请护工花了护理费900元，"
    "打车去医院的交通费300元，医生说要补充营养，营养费400元。我想要对方一共赔我12000元。"
    "现在我手上只有事故认定书、医疗费票据和误工证明这三样，"
    "护理费、交通费、营养费的票据都还没找到，工资流水也还没打。"
)


class RegionNormalizationTest(unittest.TestCase):
    """③ 地区口径：用户说「浙江省」，表里存「浙江」。不归一就会谎报「标准未入库」。"""

    def test_normalize_strips_suffix(self):
        self.assertEqual(normalize_region("浙江省"), "浙江")
        self.assertEqual(normalize_region("浙江"), "浙江")
        self.assertEqual(normalize_region("北京市"), "北京")
        self.assertEqual(normalize_region(""), "")
        self.assertEqual(normalize_region(None), "")

    def test_zhejiang_is_covered(self):
        store = StandardsStore.load(ROOT / "data" / "standards.json")
        line = store.region_coverage("浙江省")
        self.assertIn("内置表覆盖", line)
        self.assertNotIn("未入库", line, "浙江标准明明在表里，不能说未入库")

    def test_uncovered_region_is_honest(self):
        store = StandardsStore.load(ROOT / "data" / "standards.json")
        line = store.region_coverage("江苏省")
        self.assertIn("未入库", line)
        self.assertIn("当地法院", line)


class StandardsProvenanceTest(unittest.TestCase):
    """② 数据来源可查：数值 / 年度 / 地区 / 法律依据 / 数据出处 / 链接，一项都不能少。"""

    def setUp(self):
        self.store = StandardsStore.load(ROOT / "data" / "standards.json")

    def test_provenance_contains_full_chain(self):
        prov = self.store.provenance("private_unit_avg_wage", region="浙江省")
        self.assertTrue(prov)
        for part in ("年数据", "法律依据", "数据来源"):
            self.assertIn(part, prov, f"来源链缺少「{part}」")

    def test_provenance_resolves_region(self):
        prov = self.store.provenance("private_unit_avg_wage", region="浙江省")
        self.assertNotIn(
            "，适用 浙江）", prov, "地区未归一，来源链会指向别的地区的数据"
        )

    def test_source_url_resolves_region(self):
        url = self.store.source_url("private_unit_avg_wage", region="浙江省")
        self.assertTrue(url.startswith("http"))

    def test_unknown_key_returns_empty(self):
        self.assertEqual(self.store.provenance("不存在的键", region="浙江省"), "")
        self.assertEqual(self.store.source_url("不存在的键", region="浙江省"), "")


class ReportProvenanceHeaderTest(unittest.TestCase):
    """① 页眉：来源 / 可复算 / 欢迎挑错。"""

    @classmethod
    def setUpClass(cls):
        cls.md = _run_and_render(CAR, region="浙江省")

    def test_processing_note_section_exists(self):
        self.assertIn("本案处理说明", self.md)

    def test_declares_rule_engine_calculates_amounts(self):
        self.assertIn("金额由规则引擎按现有材料计算", self.md)
        self.assertIn("可按「金额计算说明」逐项复算", self.md)

    def test_welcomes_correction(self):
        self.assertIn("欢迎挑错", self.md)
        self.assertIn("补充回归验证", self.md)

    def test_states_sample_composition_honestly(self):
        self.assertIn("演示数据", self.md)
        self.assertIn("flk.npc.gov.cn", self.md)

    def test_region_line_present(self):
        self.assertIn("地区口径", self.md)


class AmountSourceTraceableTest(unittest.TestCase):
    """② 金额计算说明里必须出现可核对的来源。"""

    @classmethod
    def setUpClass(cls):
        cls.md = _run_and_render(CAR, region="浙江省")

    def test_source_line_present(self):
        self.assertIn("数据来源（可核对）", self.md)

    def test_standard_basis_present(self):
        self.assertIn("法律依据", self.md)

    def test_region_coverage_line_present(self):
        self.assertIn("标准口径", self.md)

    def test_no_claim_of_uncovered_when_covered(self):
        self.assertNotIn("浙江省 的赔偿标准未入库", self.md)


class HumanReviewEscalationTest(unittest.TestCase):
    """④ 转人工三件套：为什么 / 补什么 / 去哪。"""

    def test_artifact_contains_three_parts(self):
        from anli.scope import human_review_artifact

        body = human_review_artifact(
            ["标的金额 500000 元，属于金额重大情形"],
            next_steps=["补齐伤残鉴定", "补充事故发生地"],
        )
        self.assertIn("触发原因", body)
        self.assertIn("要继续分析，需要先补齐", body)
        self.assertIn("伤残鉴定", body)
        self.assertIn("下一步可以去哪", body)
        self.assertIn("12348", body)
        self.assertIn("这不是功能坏了", body)

    def test_checklist_from_profile(self):
        from anli.intake import build_profile
        from anli.orchestrator import _human_release_checklist

        profile = build_profile(
            CAR, region="浙江省",
            confirmed_evidence=["事故认定书", "医疗费票据", "误工证明"],
            role="claimant",
        )
        items = _human_release_checklist(profile)
        self.assertTrue(items)
        self.assertTrue(any("工资流水" in item or "误工" in item for item in items))


class UnrecognizedSurvivesHumanReviewTest(unittest.TestCase):
    """⑤ 未纳入计算的项目这一节，在转人工（暂停交付）状态下也必须出现。"""

    def test_section_survives_gate(self):
        from anli.orchestrator import SAFE_ARTIFACT_KINDS

        self.assertIn(
            "unrecognized",
            SAFE_ARTIFACT_KINDS,
            "暂停交付时恰恰最需要告诉用户「我说的话里哪部分你没算」，不能挡在安全件之外",
        )

    def test_appears_in_report(self):
        md = _run_and_render(
            CAR + "我还要求精神损害抚慰金3万元，后续治疗费5000。", region="浙江省"
        )
        self.assertIn("未纳入计算的项目", md)
        self.assertIn("精神损害抚慰金", md)
        self.assertIn("没有对应的计算规则", md)


# ------------------------------------------------------------------ 工具
def _run_and_render(text: str, region: str = "浙江省") -> str:
    import sys

    sys.path.insert(0, str(ROOT))
    from anli.events import EventBus
    from anli.exporter import build_markdown_export
    from anli.intake import build_profile
    from anli.orchestrator import Orchestrator
    from anli.published_cases import PublishedCaseStore
    from anli.state import StateStore
    from anli.stores import CaseStore, LawStore

    data = ROOT / "data"
    profile = build_profile(
        text,
        region=region,
        confirmed_evidence=["事故认定书", "医疗费票据", "误工证明"],
        role="claimant",
    )
    orch = Orchestrator(
        law_store=LawStore.load(data / "laws.seed.json"),
        case_store=CaseStore.load(
            data / "cases.seed.json", data / "cases.official.json", data / "real_cases.json"
        ),
        state_store=StateStore(),
        bus=EventBus(),
        llm=None,
        llm_configured=False,
        standards_store=StandardsStore.load(data / "standards.json"),
        published_store=PublishedCaseStore.load(data / "cases.published.json"),
    )
    record = orch.run(
        task_id="trust-test", role=Role.CLAIMANT, profile=profile, expectation=12000.0
    )
    return build_markdown_export(record, record.task_id)


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
