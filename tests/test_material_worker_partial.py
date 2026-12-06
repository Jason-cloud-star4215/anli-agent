"""PDF部分失败不能丢弃已成功页面，也不能把截断结果标成完整。"""
from pathlib import Path
import types
import unittest
from unittest.mock import patch
from tools.material_worker import read

class MaterialWorkerPartialTest(unittest.TestCase):
    def extract(self,texts):
        class Page:
            def __init__(self,text): self.text=text
            def extract_text(self):
                if isinstance(self.text,Exception): raise self.text
                return self.text
        reader=types.SimpleNamespace(is_encrypted=False,pages=[Page(t) for t in texts])
        with patch.dict('sys.modules',{'pypdf':types.SimpleNamespace(PdfReader=lambda p:reader)}), patch('tools.material_worker.shutil.which',return_value=None), patch.dict('os.environ',{'ANLI_PDFTOPPM':''}):
            return read(Path('virtual.pdf'))
    def test_failure_preserves_previous_and_later_pages(self):
        result=self.extract(['医疗费合计3200元，虚构测试第一页',ValueError('虚构坏页'),'交通费合计200元，虚构测试第三页'])
        self.assertTrue(result['partial']); self.assertEqual(result['page_count'],3)
        self.assertIn('3200',result['pages'][0]['text']); self.assertIn('本页抽取失败',result['pages'][1]['error'])
        self.assertEqual(result['pages'][2]['locator'],'第3页'); self.assertIn('200',result['pages'][2]['text'])
    def test_page_and_text_limits_are_marked_partial(self):
        result=self.extract(['虚构正文'*4000])
        self.assertTrue(result['partial']); self.assertEqual(len(result['pages'][0]['text']),12000)
        result=self.extract(['虚构测试完整正文十二字符以上']*31)
        self.assertTrue(result['partial']); self.assertEqual(result['processed_pages'],30); self.assertEqual(result['page_count'],31)

    def test_partial_page_reason_and_original_locator_reach_material_view(self):
        from anli.materials import parse_material
        result=self.extract(['医疗费合计3200元，虚构完整第一页',ValueError('虚构坏页'),'交通费合计200元，虚构完整第三页'])
        result['error']=''
        with patch('anli.material_engine.extract',return_value=result):
            facts=parse_material(Path('virtual.pdf')).to_dict()
        self.assertTrue(facts['parsed']); self.assertTrue(facts['partial'])
        self.assertIn('第2页',facts['reason'])
        self.assertTrue(any('第3页' in s['locator'] for s in facts['snippets']))

    def test_text_budget_is_partial_and_does_not_corrupt_cut_chinese_character(self):
        import tempfile
        from anli.materials import parse_material
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'virtual.txt'; path.write_text('医疗费3200元。交通费200元。',encoding='utf-8')
            facts=parse_material(path,limit_bytes=4)
        self.assertTrue(facts.partial); self.assertEqual(facts.excerpt,'医')
        self.assertIn('后续正文未解析',facts.reason)
