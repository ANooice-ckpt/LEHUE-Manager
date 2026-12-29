// Run with Playwright available and, optionally, CHROMIUM_PATH pointing to a local browser.
// No live API, participant data, or external network is used.
const fs = require('fs');
const path = require('path');
const assert = require('assert/strict');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const web = path.resolve(__dirname, '../app/web');
const calls = [], errors = [];
const candidates = [
  {candidate_uid:'c-blank-1',name:'',phone:'',wechat:'',in_latest_snapshot:1,contact_outcome:'uncontacted',contact_revision:0},
  {candidate_uid:'c-blank-2',name:'',phone:'',wechat:'',in_latest_snapshot:1,contact_outcome:'follow_up'},
  {candidate_uid:'c-declined',name:'',in_latest_snapshot:1,contact_outcome:'declined',contact_revision:7,reference_only:true,can_reconfirm:true},
];
const devices = [
  {pack_id:'D01',status:'in_use',current_participant_id:'001',revision:6},
  {pack_id:'D05',status:'returned',current_participant_id:'005',revision:2,light_serial:'LIGHT-01',ax3_serial:'AX3-01',notes:'原备注'},
  {pack_id:'D06',status:'returned',current_participant_id:'006',revision:3}
];
const subjects = [
  {participant_id:'001',name:'待结束',status:'running',revision:4,awaiting_final_morning:0,pack_id:'D01',study_day:14,start_date:'2026-09-01',end_date:'2026-09-14'},
  {participant_id:'002',name:'待结题',status:'running',awaiting_final_morning:1,final_end:'2026-09-14',pack_id:'D02',start_date:'2026-09-01',end_date:'2026-09-14',closeout:{missing:['最终睡前问卷'],pending_uploads:[{date_local:'2026-09-13',upload_uid:'u1'}]}},
  {participant_id:'003',name:'准备中',status:'scheduled',pack_id:'D03',preparation_started_at_utc:'2026-09-15T01:00:00Z'},
];
const qcUrl='/api/v1/web/daily-qc';
const qcCalls=()=>calls.filter(x=>x.url===qcUrl||x.url===qcUrl+'/run').map(x=>x.method+' '+x.url);
function qcSnapshot(afterRun){
  const boundary={type:'first_day_partial',label:'首日请主试核对启动时间'};
  const rows=[
    {participant_id:'001',issues:[boundary],light_records_total:afterRun?7033:7011},
    {participant_id:'002',issues:[boundary,{type:'missing_light',label:'Lighting未上传'}],light_records_total:0},
    {participant_id:'004',issues:[boundary],light_records_total:afterRun?7044:7022},
  ].map(row=>({
    ...row, date_local:'2026-09-01',study_day:1,status:'missing',missing_items:row.issues.map(x=>x.label).join('、'),
    lighting:row.light_records_total?'valid':'missing',
    ...(row.light_records_total?{light_record_start:'2026-09-01T08:00:00',light_record_end:'2026-09-02T04:00:00',light_coverage_minutes:1200}:{}),
  }));
  return {summary:{total:rows.length,ok:0,missing:rows.length,pending:0},rows:afterRun?rows.reverse():rows};
}
const baseState = {study_title:'测试实验',participant_id:'001',study_timezone:'Asia/Shanghai',status:'running',mode:'study',study_day:14,total_days:14,experiment_date_local:'2026-09-14',progress:{percent:0},gps:{status:'live'},forms:[],lighting_tasks:[],field_reminders:{morning_restart:{show:false}},notice:'测试提示'};
let portalState = {...baseState,mode:'preparation',progress:{percent:100,completed:2,expected:2},lighting_tasks:[{is_test:true,test_passed:true,status:'insufficient',quality:'insufficient',date_local:'2026-09-15',time_scope:{range:'教学测试'},valid_pct:0.01}]};
let failRefresh = false, losePostResponse = false, questionnairePosts = 0;
function form(day, history=false){return {key:'morning',version:'formal_v1',task_id:`morning:${day}`,title:'晨间问卷',date_local:day,experiment_date_local:day,calendar_date_local:'2026-09-15',study_day:1,total_days:14,is_makeup:history,is_history:history,completed:false,questions:[],time_scope:{range:day,label:'晨间',explanation:'按所选日期填写'}}}

(async()=>{
 const browser=await chromium.launch({headless:true,...(process.env.CHROMIUM_PATH?{executablePath:process.env.CHROMIUM_PATH}:{})});
 try{
  const context=await browser.newContext({viewport:{width:1440,height:960}});
  await context.route('**/*', async route=>{
   const request=route.request(),u=new URL(request.url()),method=request.method();
   const body=request.postDataJSON?.() || null;
   calls.push({url:u.pathname,method,body});
   const json=(data,status=200)=>route.fulfill({status,contentType:'application/json',body:JSON.stringify(data)});
   if(u.pathname==='/admin')return route.fulfill({contentType:'text/html',body:fs.readFileSync(path.join(web,'index.html'),'utf8')});
   if(u.pathname==='/admin/app.js')return route.fulfill({contentType:'application/javascript',body:JSON.parse(fs.readFileSync(path.join(web,'admin_scripts.json'),'utf8')).map(f=>fs.readFileSync(path.join(web,f),'utf8')).join('\n;\n')});
   if(u.pathname==='/admin/style.css'){
     const readSheet=f=>fs.readFileSync(path.join(web,f),'utf8');
     const css=JSON.parse(readSheet('admin_styles.json')).map(readSheet).join('\n');
     return route.fulfill({contentType:'text/css',body:css});
   }
   if(u.pathname==='/api/v1/web/me')return json({username:'test',role:'pi',date_local:'2026-09-15',csrf_token:'test'});
   if(u.pathname==='/api/v1/web/dashboard')return json({metrics:{},running:[],incidents:[]});
   if(u.pathname==='/api/v1/web/candidates')return json(candidates);
   if(u.pathname==='/api/v1/web/recruitment')return json({
     totals:{assigned:3,started:2,completed:1},sources:['S0 / pilot'],
     enrolled:{total:2,age35:1},completed:{total:1},
     reports:[{id:'001',status:'unknown',completed:false,revision:0},{id:'002',status:'requested',completed:true,revision:0,from_s2:true}]
   });
   if(u.pathname==='/api/v1/web/recruitment/reports/002')return json({status:'delivered',revision:2});
   if(u.pathname.endsWith('/c-declined/contact')){
     Object.assign(candidates[2],{contact_outcome:'reconfirmed',contact_revision:8,reference_only:false,can_reconfirm:false});
     return json({ok:true});
   }
   if(u.pathname.endsWith('/c-declined/promote'))return json({participant_id:'003'});
   if(u.pathname.endsWith('/contact'))return json({ok:true});
   if(u.pathname==='/api/v1/web/devices'){
     if(method==='GET')return json(devices);
     const pack=devices.find(x=>x.pack_id===body.pack_id);
     if(!pack||body.expected_revision!==pack.revision)return json({detail:'设备已变化'},409);
     Object.assign(pack,{status:body.status,notes:body.notes,current_participant_id:'',revision:pack.revision+1});
     return json({ok:true});
   }
   if(u.pathname.endsWith('/flow') || u.pathname.endsWith('/replace-device'))return json({ok:true});
   if(u.pathname==='/api/v1/web/device-assignments')return json([]);
   if(u.pathname==='/api/v1/web/subjects')return json(subjects);
   if(u.pathname==='/api/v1/web/subjects/001/activity-diaries'){
     const sample={version:'activity_v1',is_workday:1,submitted_at_utc:'2026-09-15T00:01:00Z',
        study_timezone:'Asia/Shanghai',segments:[{start:1400,end:1455,activity:'vehicle'}],
        short_outings:[{hour:12,minutes:15}],outings_status:'added',
        hours:[{hour:12,work:45,outdoor:15,short_outdoor:15},{hour:24,vehicle:15,unreported:45}]};
     return json([{...sample,date_local:'2026-09-14',study_day:14,template_date:'2026-09-11',mode:'morning',
                   version:'activity_v2',outdoor_status:'reported',vehicle_status:'reported'},
                  {...sample,date_local:'2026-09-11',study_day:11,template_date:'',mode:'evening',
                   short_outings:[],outings_status:'unreported',hours:[{hour:24,vehicle:15,unreported:45}]}]);
   }
   if(u.pathname==='/api/v1/web/subjects/002/activity-diaries')return json([]);
   if(u.pathname===qcUrl&&method==='GET')return json(qcSnapshot(false));
   if(u.pathname===qcUrl+'/run'&&method==='POST')return json(qcSnapshot(true));
   if(u.pathname==='/api/v1/web/lighting'){
     const row={participant_id:'001',date_local:'2026-09-01',upload_uid:'sample-01',
       original_filename:'example.csv',upload_status:'uploaded',records_valid:7011,records_total:7100,valid_pct:98.7};
     return json(['participant_id','date_local'].every(k=>!u.searchParams.get(k)||u.searchParams.get(k)===row[k])?[row]:[]);
   }
   if(u.pathname.endsWith('/cancel-preparation'))return json({ok:true});
   if(u.pathname.endsWith('/withdraw'))return json({ok:true,status:'withdrawn'});
   if(u.pathname==='/api/v1/web/incidents')return json(method==='GET'?[]:{incident_uid:'field-test'});
   if(u.pathname==='/p/test')return route.fulfill({contentType:'text/html',body:fs.readFileSync(path.join(web,'participant.html'),'utf8')});
   if(u.pathname==='/api/v1/portal/test'){
    if(failRefresh){failRefresh=false;return json({detail:'模拟刷新失败'},503)}
    return json(portalState);
   }
   if(u.pathname.endsWith('/questionnaires/morning')){
    questionnairePosts++;
    portalState.questionnaire_receipts={['morning:'+body.date_local]:{
      form_version:body.form_version,client_submitted_at_utc:body.client_submitted_at_utc,
      submitted_at_utc:'2026-09-15T00:01:00Z',
    }};
    portalState.forms=portalState.forms.map(f=>({...f,completed:true}));
    if(losePostResponse){losePostResponse=false;return route.abort('failed')}
    failRefresh=true;return json({ok:true});
   }
   return route.fulfill({status:404,body:'External resources blocked in offline test'});
  });
  await require('./brand_assets.js')(context);
  const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));
  const openSubjectPanel=async pid=>{
    const toggle=page.locator('[data-subject-more="'+pid+'"]');
    if(await toggle.getAttribute('aria-expanded')==='false')await toggle.click();
    await page.locator('#subjectRows tr[data-subject-panel="'+pid+'"]').waitFor();
  };
  await page.goto('http://localhost/admin');
  await page.click('[data-tab="candidates"]');
  await page.waitForSelector('[data-profile="c-blank-2"]');
  assert.equal(await page.locator('#candidateRows tr').count(),2);
  page.on('dialog',dialog=>dialog.accept());
  await page.locator('#candidateRows tr').nth(1).getByText('记录联系',{exact:true}).click();
  await page.selectOption('#candidateOutcome','follow_up');
  await page.fill('#candidateFollowup','明天联系');
  await Promise.all([page.waitForResponse('**/c-blank-2/contact'),page.click('#candidateContactSave')]);
  assert.deepEqual(calls.find(x=>x.url.endsWith('/c-blank-2/contact')).body,{outcome:'follow_up',next_action:'明天联系'});
  assert(calls.some(x=>x.url.endsWith('/c-blank-2/contact')));
  assert(!calls.some(x=>x.url.endsWith('/c-blank-1/contact')));
  await page.selectOption('#candidateStatus','reference');
  await page.waitForSelector('[data-reconfirm="c-declined"]');
  assert.equal(await page.locator('[data-promote="c-declined"],[data-contact="c-declined"]').count(),0);
  await Promise.all([page.waitForResponse('**/c-declined/contact'),page.click('[data-reconfirm="c-declined"]')]);
  assert.deepEqual(calls.find(x=>x.url.endsWith('/c-declined/contact')).body,{outcome:'reconfirmed',contact_revision:7});
  await page.selectOption('#candidateStatus','needs_action');
  await page.click('[data-promote="c-declined"]');
  await page.fill('#pId','003');
  await Promise.all([page.waitForResponse('**/c-declined/promote'),page.click('#promoteSubmit')]);
  assert.equal(calls.find(x=>x.url.endsWith('/c-declined/promote')).body.contact_revision,8);
  await page.waitForSelector('#promoteDialog',{state:'hidden'});
  await page.locator('#recruitment > summary').click();
  await page.waitForSelector('#reportSelect');
  await page.locator('#recruitResults details summary').click();
  assert.match(await page.locator('#recruitResults').innerText(),/固定位置 × 日光受限/);
  await page.selectOption('#reportSelect','001');
  assert.equal(await page.locator('#reportChoice option[value=delivered]').isDisabled(),true);
  await page.selectOption('#reportSelect','002');
  assert.equal(await page.inputValue('#reportChoice'),'requested');
  assert.match(await page.locator('#reportSelect option:checked').innerText(),/S2/);
  assert.equal(await page.locator('#deskBatch,#pBatch,#seBatch,#recruitBatch').count(),0);
  await page.selectOption('#reportChoice','delivered');
  await Promise.all([page.waitForResponse('**/recruitment/reports/002'),page.click('#reportSave')]);
  assert.deepEqual(calls.find(x=>x.url.endsWith('/reports/002')).body,{status:'delivered',revision:0,expected_status:'requested'});
  await page.click('[data-profile="c-blank-1"]');
  await page.click('[data-promote="c-blank-1"]');
  assert.equal(await page.locator('#pPack').count(),0);
  await page.fill('#pStart','2026-09-20');
  assert.equal(await page.inputValue('#pEnd'),'2026-10-03');
  await page.click('[data-close="promoteDialog"]');
  candidates.push(...Array.from({length:1000},(_,i)=>({
    candidate_uid:'pool-'+i,name:'sample-'+i,in_latest_snapshot:1,contact_outcome:'uncontacted'
  })));
  await page.evaluate(()=>renderCandidates());
  assert.equal(await page.locator('#candidateRows tr').count(),50);
  await page.click('#candidateNext');
  assert.equal(await page.locator('#candidateRows tr').count(),50);
  await page.fill('#candidateSearch','sample-999');
  assert.equal(await page.locator('#candidateRows tr').count(),1);
  await page.click('[data-profile="pool-999"]');
  await page.click('[data-edit-candidate="pool-999"]');
  assert.equal(await page.inputValue('#eName'),'sample-999');
  await page.click('[data-close="candidateEditDialog"]');
  await page.click('[data-tab="devices"]');
  await page.click('[data-edit-device="D05"]');
  assert.equal(await page.inputValue('#dLight'),'LIGHT-01');
  assert.equal(await page.inputValue('#dAx3'),'AX3-01');
  assert.equal(await page.inputValue('#dStatus'),'returned');
  assert.deepEqual(await page.locator('#dStatus option').allTextContents(),['待整备','暂不可用']);
  await page.fill('#dNotes','故障待修');await page.selectOption('#dStatus','repair');
  await Promise.all([page.waitForResponse(r=>r.url().endsWith('/devices')&&r.request().method()==='POST'),page.click('#saveDeviceBtn')]);
  const saved=calls.find(x=>x.url.endsWith('/devices')&&x.method==='POST').body;
  assert.deepEqual(saved,{pack_id:'D05',light_serial:'LIGHT-01',ax3_serial:'AX3-01',status:'repair',notes:'故障待修',expected_revision:2});
  await page.waitForSelector('#deviceEditor',{state:'hidden'});
  assert.equal(await page.locator('[data-flow="D05"]').count(),0);
  await Promise.all([page.waitForResponse('**/devices/D06/flow'),page.click('[data-flow="D06"]')]);
  assert.deepEqual(calls.find(x=>x.url.endsWith('/devices/D06/flow')).body,{action:'make-available',expected_revision:3});
  await page.click('[data-tab="subjects"]');
  await openSubjectPanel('003');
  assert.equal(await page.locator('[data-activity-diary="003"]').count(),0);
  assert(await page.locator('[data-skip-preparation-test="003"]').isVisible());
  await page.click('[data-subject-cancel="003"]');
  await page.fill('#cancelPrepReason','延期');await page.click('#cancelPrepSubmit');
  assert.equal(await page.locator('#cancelPreparationDialog').evaluate(x=>x.open),true);
  assert(!calls.some(x=>x.url.endsWith('/cancel-preparation')));
  await page.selectOption('#cancelPrepSent','sent');await page.click('#cancelPrepSubmit');
  await page.waitForSelector('#cancelPreparationDialog:not([open])',{state:'attached'});
  assert(calls.find(x=>x.url.endsWith('/cancel-preparation')).body.device_sent===true);
  const active=page.locator('#subjectRows tr[data-participant-id="001"]');
  await active.waitFor();
  await openSubjectPanel('001');
  await page.click('[data-activity-diary="001"]');
  await page.waitForSelector('#activityDiaryDate');
  const diaryBody=page.locator('#activityDiaryBody');
  assert.match(await diaryBody.innerText(),/次晨补填.*沿用并核对 2026-09-11/);
  assert.match(await diaryBody.innerText(),/户外 · 有时段记录.*乘车 · 有时段记录/);
  assert.match(await diaryBody.innerText(),/次日 00:15/);
  await diaryBody.locator('summary').click();
  assert.match(await diaryBody.innerText(),/室内工作或学习 45 分钟.*其中短时户外 15 分钟/);
  await page.selectOption('#activityDiaryDate','1');
  assert.match(await diaryBody.innerText(),/睡前填写.*直接填写/);
  assert.match(await diaryBody.innerText(),/额外短时户外 · 未填/);
  await page.click('[data-close="activityDiaryDialog"]');
  await openSubjectPanel('002');
  await page.click('[data-activity-diary="002"]');
  await diaryBody.getByText('暂无已提交的活动日记。').waitFor();
  assert.equal(await page.locator('#activityDiaryDate').isVisible(),false);
  await page.click('[data-close="activityDiaryDialog"]');
  assert.equal(await page.locator('#tab-system a[href="/api/v1/web/activity-diaries/export"]').count(),1);
  devices.push({pack_id:'D04',status:'available',revision:8});
  await openSubjectPanel('001');
  await page.click('[data-subject-swap="001"]');
  await page.waitForSelector('#replaceDeviceDialog[open]');
  assert.equal(await page.inputValue('#replacePack'),'');
  await page.selectOption('#replacePack','D04');
  await page.evaluate(()=>{Object.assign(subjectCache.find(x=>x.participant_id==='001'),{pack_id:'D08',revision:5})});
  await Promise.all([page.waitForResponse('**/subjects/001/replace-device'),page.click('#replaceDeviceSubmit')]);
  const replacement = calls.find(x=>x.url.endsWith('/replace-device')).body;
  assert.deepEqual([replacement.previous_pack_id,replacement.pack_id],['D01','D04']);
  assert.deepEqual([replacement.expected_revision,replacement.pack_revision],[4,8]);
  await page.waitForSelector('#replaceDeviceDialog:not([open])',{state:'attached'});
  await openSubjectPanel('001');
  for(const action of ['onboarding','edit-subject','end-study']){
    const button=page.locator('[data-'+action+'="001"]');
    assert.equal(await button.count(),1);
    assert(await button.isVisible());
  }
  assert.match(await active.locator('.study-progress').innerText(),/Day\s*14/);
  assert.equal(await page.locator('[data-skip-preparation-test="001"]').count(),0);
  await page.click('[data-subject-hold="001"]');
  assert.equal(await page.inputValue('#iPid'),'001');
  assert.equal(await page.inputValue('#iDate'),'');
  assert(await page.isChecked('#iHold'));
  assert.match(await page.innerText('#holdScope'),/全部日期/);
  await page.click('[data-close="incidentDialog"]');
  assert(!calls.some(x=>x.url.endsWith('/incidents')&&x.method==='POST'));
  await active.locator('[data-end-study]').click();
  assert.equal(await page.inputValue('#endStudyType'),'normal');
  assert.equal(await page.inputValue('#endStudyDate'),'2026-09-14');
  assert.equal(await page.locator('#endStudyDate').isEditable(),false);
  await page.selectOption('#endStudyType','early');
  assert(await page.locator('#endStudyDate').isEditable());
  await page.selectOption('#endStudyType','normal');
  assert.equal(await page.inputValue('#endStudyDate'),'2026-09-14');
  assert.equal(await page.locator('#endStudyDate').isEditable(),false);
  await page.click('[data-close="endStudyDialog"]');
  await page.click('[data-end-study="002"]');
  assert.match(await page.locator('#endStudySummary').innerText(),/最终睡前问卷/);
  assert.match(await page.locator('#endStudySummary').innerText(),/2026-09-13/);
  await page.selectOption('#endStudyType','force');assert.match(await page.locator('#endStudyHint').innerText(),/不能继续补填/);
  await page.click('[data-close="endStudyDialog"]');
  await active.locator('[data-end-study]').click();
  await page.selectOption('#endStudyType','withdraw');
  await page.click('#endStudySubmit');
  await page.fill('#withdrawConfirm','002');
  assert(await page.locator('#withdrawSubmit').isDisabled());
  await page.fill('#withdrawConfirm','001');
  await Promise.all([page.waitForResponse('**/subjects/001/withdraw'),page.click('#withdrawSubmit')]);
  const stop=calls.find(x=>x.url.endsWith('/withdraw'));
  assert.deepEqual(stop.body,{confirm_participant_id:'001',expected_revision:4,reason:''});
  await page.waitForSelector('#withdrawDialog:not([open])',{state:'attached'});
  await page.click('#incidentQuick');
  await page.waitForSelector('#incidentDialog[open]');
  assert.equal(await page.inputValue('#iPid'),'');
  assert.equal(await page.isChecked('#iHold'),false);
  await page.fill('#iPid','001');
  await page.fill('#iDate','2026-09-04');
  await page.fill('#iSummary','设备故障');
  await page.check('#iHold');
  assert.match(await page.innerText('#holdScope'),/2026-09-04/);
  await Promise.all([page.waitForResponse(r=>r.url().endsWith('/incidents')&&r.request().method()==='POST'),page.click('#addIncidentBtn')]);
  const incident=calls.find(x=>x.url.endsWith('/incidents')&&x.method==='POST');
  assert.equal(incident.body.hold_contact,true);
  assert.equal(incident.body.participant_id,'001');
  assert.equal(incident.body.date_local,'2026-09-04');
  await page.waitForSelector('#incidentDialog',{state:'hidden'});
  await page.click('[data-tab="qc"]');
  await page.waitForSelector('[data-qc-contact="002"]');
  assert.equal(await page.locator('[data-qc-contact]').count(),1);
  assert.equal(await page.locator('[data-qc-contact]').getAttribute('data-issues'),'Lighting未上传');
  const qcRow=pid=>page.locator('#qcRows tr').filter({has:page.getByText(pid,{exact:true})});
  assert.match(await qcRow('001').innerText(),/7011/);
  assert.match(await qcRow('004').innerText(),/7022/);
  assert.deepEqual(qcCalls(),['GET '+qcUrl]);
  await Promise.all([page.waitForResponse('**/daily-qc/run'),page.click('#runQcBtn')]);
  await page.waitForSelector('#runQcBtn:enabled');
  assert.deepEqual(qcCalls(),['GET '+qcUrl,'POST '+qcUrl+'/run']);
  assert.match(await qcRow('001').innerText(),/7033/);
  assert.match(await qcRow('004').innerText(),/7044/);
  assert.doesNotMatch(await qcRow('002').innerText(),/7033|7044/);
  assert.doesNotMatch(await page.locator('#qcRows').innerText(),/7011|7022/);
  assert(!calls.some(x=>x.url==='/api/v1/web/lighting'));
  await page.click('[data-review="uploads"]');
  await page.waitForSelector('#lightingRows [data-check-upload="sample-01"]');
  assert.match(await page.innerText('#lightingRows'),/example\.csv/);
  await page.fill('#uploadPid','002');
  await page.fill('#uploadDate','2026-09-01');
  await Promise.all([
    page.waitForResponse(r=>{
      const u=new URL(r.url());
      return u.pathname==='/api/v1/web/lighting'&&u.searchParams.get('participant_id')==='002'
        &&u.searchParams.get('date_local')==='2026-09-01';
    }),
    page.click('#uploadFind [type="submit"]')
  ]);
  await page.locator('#lightingRows').getByText('没有符合条件的光谱原件').waitFor();
  await page.click('#uploadFind [type="reset"]');
  await page.waitForSelector('#lightingRows [data-check-upload="sample-01"]');
  assert.equal(await page.inputValue('#uploadPid'),'');
  assert.equal(await page.inputValue('#uploadDate'),'');
  assert.deepEqual(qcCalls(),['GET '+qcUrl,'POST '+qcUrl+'/run']);

  await page.setViewportSize({width:390,height:844});await page.goto('http://localhost/p/test');
  await page.waitForSelector('#home:not(.hidden)');
  assert.match(await page.locator('#currentTasks').innerText(),/教学测试通过/);
  assert.match(await page.locator('#currentSummary').innerText(),/当前任务已完成/);
  assert.doesNotMatch(await page.locator('#currentTasks').innerText(),/7200|不足/);
  portalState={...baseState,forms:[form('2026-09-14'),form('2026-09-01',true)],lighting_tasks:[{status:'missing',date_local:'2026-09-01',is_makeup:true,is_history:true,study_day:1,time_scope:{range:'9月1日'}}]};
  await page.reload();await page.waitForSelector('#home:not(.hidden)');
  assert.equal(await page.locator('#historyTasks [data-form]').count(),1);
  assert.equal(await page.locator('#historyTasks [data-lighting]').count(),1);
  assert.equal(await page.locator('#historyPanel').evaluate(x=>x.open),false);
  await page.click('#historySummary');await page.click('#historyTasks [data-form]');
  assert.match(await page.locator('#formScope').innerText(),/2026-09-01/);
  await page.click('#backBtn');await page.click('#currentTasks [data-form]');
  await page.click('#submitBtn');await page.waitForSelector('#home:not(.hidden)');
  assert.equal(questionnairePosts,1);
  assert.match(await page.locator('#submissionNotice').innerText(),/已保存/);
  assert.equal(await page.locator('#currentTasks [data-form]').isDisabled(),true);
  assert.equal(await page.locator('#morningReminder').isVisible(),false);
  assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
  portalState={...baseState,forms:[form('2026-09-14')]};losePostResponse=true;
  await page.reload();await page.waitForSelector('#home:not(.hidden)');
  await page.click('#currentTasks [data-form]');await page.click('#submitBtn');await page.waitForSelector('#home:not(.hidden)');
  assert.match(await page.locator('#submissionNotice').innerText(),/已有提交记录/);
  assert.equal(questionnairePosts,2);
  assert.deepEqual(errors,[]);
  console.log(JSON.stringify({passed:['activity diary review, day switching and empty state','immediate stop requires matching ID','hold reminders for one exposure day','device return flow','stale replacement retains previous pack','candidate action filter and stable identity','device edit preserves serials and blocks restock when unavailable','cancel requires physical disposition','running controls and prepared subject skip action','normal exposure end locks day 14 on day 15','closeout shows outstanding tasks','first-day boundary excluded from participant reminders','single QC snapshot per operation with correct participant records','separate lighting queries and reset','short teaching test shown as passed','collapsed dated historical tasks','saved form survives refresh failure','lost submit response verified','mobile width and final-morning reminder'],errors}));
 }finally{await browser.close()}
})().catch(error=>{console.error(error);process.exitCode=1});
