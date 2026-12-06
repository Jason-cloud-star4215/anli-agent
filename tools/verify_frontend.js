// 执行实际渲染函数，检查变量作用域及成功提示时序；这是DOM替身测试，不冒充浏览器实测。
const fs=require('fs'),vm=require('vm'),assert=require('assert'),path=require('path');
const html=fs.readFileSync(process.argv[3]||path.join(__dirname,'../web/index.src.html'),'utf8');
function source(name){const start=html.indexOf('  function '+name+'('); assert(start>=0); const end=html.indexOf('\n  function ',start+2); return html.slice(start,end);}
class Element{
  constructor(){this.innerHTML='';this.textContent='';this.value='';this.children=[];this.style={};this.classList={add(){},remove(){},toggle(){}};}
  appendChild(node){this.children.push(node);} insertBefore(node){this.children.push(node);}
  querySelector(){return new Element();} addEventListener(){}
}
function run(data){
  const nodes={},events=[];
  const context={console,role:data.test_role||'claimant',lastResult:null,runningScenario:true,
    document:{body:new Element(),createElement:()=>new Element()},
    $:id=>nodes[id]||(nodes[id]=new Element()),STATE_TEXT:{},ROLE_TEXT:{claimant:{stats:['诉求','材料计算','预测']}},
    money:String,rangeText:()=>'',regionValue:()=>'',escapeHtml:v=>String(v).replace(/[&<>"']/g,'_'),
    clearError(){},renderScenarioResult(){events.push('scenario');},scheduleStageRender(){events.push('stage');},renderMaterials:null};
  for(const name of ['renderStages','setStageLabel','setState','showError','renderHuman','renderCauseReview','renderUnderstanding','renderSummaryLines','renderOfflineNotice','renderDemoNotice','renderGateNotice','renderOfficialChecks','renderOfficialCases','renderReasoning','renderAppliedRevisions','renderEvidence','renderChat','renderStrategies','renderCitations','renderFindings','renderReport','renderDecisionFocus','fillRegions','updateNavigation','selectResultView','revealCard','staggerItems']) context[name]=()=>events.push(name);
  vm.createContext(context);
  for(const name of ['renderMaterials','renderEvidenceMatrix','renderResult']) vm.runInContext(source(name),context);
  const initialLabels=JSON.stringify(context.ROLE_TEXT);
  context.renderResult(data);
  assert.equal(JSON.stringify(context.ROLE_TEXT),initialLabels,'本案显示污染了跨案件共用金额标题');
  assert.equal(events.at(-1),'scenario','必须最后才显示场景核对结果');
  if(Object.keys((data.understanding||{}).evidence||{}).length) assert(nodes.ownEvidenceList.children.length>0,'持有材料表未生成');
  const calculation={legal_cap:3200,expectation:3200,prediction_calibrated:false};
  context.renderResult({...data,assessment:calculation,insurance:{status:'scenario'}});
  context.renderResult({...data,assessment:calculation,insurance:null});
  assert.equal(JSON.stringify(context.ROLE_TEXT),initialLabels,'保险分层后下一案仍沿用改变的共用标题');
  context.renderEvidenceMatrix=()=>{throw new Error('模拟渲染失败');}; events.length=0;
  assert.throws(()=>context.renderResult(data),/模拟渲染失败/);
  assert(!events.includes('scenario'),'渲染失败仍报告通过');
}
const input=process.argv[2]==='--selftest'?null:process.argv[2];
const data=input?JSON.parse(fs.readFileSync(input,'utf8')):[
 {state:'DELIVERED',understanding:{evidence:{'医疗费票据':'用户确认'}},item_findings:[{item:'医疗费',status:'supported',claimed:3200,basis:'待核'}],materials:[{name:'虚构.txt',parsed:true,partial:true,reason:'第2页未解析',snippets:[{locator:'第1页',quote:'虚构正文'}]}]},
 {state:'NEEDS_EVIDENCE',understanding:{evidence:{}},item_findings:[{item:'误工费',status:'unsupported',claimed:1800}],evidence_request:[{item:'误工费',missing:['工资流水'],impact:1800}]},
 {state:'NEEDS_INFO',understanding:{evidence:{}},out_of_scope:{kind:'刑事'}}];
for(const row of data)run(row);
console.log(JSON.stringify({passed:data.length,total:data.length,type:'actual-functions-with-DOM-stubs',error_does_not_report_pass:true}));
