"""对规则模式服务批量提交测试场景，不调用模型。"""
import argparse
import base64
import json
from pathlib import Path
import time
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parent.parent

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--base',default='http://127.0.0.1:18765')
    parser.add_argument('--role',choices=['claimant','defendant','judge','all'],default='all')
    parser.add_argument('--out',type=Path,default=ROOT/'artifacts/scenario_results.json')
    args=parser.parse_args()
    token=''
    def api(path,payload=None):
        body=json.dumps(payload,ensure_ascii=False).encode('utf-8') if payload is not None else None
        req=Request(args.base.rstrip('/')+path,data=body,headers={'Content-Type':'application/json','Origin':args.base.rstrip('/'),'X-Anli-Token':token})
        with urlopen(req,timeout=20) as response: return json.load(response)
    health=api('/api/health')
    token=health.get('access_token','')
    if health.get('configured') and not health.get('disabled'):
        parser.error('批量测试只允许关闭模型的服务。请设置 ANLI_DISABLE_LLM=1 后重新启动。')
    scenarios=json.loads((ROOT/'data/test_scenarios.json').read_text(encoding='utf-8'))
    results=[]
    for s in scenarios:
        for role in (['claimant','defendant','judge'] if args.role=='all' else [args.role]):
            data=s['roles'][role]
            files=[{'name':f['name'],'data':base64.b64encode(f['text'].encode('utf-8')).decode('ascii')} for f in data['files']]
            task=api('/api/tasks',{'description':data['desc'],'role':role,'expectation':data['expect'],
                'region':s['region'],'confirmed':data['evidence'],'files':files,'file_names':[f['name'] for f in files]})
            deadline=time.monotonic()+30
            while True:
                response=api('/api/tasks/'+task['task_id'])
                if response.get('state') in ('DELIVERED','NEEDS_EVIDENCE','NEEDS_INFO','NEEDS_HUMAN','FAILED'): break
                if time.monotonic()>deadline: raise TimeoutError(s['id']+' '+role)
                time.sleep(.05)
            checks={'state':response.get('state')==s['expected_state'],'no_model_calls':response.get('llm_calls',0)==0}
            if s['category'] in ('刑事','行政'):
                checks.update(scope=(response.get('out_of_scope') or {}).get('kind')==s['category'],
                    no_assessment=response.get('assessment') is None,no_strategies=not response.get('strategies'))
            if files: checks['files_parsed']=bool(response.get('materials')) and all(f['parsed'] for f in response['materials'])
            results.append({'scenario':s['id'],'role':role,'task_id':task['task_id'],'expected':s['expected_state'],
                'actual':response.get('state'),'checks':checks,'passed':all(checks.values())})
    passed=sum(r['passed'] for r in results)
    args.out.parent.mkdir(parents=True,exist_ok=True)
    args.out.write_text(json.dumps({'passed':passed,'total':len(results),'mode':'rule','results':results},ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print(f'{passed}/{len(results)} 个场景与身份组合通过。结果：{args.out}')
    return 0 if passed==len(results) else 1

if __name__=='__main__': raise SystemExit(main())
