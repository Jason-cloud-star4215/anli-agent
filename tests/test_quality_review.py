"""标准答案改动后，旧人工复核声明不能继续作为已复核统计。"""
import copy
import unittest
from anli.quality_review import review_valid, task_fingerprint

class QualityReviewTest(unittest.TestCase):
    def task(self):
        task={'id':'virtual-review','description':'虚构：责任不明，医疗费3200元','expect':{'state':'NEEDS_INFO'}}
        task['reference_review']={'status':'human_verified','reviewer':'虚构复核人','reviewed_at':'2026-10-06','notes':'虚构测试声明，非实际专业复核','legal_sources':['https://www.court.gov.cn/example'],'reviewed_task_hash':task_fingerprint(task)}
        return task
    def test_edited_case_or_answer_invalidates_review(self):
        task=self.task(); self.assertTrue(review_valid(task))
        changed=copy.deepcopy(task); changed['expect']['state']='DELIVERED'
        self.assertFalse(review_valid(changed))
        changed=copy.deepcopy(task); changed['description']+='对方全责'
        self.assertFalse(review_valid(changed))
    def test_checkbox_without_notes_source_or_date_does_not_count(self):
        for key,value in (('reviewer',''),('reviewed_at','not-date'),('notes',''),('legal_sources',[]),('reviewed_task_hash','stale')):
            task=self.task(); task['reference_review'][key]=value
            self.assertFalse(review_valid(task))
