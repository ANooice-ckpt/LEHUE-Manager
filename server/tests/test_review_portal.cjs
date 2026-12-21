// Standalone Playwright regression. Every request is intercepted locally.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const html = fs.readFileSync(path.resolve(__dirname, '../app/web/participant.html'), 'utf8');

(async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.CHROMIUM_PATH || undefined});
  try {
    const context = await browser.newContext({viewport:{width:390,height:840}});
    const page = await context.newPage();
    const errors = [], posts = [];
    page.on('pageerror', e => errors.push(e.message));
    page.setDefaultTimeout(5000);
    const day = '2026-09-01', id = 'morning:'+day;
    const form = {key:'morning', task_id:id, title:'历史问卷', version:'formal_v1', date_local:day,
      experiment_date_local:day, calendar_date_local:'2026-09-05', study_day:1, total_days:14,
      is_makeup:true, is_history:true, completed:false, time_scope:{range:day},
      questions:[{type:'text', key:'answer', label:'反馈', required:true}]};
    const original = 'synthetic-first-link';
    const snapshot = {participant_id:'001', status:'running', study_day:5, total_days:14,
      gps:{status:'live'}, progress:{}, forms:[form], questionnaire_receipts:{}, lighting_tasks:[]};
    let offline = false, lost = false, conflict = false;
    await context.route('**/*', route => {
      const req=route.request(), url=new URL(req.url()), link=url.pathname.split('/')[4];
      if(url.pathname.startsWith('/p/'))return route.fulfill({contentType:'text/html',body:html});
      if(!url.pathname.startsWith('/api/v1/portal/'))return route.abort();
      if(req.method()==='POST'){
        posts.push({link,body:req.postDataJSON()});
        if(offline)return route.abort();
        snapshot.forms=[];
        const attempt=req.postDataJSON().client_submitted_at_utc;
        snapshot.questionnaire_receipts[id]={
          form_version:form.version, submitted_at_utc:'2026-09-05T03:00:00Z',
          client_submitted_at_utc:conflict?'2026-09-04T04:00:00Z':attempt.replace(/Z$/,'000Z'),
        };
        if(conflict)return route.fulfill({status:400,json:{detail:'已提交不同答案'}});
        if(lost)return route.abort();
        return route.fulfill({json:{ok:true}});
      }
      if(offline)return route.abort();
      return route.fulfill({json:{...snapshot,participant_id:link==='second-person'?'002':'001'}});
    });
    const visit=async link=>{
      await page.goto('http://localhost/p/'+link);
      await page.waitForSelector('#home:not(.hidden)');
    };
    const openForm=async()=>{
      await page.click('#historySummary');
      await page.click('#historyTasks [data-form]');
    };
    const pending=()=>page.waitForFunction(()=>document.querySelector('#draftNotice').textContent.includes('待同步'));
    await visit(original);
    await openForm();
    await page.fill('textarea','synthetic-answer');
    await page.waitForFunction(()=>document.querySelector('#formDraftNotice').textContent.includes('加密'));
    const stored=await page.evaluate(()=>JSON.stringify(localStorage));
    assert(!stored.includes('synthetic-answer')&&!stored.includes(original));
    await visit(original);
    await openForm();
    assert.equal(await page.inputValue('textarea'),'synthetic-answer');
    assert.equal(posts.length,0);
    const stale=await context.newPage();
    stale.setDefaultTimeout(5000);
    await stale.goto('http://localhost/p/'+original);
    await stale.click('#historySummary');
    await stale.click('#historyTasks [data-form]');
    offline=true;
    await page.click('#submitBtn');
    await pending();
    await stale.fill('textarea','different-answer');
    await stale.click('#submitBtn');
    await stale.waitForFunction(()=>document.querySelector('#formError').textContent.includes('其他页面'));
    await stale.close();
    assert.equal(posts.length,1);
    offline=false;
    for(const other of ['second-person','reset-link']){
      await visit(other);
      await openForm();
      assert.equal(await page.inputValue('textarea'),'');
      assert.equal(posts.length,1);
    }
    form.version='formal_v2';
    await visit(original);
    await page.waitForFunction(()=>document.querySelector('#draftNotice').textContent.includes('暂停同步'));
    assert.equal(posts.length,1);
    await openForm();
    assert(await page.isDisabled('#submitBtn'));
    assert.equal(await page.locator('#questions textarea').count(),0);
    assert.equal(await page.evaluate(()=>localStorage.length),1);
    form.version='formal_v1';
    lost=true;
    await visit(original);
    await page.waitForFunction(()=>document.querySelector('#submissionNotice').textContent.includes('已有提交记录'));
    assert.equal(posts.length,2);
    assert.deepEqual(posts[1],posts[0]);
    assert.equal(posts[0].body.answers.answer,'synthetic-answer');
    assert.equal(posts[0].body.date_local,day);
    assert.match(posts[0].body.client_submitted_at_utc,/Z$/);
    assert.equal(await page.evaluate(()=>localStorage.length),0);

    // A different answer won the race. Never claim the local copy was accepted.
    snapshot.forms=[form];
    snapshot.questionnaire_receipts={};
    lost=false;
    conflict=true;
    await visit(original);
    await openForm();
    await page.fill('textarea','local-copy-for-review');
    await page.click('#submitBtn');
    await page.waitForSelector('#heldDrafts:not(.hidden)');
    assert.match(await page.innerText('#draftNotice'),/无法确认与本机答案一致/);
    await page.click('#heldDrafts summary');
    assert.match(await page.innerText('#heldAnswers'),/local-copy-for-review/);
    await visit(original);
    assert.equal(posts.length,3);
    assert.equal(await page.evaluate(()=>localStorage.length),1);
    assert(await page.isHidden('#retrySync'));
    assert(!(await page.evaluate(()=>JSON.stringify(localStorage))).includes('local-copy-for-review'));

    // Expired storage is removed even when the original receipt has since disappeared.
    await page.evaluate(()=>{
      const key=localStorage.key(0);
      localStorage.setItem(key,JSON.stringify({...JSON.parse(localStorage.getItem(key)),expires:Date.now()-1}));
    });
    snapshot.forms=[form];
    snapshot.questionnaire_receipts={};
    await visit(original);
    await openForm();
    assert.equal(await page.inputValue('textarea'),'');
    assert.equal(await page.evaluate(()=>localStorage.length),0);
    assert.equal(posts.length,3);
    assert.deepEqual(errors,[]);
    console.log('Portal drafts, offline retry, identity/version isolation, receipts, conflicting answers and expiry passed');
  }finally{
    await browser.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1});
