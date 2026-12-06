"""导出40题人工复核工作表；保持参考答案草稿状态，不代替法律人员签名。"""
import argparse
import json
from pathlib import Path
import sys
ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from anli.quality_review import task_fingerprint

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--catalog',type=Path,default=ROOT/'data/quality_tasks.json')
    p.add_argument('--output',type=Path,required=True)
    args=p.parse_args(); catalog=json.loads(args.catalog.read_text(encoding='utf-8'))
    lines=['# 40题参考答案人工复核工作表','','全部为虚构输入；预期断言由开发阶段提出，尚未获法律人员确认。程序通过率不表示法律准确率。',
           '', '复核时逐项核对事实、反证、法条正文与版本、成立条件、计算参数及补证前后结果。需要修改的预期答案应先修改catalog，再取得该题新指纹。',
           '', '由实际复核人填写reference_review：status=human_verified、reviewer、reviewed_at（ISO日期）、notes、legal_sources（HTTPS来源列表）、reviewed_task_hash。仅填姓名、勾选或沿用旧指纹不会计入已复核数量。身份仍需线下确认。']
    for task in catalog['tasks']:
        lines+=['',f"## {task['id']} · {task['title']}",'',task['description'], '', '待核参考断言：', '```json',json.dumps(task['expect'],ensure_ascii=False,indent=2),'```']
        if task.get('materials'): lines+=['','材料：', '```json',json.dumps(task['materials'],ensure_ascii=False,indent=2),'```']
        if task.get('review'): lines+=['','事实纠错/争议输入：', '```json',json.dumps(task['review'],ensure_ascii=False,indent=2),'```']
        if task.get('after'): lines+=['','补证后输入与待核结果：', '```json',json.dumps(task['after'],ensure_ascii=False,indent=2),'```']
        lines+=['','- 复核人及日期：','- 事实/反证核对：','- 法律依据、条文版本与适用条件：','- 公式/金额口径及需改参考断言：',f"- 内容指纹：{task_fingerprint(task)}",'- 复核结论与备注：']
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text('\n'.join(lines)+'\n',encoding='utf-8')
    print(f"{len(catalog['tasks'])} draft tasks exported; none marked reviewed")
if __name__=='__main__': main()
