"""同题规则/真实模型评测；缺授权则明确停止，不将模拟调用算成真实模型。"""
import argparse
import copy
import json
import os
from pathlib import Path
import sys
import tempfile
import time

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from anli.llm import LLMClient
from anli.llm_intake import build_profile_llm
from anli.materials import parse_material
from anli.intake import build_profile
from anli.fact_review import validate_reviews
from anli.reasoning import audit_profile
from anli.models import Role
from anli.orchestrator import Orchestrator
from anli.stores import LawStore, CaseStore
from anli.web import build_view
from anli.quality_review import review_valid
from anli.trajectory_eval import (
    capture_regression_case,
    extract_trajectory,
    grade_trajectory,
    save_regression_cases,
    summarize_eval_run,
)


class LimitedClient(LLMClient):
    def __init__(self, max_attempts):
        super().__init__(timeout=40)
        self.max_attempts=max_attempts
    @property
    def available(self):
        return super().available and self.attempts < self.max_attempts


def run_phase(task, llm=None):
    materials=[]
    with tempfile.TemporaryDirectory() as temp:
        for material in task.get('materials',[]):
            path=Path(temp)/Path(material['name']).name
            path.write_text(material['text'],encoding='utf-8')
            materials.append(parse_material(path))
    description=task['description']
    profile=build_profile_llm(description, material_facts=materials, llm=llm, role='claimant') if llm else build_profile(description, material_facts=materials, role='claimant')
    preview=audit_profile(copy.deepcopy(profile))
    if task.get('review'):
        decision=task['review']
        matches=[f for f in preview.extra['facts'] if decision['contains'] in f['quote']]
        if len(matches)!=1:
            raise ValueError('测试事实定位不唯一：'+task['id'])
        value={k:v for k,v in decision.items() if k!='contains'}
        profile.extra['fact_reviews']=validate_reviews({matches[0]['id']:value},{f['id'] for f in preview.extra['facts']})
    engine=Orchestrator(LawStore.load(ROOT/'data/laws.seed.json'),CaseStore.load(ROOT/'data/cases.seed.json'),llm=llm)
    record=engine.run('quality-'+task['id'],Role.CLAIMANT,profile,0,approved=True)
    view=build_view(record,engine.render_report(record))
    return view


def check(view, expected):
    errors=[]
    counts={r['item']:r['counted'] for r in view.get('item_findings',[])}
    for key,value in expected.items():
        if key=='state': actual=view['state']
        elif key=='summary_has':
            if value not in view['summary']: errors.append('摘要未说明：'+value)
            continue
        elif key=='counted':
            for item,amount in value.items():
                if counts.get(item)!=amount: errors.append(f'{item} 应列{amount}，实际{counts.get(item)}')
            continue
        elif key=='insurance_outstanding': actual=(view.get('insurance') or {}).get('outstanding')
        elif key=='fraud_conditional': actual=(view.get('fraud_review') or {}).get('conditional_punitive')
        elif key=='punitive_counted': actual=counts.get('惩罚性赔偿',0)
        elif key=='calculation_pending': actual=(view.get('assessment') or {}).get('calculation_pending')
        elif key=='scope': actual=(view.get('out_of_scope') or {}).get('kind')
        elif key=='unquantified':
            if value not in view.get('unquantified_items',[]): errors.append('未量化项目缺失：'+value)
            continue
        elif key=='corrected_original':
            if not any(f.get('review_state')=='corrected' and value in f.get('original_quote','') for f in view.get('facts',[])): errors.append('纠错原文未保留')
            continue
        else: raise ValueError('未知参考断言：'+key)
        if actual!=value: errors.append(f'{key} 应为{value}，实际{actual}')
    if view['state']=='FAILED': errors.append('任务失败：'+view.get('error',''))
    a=view.get('assessment')
    if a and (a.get('prediction_calibrated') or a.get('likely_high') is not None): errors.append('未经校准仍输出个案预测')
    return errors


def evaluate(catalog,mode='rules',limit=40,max_attempts=60,max_seconds=300,regression_out=None):
    llm=LimitedClient(max_attempts) if mode=='model' else None
    if llm and not llm.api_key:
        return {'status':'needs_credentials','mode':mode,'calls':0,'tasks':[], 'notice':'未配置案理模型API授权；未发真实请求，ChatGPT额度不等于案理API授权。'}
    started=time.monotonic(); rows=[]; regressions=[]; stopped='complete'
    for task in catalog['tasks'][:limit]:
        if time.monotonic()-started>=max_seconds or (llm and not llm.available):
            stopped='budget_or_provider_stop'; break
        t0=time.monotonic()
        try:
            view=run_phase(task,llm)
            errors=check(view,task['expect'])
            after=task.get('after')
            if after:
                next_view=run_phase(dict(task,description=after['description'],review=None),llm)
                errors += ['补证后：'+e for e in check(next_view,after['expect'])]
            elapsed=time.monotonic()-t0
            trajectory=extract_trajectory(view,llm=llm,elapsed_seconds=elapsed)
            trace_grade=grade_trajectory(trajectory,expect_trace=task.get('expect_trace'))
            row={
                'id':task['id'],'title':task['title'],'passed':not errors,'errors':errors,'state':view['state'],
                'reference_review':task['reference_review'],'reference_review_valid':review_valid(task),'issue_debate':view.get('issue_debate',[]),
                'revisions':view.get('revisions',[]),'llm_calls':view.get('llm_calls',0),
                'trajectory':trajectory,'trajectory_passed':trace_grade['passed'],
                'trajectory_score':trace_grade['score'],'trajectory_violations':trace_grade['violations'],
            }
            rows.append(row)
            if errors or not trace_grade['passed']:
                regressions.append(capture_regression_case(task,view,errors+trace_grade['violations'],trajectory))
        except Exception as error:
            rows.append({'id':task['id'],'passed':False,'trajectory_passed':False,'errors':[str(error)]})
    reviewed=sum(r.get('reference_review_valid',False) for r in rows)
    summary=summarize_eval_run(rows)
    if regression_out is not None and regressions:
        save_regression_cases(regressions,Path(regression_out))
    return {'status':stopped,'mode':mode,'total':len(rows),'passed':sum(r['passed'] for r in rows),
            'trajectory_passed':summary['trajectory_passed'],
            'trajectory_summary':summary,
            'regressions_captured':len(regressions),
            'human_reviewed':reviewed,'calls':llm.calls if llm else 0,'attempts':llm.attempts if llm else 0,
            'notice':'机器内容断言通过率；参考答案仍为待法律人员复核草稿，不表示法律准确率。','tasks':rows}


def main():
    p=argparse.ArgumentParser(description=__doc__); p.add_argument('--mode',choices=['rules','model'],default='rules'); p.add_argument('--limit',type=int,default=40); p.add_argument('--max-attempts',type=int,default=60); p.add_argument('--max-seconds',type=int,default=300); p.add_argument('--catalog',type=Path,default=ROOT/'data/quality_tasks.json'); p.add_argument('--output',type=Path,required=True); p.add_argument('--regression-out',type=Path,default=None); p.add_argument('--fail-on-trace',action='store_true'); args=p.parse_args()
    if not 1<=args.limit<=40 or not 1<=args.max_attempts<=120 or not 1<=args.max_seconds<=1800: p.error('任务数1至40，请求上限1至120，时长1至1800秒')
    os.environ['ANLI_DISABLE_WEB']='1'
    result=evaluate(json.loads(args.catalog.read_text(encoding='utf-8')),args.mode,args.limit,args.max_attempts,args.max_seconds,regression_out=args.regression_out)
    args.output.parent.mkdir(parents=True,exist_ok=True); args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:v for k,v in result.items() if k!='tasks'},ensure_ascii=False))
    ok = result['status']=='complete' and result['total']==result['passed']
    if args.fail_on_trace:
        ok = ok and result.get('trajectory_passed') == result['total']
    return 0 if ok else 2


if __name__=='__main__': raise SystemExit(main())
