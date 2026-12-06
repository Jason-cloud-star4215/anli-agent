# -*- coding: utf-8 -*-
"""金额解析回归：千分位与期限词（2026-10-18 修复后新增）。

背景：`医疗费1,200元` 曾被解析为 1 元（正则不识别千分位逗号），
`误工3个月` 曾被解析为 3 元（排除表不含"个"）。二者都是真实咨询的高频写法。
"""
import unittest

from anli.intake import extract_amounts


class CommaAmountTest(unittest.TestCase):
    def test_thousands_amount(self):
        d = extract_amounts("2026年6月10日骑电动车被撞，医疗费1,200元，误工费2,400.50元，全部自费。", "交通事故人身损害赔偿")
        self.assertAlmostEqual(d.get("医疗费", 0), 1200.0)
        self.assertAlmostEqual(d.get("误工费", 0), 2400.50)

    def test_plain_amount_unchanged(self):
        d = extract_amounts("医疗费3200元，交通费47元。", "交通事故人身损害赔偿")
        self.assertAlmostEqual(d.get("医疗费", 0), 3200.0)
        self.assertAlmostEqual(d.get("交通费", 0), 47.0)

    def test_mainline_digits_still_exact(self):
        d = extract_amounts(
            "医疗费3200元、误工费1800元、护理费900元、交通费300元、营养费400元。", "交通事故人身损害赔偿")
        self.assertAlmostEqual(d.get("医疗费", 0), 3200.0)
        self.assertAlmostEqual(d.get("误工费", 0), 1800.0)
        self.assertAlmostEqual(d.get("护理费", 0), 900.0)
        self.assertAlmostEqual(d.get("交通费", 0), 300.0)
        self.assertAlmostEqual(d.get("营养费", 0), 400.0)


class DurationNotAmountTest(unittest.TestCase):
    def test_months_not_amount(self):
        d = extract_amounts("误工3个月，护理2个月，都是家里人照顾。", "交通事故人身损害赔偿")
        self.assertNotIn("误工费", d)
        self.assertNotIn("护理费", d)

    def test_days_and_times_not_amount(self):
        d = extract_amounts("住院15天，复查4次，陪护2人。", "交通事故人身损害赔偿")
        self.assertNotIn("误工费", d)

    def test_years_not_amount(self):
        d = extract_amounts("定残后按5年计算护理依赖。", "交通事故人身损害赔偿")
        self.assertNotIn("护理费", d)


if __name__ == "__main__":
    unittest.main()
