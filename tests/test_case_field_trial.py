"""候选导出闸门：正文出处、错误来源、刑事排除和重复隔离。"""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools.run_case_field_trial import export_candidates, article_body

BODY = '''案例一：经营者停业应返还费用——甲某诉乙某服务合同纠纷案
【基本案情】消费者支付年卡费用后经营者关闭门店，不再提供约定服务。
【裁判结果】人民法院判决经营者按未履行期限返还消费者预付款。
【典型意义】经营者应当按约定持续提供服务，消费者权益应受保护。
'''


class TrialExportTest(unittest.TestCase):
    def test_http_body_excludes_related_news_and_preserves_nested_content(self):
        html = '<nav>案例一：错误导航</nav><div id="zoom"><p>真实正文</p><div>嵌套段落</div></div><aside>相关新闻</aside>'
        body = article_body(html)
        self.assertIn('真实正文', body)
        self.assertIn('嵌套段落', body)
        self.assertNotIn('导航', body)
        self.assertNotIn('相关新闻', body)

    def test_missing_http_body_cannot_be_imported(self):
        self.source['content_selector'] = '#zoom'
        self.row['method'] = 'http'
        summary = export_candidates([self.source], {'results':[self.row]}, self.root/'out')
        self.assertEqual(summary['candidates'], 0)
        self.assertEqual(summary['articles'][0]['quality'], 'body_not_found')

    def test_legacy_body_selector_excludes_navigation_and_related_cases(self):
        html = '<nav>' + BODY + '</nav><div class="txt_txt old"><div>真实旧版正文</div></div><aside>' + BODY + '</aside>'
        self.assertIn('真实旧版正文', article_body(html, '.txt_txt'))
        self.assertNotIn('甲某诉乙某', article_body(html, '.txt_txt'))
        self.assertEqual(article_body(html), '')
        self.assertEqual(article_body(html, 'body'), '')

    def test_legacy_case_reason_preserves_result_and_stops_before_law_excerpt(self):
        from tools.fetch_published_cases import cut_cases
        body = '''案例一
经营者销售过期食品应当赔偿
——甲某诉乙某买卖合同纠纷案
【简要案情】消费者购买的食品已超过保质期，要求经营者退还货款并赔偿损失。
【判决理由】法院认定经营者明知食品过期仍销售，判决退还货款并支付赔偿金。
【司法解释相关条文】后续法律摘录不能混进裁判结果。
'''
        row = cut_cases(body)[0]
        self.assertIn('食品已超过保质期', row['facts'])
        self.assertIn('判决退还货款', row['holding'])
        self.assertEqual(row['holding_source_label'], '判决理由')
        self.assertNotIn('后续法律摘录', row['holding'])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.cache = self.root / "cache.json"
        self.cache.write_text(json.dumps({"result": {"text": '<title>测试案例</title><div>' + BODY.replace('\n', '<br>') + '</div>'}}), encoding="utf-8")
        self.source = {"name": "测试来源", "url": "https://example.org/case", "expected_cases": 1, "cause": "消费维权"}
        self.row = {"status": "ok", "cache_path": str(self.cache), "fetched_at": "2026-10-04T00:00:00Z"}

    def test_traceable_fields_do_not_imply_human_verified(self):
        summary = export_candidates([self.source], {"results": [self.row]}, self.root / "out")
        self.assertEqual(summary["candidates"], 1)
        record = json.loads((self.root / "out/cases.candidates.json").read_text(encoding="utf-8"))[0]
        self.assertFalse(record["human_verified"])
        self.assertEqual(record["tier"], "published")
        self.assertTrue((self.root / "out" / record["source_text_file"]).exists())
        self.assertEqual(record["source_url"], self.source["url"])

    def test_failed_fetch_produces_no_candidate(self):
        row = {"status": "challenge"}
        summary = export_candidates([self.source], {"results": [row]}, self.root / "out")
        self.assertEqual(summary["candidates"], 0)
        self.assertEqual(summary["articles"][0]["quality"], "fetch_failed")

    def test_fabricated_field_is_rejected_when_not_in_source(self):
        fabricated = {"title": "经营者停业应返还费用", "case_name": "甲某诉乙某服务合同纠纷案", "facts": "从未出现在原文的事实描述足够长仍然应当被来源核对拒绝。", "holding": "从未出现在原文的判决结果足够长仍然应当被来源核对拒绝。", "meaning": "", "text": "虚构测试字段"}
        with patch("tools.run_case_field_trial.cut_cases", return_value=[fabricated]):
            summary = export_candidates([self.source], {"results": [self.row]}, self.root / "out")
        self.assertEqual(summary["candidates"], 0)
        excluded = json.loads((self.root / "out/excluded.json").read_text(encoding="utf-8"))
        self.assertIn("source_mismatch", excluded[0]["reason"])

    def test_identical_content_from_two_urls_is_deduplicated(self):
        another = {**self.source, "url": "https://example.org/reprint"}
        summary = export_candidates([self.source, another], {"results": [self.row, self.row]}, self.root / "out")
        self.assertEqual(summary["candidates"], 1)
        self.assertEqual(summary["excluded"], 1)


if __name__ == "__main__":
    unittest.main()
