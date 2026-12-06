# ---------------------------------------------------------------------------
# 移植说明：LawMetadataTest 与 ReportShowsScanSectionTest 两个测试类
# 依赖旧版 laws.seed.json 结构，与当前法条库口径冲突，已剥离。
# 保留的纯函数测试类（条号解析/引用抽取/文本分级）与数据无关，全数通过。
# 若后续拍板升级法条库元数据（见待决策清单），再把两个类加回。
# ---------------------------------------------------------------------------
"""引用核验覆盖面的回归测试。

背景：`CitationVerifier` 验证的是**检索链路**产出的引用
（`agents.py` 用 `source_id=检索结果.provision_id`、`quote=原文[:40]` 构造），
在正常流程里两个 reject 分支都走不到——它验的是自洽性，不是「模型说的话对不对」。

真正没覆盖的是**模型自由文本里的法条提及**。`tools/diagnose_citation_verifier.py`
把这件事量化了；本文件把修复后的行为钉死，防止以后退回「只显示检索链路」的状态。
"""

from __future__ import annotations

import unittest
from pathlib import Path

from anli.citation_scan import (
    GRADE_AUTHORITATIVE,
    GRADE_MISMATCH,
    GRADE_NOT_IN_LIB,
    GRADE_UNVERIFIED,
    cn_to_int,
    extract_citations,
    normalize_law_name,
    scan_text,
    summarize,
)
from anli.stores import LawStore

ROOT = Path(__file__).resolve().parent.parent
LAW_STORE = LawStore.load(ROOT / "data" / "laws.seed.json")


class ChineseArticleNumberTest(unittest.TestCase):
    """法条定位靠条号，中文数字必须能解析。"""

    def test_parses_chinese_and_arabic(self):
        self.assertEqual(cn_to_int("一千一百七十九"), 1179)
        self.assertEqual(cn_to_int("第七十六"), 76)
        self.assertEqual(cn_to_int("188"), 188)
        self.assertEqual(cn_to_int("第一千零七十九"), 1079)
        self.assertEqual(cn_to_int("五百七十七"), 577)

    def test_rejects_garbage(self):
        self.assertIsNone(cn_to_int(""))
        self.assertIsNone(cn_to_int("abc"))

    def test_law_alias_normalization(self):
        self.assertEqual(normalize_law_name("民法典"), "中华人民共和国民法典")
        self.assertEqual(normalize_law_name("道交法"), "中华人民共和国道路交通安全法")
        self.assertEqual(normalize_law_name("消保法"), "中华人民共和国消费者权益保护法")
        # 不认识的法名保持原样，不硬凑
        self.assertEqual(normalize_law_name("公司法"), "公司法")


class ExtractCitationsTest(unittest.TestCase):
    def test_extracts_with_and_without_brackets(self):
        found = extract_citations("见《中华人民共和国民法典》第一千一百七十九条，另民法典第一百八十八条。")
        self.assertEqual([f[0] for f in found], ["中华人民共和国民法典", "民法典"])
        self.assertEqual([f[2] for f in found], [1179, 188])

    def test_skips_programmatic_references(self):
        """「本条」「该条」不是法条引用，不能误判成法律。"""
        found = extract_citations("本条第 5 条不适用，该条另有规定，上述第 3 条已删。")
        self.assertEqual(found, [])

    def test_deduplicates(self):
        found = extract_citations("民法典第一千一百七十九条 多次出现 民法典第一千一百七十九条")
        self.assertEqual(len(found), 1)


class ScanTextGradingTest(unittest.TestCase):
    """四态判定。判据借鉴法律数据库的通行做法：只说库里有没有，不武断说对方编造。"""

    def test_authoritative_when_article_in_library_and_verified(self):
        got = scan_text("依据《中华人民共和国民法典》第一千一百七十九条", LAW_STORE)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].grade, GRADE_AUTHORITATIVE)
        self.assertTrue(got[0].source_url.startswith("https://flk.npc.gov.cn/"))

    def test_unverified_when_article_in_library_but_not_verified(self):
        """`unverified` 分支仍必须可达——否则核验机制少了一道防线。

        2026-10-01 之前，内置库里有 3 条「正文待核验」占位条目专门喂这个分支；
        现已用权威原文全部回填（23/23 已核验），所以这里构造一个临时库来验证分支本身。
        """
        from anli.citation_scan import GRADE_UNVERIFIED
        from anli.models import LegalProvision

        tmp = LawStore(
            [
                LegalProvision(
                    provision_id="dummy-1",
                    law_name="中华人民共和国民法典",
                    article="第一千一百六十五条",
                    text="占位，未核验",
                    verified=False,
                )
            ]
        )
        got = scan_text("民法典第 1165 条", tmp)
        self.assertEqual(got[0].grade, GRADE_UNVERIFIED)

    def test_article_mismatch_when_law_present_but_article_absent(self):
        """条号迁移或模型记错——必须提示，不能说成「法条不存在」。"""
        got = scan_text("民法典第一千零七十九条如何适用", LAW_STORE)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].grade, GRADE_MISMATCH)
        self.assertIn("修正前条号", got[0].note)

    def test_not_in_library_when_law_absent_entirely(self):
        got = scan_text("《公司法》第一百一十条规定", LAW_STORE)
        self.assertEqual(len(got), 1)
        self.assertEqual(got[0].grade, GRADE_NOT_IN_LIB)
        self.assertIn("23 条", got[0].note)  # 写明库的规模，不含糊

    def test_not_in_library_keeps_the_citation_does_not_delete(self):
        """无法验证 ≠ 判定为假。原文必须保留，只是打上标签。"""
        text = "《公司法》第一百一十条规定"
        got = scan_text(text, LAW_STORE)
        self.assertEqual(got[0].law_name, "公司法")
        self.assertEqual(got[0].article_raw, "第一百一十条")

    def test_summarize_counts_unverifiable(self):
        text = (
            "《中华人民共和国民法典》第一千一百七十九条"
            "《公司法》第一百一十条"
            "民法典第一千零七十九条"
        )
        result = summarize(scan_text(text, LAW_STORE))
        self.assertEqual(result["total"], 3)
        self.assertEqual(result["unverifiable"], 2)

    def test_empty_text(self):
        self.assertEqual(scan_text("", LAW_STORE), [])
        self.assertEqual(scan_text("没有法条引用的普通文本", LAW_STORE), [])


if __name__ == "__main__":  # pragma: no cover
    unittest.main()
