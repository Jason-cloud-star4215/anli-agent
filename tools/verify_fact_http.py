"""虚构数据验收：纠错、同名原件与跨重启补证。prepare后重启源码服务，再resume。"""
import argparse
import base64
import json
from pathlib import Path
import sys
from urllib.request import Request, urlopen
from urllib.error import HTTPError

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from tools.selftest import request, wait_done

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--base',default='http://127.0.0.1:8765')
    p.add_argument('--phase',choices=['prepare','resume'],required=True)
    p.add_argument('--record',type=Path,required=True)
    a=p.parse_args(); _,health=request(a.base,'/api/health')
    if health.get('configured') and not health.get('disabled'): p.error('只验收关闭模型的服务')
    checks=[]
    def check(name,condition):
        checks.append({'name':name,'passed':bool(condition)})
        if not condition: raise AssertionError(name)
    def raw(tid,mid):
        req=Request(a.base+f'/api/tasks/{tid}/material?id={mid}',headers={'X-Anli-Token':health['access_token']})
        try:
            with urlopen(req,timeout=10) as response: return response.status,response.read()
        except HTTPError as e: return e.code,e.read()
    if a.phase=='prepare':
        files=[{'name':'同名虚构材料.txt','data':base64.b64encode(s.encode()).decode()} for s in ('医疗费合计3200元。','交通费合计200元。')]
        _,start=request(a.base,'/api/tasks',{'description':'虚构持久化验收：交通事故，对方全责。医疗费3200元，有医疗费票据。交通费200元，有交通费票据。','role':'claimant','files':files})
        tid=start['task_id']; before=wait_done(a.base,tid)
        materials=before['materials']; mids=[m['upload_id'] for m in materials]
        check('同名文件有独立索引',len(set(mids))==2)
        check('原件逐一取回',raw(tid,mids[0])==(200,'医疗费合计3200元。'.encode()) and raw(tid,mids[1])==(200,'交通费合计200元。'.encode()))
        _,other=request(a.base,'/api/tasks',{'description':'虚构隔离验收：交通事故，责任不明。','role':'claimant'})
        wait_done(a.base,other['task_id'])
        check('另一案件不能取本案原件',raw(other['task_id'],mids[0])[0]==404)
        fact=next(f for f in before['facts'] if f['source']=='案情描述' and '医疗费3200' in f['quote'])
        _,response=request(a.base,f'/api/tasks/{tid}/evidence',{'fact_reviews':{fact['id']:{'state':'disputed','note':'虚构票据关联争议'}}})
        after=wait_done(a.base,tid)
        values={x['item']:x['counted'] for x in after['item_findings']}
        check('医疗费撤下而交通费保留',values.get('医疗费')==0 and values.get('交通费')==200)
        check('齐备度同步降低',after['assessment']['sufficiency']<1)
        check('前后变化列明',bool(after['supplement_changes']['items']))
        result={'task_id':tid,'fact_id':fact['id'],'upload_ids':mids,'prepare':checks}
    else:
        result=json.loads(a.record.read_text(encoding='utf-8')); tid=result['task_id']
        check('重启后原件索引可取回',raw(tid,result['upload_ids'][0])[0]==200)
        status,response=request(a.base,f'/api/tasks/{tid}/evidence',{'fact_reviews':{result['fact_id']:{'state':'confirmed','note':'虚构争议解除，真实性仍待核'}}})
        check('保存案件可继续补证',status==200)
        after=wait_done(a.base,tid)
        check('重新确认恢复材料条件基数',next(x['counted'] for x in after['item_findings'] if x['item']=='医疗费')==3200)
        check('恢复前后对照',bool(after['supplement_changes']['items']))
        check('补证历史保留',len(after['rounds'])>=3)
        result['resume']=checks
    a.record.parent.mkdir(parents=True,exist_ok=True)
    a.record.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(f'{a.phase}: {len(checks)}/{len(checks)} passed')
    return 0

if __name__=='__main__': raise SystemExit(main())
