// Offline Playwright. Exercise actual versioned definitions and page JS, with no server or device.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {execFileSync} = require('node:child_process');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const html = fs.readFileSync(path.resolve(__dirname,'../app/web/participant.html'),'utf8');
const forms = JSON.parse(execFileSync(process.env.PYTHON || 'python',[
  '-B','-X','utf8','-c','import json,runpy; print(json.dumps(runpy.run_path("app/modules/questionnaire/forms.py")["FORMS"]))'
],{cwd:path.resolve(__dirname,'..'),encoding:'utf8'}));
const day='2026-09-01', today='2026-09-02';
const task=(key,datestr=day)=>({...forms[key], date_local:datestr, task_id:key+':'+datestr, version:'formal_v2',
  calendar_date_local:today, experiment_date_local:datestr, study_day:1, completed:false,
  time_scope:{range:'实际日期'},moment_available:true});
const state={participant_id:'SYNTH',study_title:'试点',status:'running',mode:'study',study_day:2,total_days:14,
  study_timezone:'Asia/Shanghai',calendar_date_local:today,experiment_date_local:today,
  forms:[task('morning'),task('evening')],questionnaire_receipts:{},progress:{},lighting_tasks:[],
  gps:{status:'stale'},field_reminders:{choose_phase:true,morning_open:true,needs_recording:true,
    morning_restart:{show:true},evening_charge:{show:false,text:'睡前问卷已完成，请充电'}}};
(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.CHROMIUM_PATH||undefined});
  try{
    const page=await browser.newPage({viewport:{width:350,height:700}});
    const errors=[],posts=[];
    page.setDefaultTimeout(5000);
    page.on('pageerror',e=>errors.push(e.message));
    await page.addInitScript(()=>{
      window.calls=[];
      window.LEHUEPortal={formHandled:(...args)=>window.calls.push(args)};
      document.addEventListener('DOMContentLoaded',()=>{
        if(location.search==='?wake')window.lehueOpenReminder('morning','2026-09-01');
      });
    });
    let offline=false;
    await page.route('**/*',async route=>{
      const request=route.request(), url=new URL(request.url());
      if(url.pathname.startsWith('/p/'))return route.fulfill({contentType:'text/html',body:html});
      if(!url.pathname.startsWith('/api/v1/portal/'))return route.abort();
      if(offline)return route.abort();
      if(request.method()==='GET'){
        await new Promise(done=>setTimeout(done,50));
        return route.fulfill({json:state});
      }
      const key=url.pathname.split('/').pop(), body=request.postDataJSON();
      posts.push(body);
      state.forms.find(t=>t.key===key).completed=true;
      state.questionnaire_receipts[key+':'+body.date_local]={
        form_version:body.form_version,client_submitted_at_utc:body.client_submitted_at_utc};
      return route.fulfill({json:{ok:true}});
    });
    const visit=async (path='')=>{await page.goto('http://localhost/p/synthetic'+path)};
    const press=async(key,value)=>page.check('[name=q_'+key+'][value="'+value+'"]');
    const open=()=>page.waitForSelector('#formView:not(.hidden)');
    const home=()=>page.waitForSelector('#home:not(.hidden)');
    await visit('?wake');
    await open();
    assert.equal(await page.locator('#questions input').first().getAttribute('name'),'q_alertness');
    assert.equal(await page.locator('#questions .scale-options').count(),6);
    await press('alertness','alert');
    await page.waitForSelector('#recorderHint:not([hidden])');
    assert((await page.innerText('#recorderHint')).includes('已暂存'));
    await visit();
    await home();
    assert(await page.isHidden('#morningReminder'));
    assert(await page.isVisible('#phasePicker'));
    await page.click('[data-phase=morning]');
    assert(await page.isChecked('input[name=q_alertness][value=alert]'));
    await page.fill('[data-answer=bedtime]','23:00');
    await page.fill('[data-answer=wake_time]','07:10');
    await page.evaluate(()=>document.querySelectorAll('.scale-options').forEach(el=>el.querySelector('input[value="0"]').click()));
    await press('sleep_influences','none');
    await press('sleep_influences','caffeine');
    await press('sleep_influences','medication');
    await page.click('#submitBtn');
    await home();
    assert.equal(posts.length,1);
    assert.match(posts[0].alertness_at_utc,/Z$/);
    assert.deepEqual(posts[0].answers.sleep_influences,['caffeine','medication']);
    assert.deepEqual(await page.evaluate(()=>window.calls),[['morning',day]]);
    await page.evaluate(()=>window.lehueOpenReminder('morning','2026-09-01'));
    assert(await page.isHidden('#formView'));
    const late={...task('evening'),is_makeup:true,moment_available:false};
    late.questions=late.questions.map(q=>q.moment?{...q,required:false}:q);
    state.forms=[late];
    state.field_reminders.choose_phase=false;
    await visit();
    await home();
    await page.evaluate(()=>window.lehueOpenReminder('evening','2026-09-01'));
    assert(await page.isHidden('#formView'));
    await page.click('#makeupTasks [data-form]');
    assert(await page.isHidden('[name=q_alertness]'));
    assert(await page.isHidden('[name=q_next_wake_constraint]'));
    await page.click('#backBtn');
    state.forms=[task('evening',today)];
    state.field_reminders.morning_open=false;
    state.reminder_paused_dates=[today];
    await visit();
    await home();
    await page.evaluate(()=>window.lehueOpenReminder('evening','2026-09-02'));
    assert(await page.isHidden('#formView'));
    state.reminder_paused_dates=[];
    await visit();
    await home();
    await page.evaluate(()=>window.lehueOpenReminder('evening','2026-09-02'));
    await open();
    await press('alertness','alert');
    await page.evaluate(()=>document.querySelectorAll('.scale-options').forEach(el=>el.querySelector('input[value="0"]').click()));
    await press('nap_duration','none');
    assert(await page.isHidden('[data-question=wear_periods]'));
    await press('wear_events','light_off');
    await press('wear_events','phone_away');
    await press('wear_periods','morning');
    await press('wear_events','uncertain');
    assert(!await page.isChecked('input[name=q_wear_events][value=light_off]'));
    assert(!await page.isChecked('input[name=q_wear_periods][value=morning]'));
    await press('wear_events','ax3_off');
    await press('wear_periods','unknown');
    await press('next_wake_constraint','yes');
    offline=true;
    await page.click('#submitBtn');
    await home();
    assert.deepEqual(await page.evaluate(()=>window.calls),[['evening',today]]);
    assert.equal(posts.length,1);
    offline=false;
    await page.click('#retrySync');
    await page.waitForFunction(()=>document.querySelector('#retrySync').classList.contains('hidden'));
    assert.deepEqual(posts[1].answers.wear_events,['ax3_off']);
    assert.deepEqual(posts[1].answers.wear_periods,['unknown']);
    assert.equal(posts[1].answers.next_wake_constraint,'yes');
    state.forms=[task('s2')];
    await visit();
    await home();
    await page.click('#currentTasks [data-form]');
    await press('routine_change','usual');
    await page.click('[data-none=special_events]');
    await page.click('[data-none=location_or_schedule_change]');
    await press('burden','none');
    await press('report_preference','yes');
    await page.click('#submitBtn');
    await home();
    assert.equal(posts[2].answers.special_events,'无');
    assert.equal(posts[2].answers.location_or_schedule_change,'无');
    // Before the morning receipt the server still offers both phases. Preserve the one
    // immediate answer recorded at bedtime without requiring a guess for the other.
    state.field_reminders.choose_phase=true;
    state.field_reminders.morning_open=true;
    for(const [saved,value,missing,date,wakeDay] of [
      ['alertness','alert','next_wake_constraint','2026-09-03','2026-09-04'],
      ['next_wake_constraint','yes','alertness','2026-09-04','2026-09-05'],
    ]){
      state.calendar_date_local=wakeDay;
      state.forms=[task('morning',date),task('evening',date)];
      await visit();
      await home();
      await page.click('[data-phase=evening]');
      await press(saved,value);
      await page.waitForFunction(()=>document.querySelector('#formDraftNotice').textContent.includes('已加密暂存'));
      const stamp=await page.evaluate(()=>currentForm.alertnessAt);
      await visit();
      await home();
      await page.click('[data-phase=morning]');
      await page.click('#backBtn');
      await page.click('#makeupTasks [data-form]');
      const recorded=page.locator('[name=q_'+saved+']:checked');
      assert(await recorded.isDisabled());
      assert.equal(await recorded.inputValue(),value);
      assert(await page.isHidden('[name=q_'+missing+']'));
      await page.evaluate(()=>document.querySelectorAll('.scale-options').forEach(el=>el.querySelector('input[value="0"]').click()));
      await press('nap_duration','none');
      await press('wear_events','none');
      offline=saved==='alertness';
      const start=posts.length;
      await page.click('#submitBtn');
      await home();
      if(offline){
        assert.equal(posts.length,start);
        offline=false;
        await visit();
        await page.waitForFunction(()=>document.querySelector('#retrySync').disabled===false&&
          document.querySelector('#submissionNotice').textContent.includes('已保存'));
      }else{
        assert(await page.isVisible('#morningReminder'));
      }
      assert.equal(posts.length,start+1);
      const sent=posts.at(-1);
      assert.equal(sent.date_local,date);
      assert.equal(sent.after_waking,true);
      assert(!sent.recall_only);
      assert.equal(sent.answers[saved],value);
      assert.equal(sent.answers[missing],'');
      assert.equal(sent.alertness_at_utc||'',stamp);
    }
    assert.deepEqual(errors,[]);
    console.log('PASS formal_v2 reminders, quick-save and recovery, exclusions, recall, offline retry, S2');
  }finally{await browser.close()}
})().catch(err=>{console.error(err);process.exitCode=1});
