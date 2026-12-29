// Render the shipped portal in a phone viewport with only synthetic, intercepted requests.
const fs = require('node:fs');
const path = require('node:path');
const assert = require('node:assert/strict');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const html = fs.readFileSync(path.resolve(__dirname,'../app/web/participant.html'),'utf8');
const task = {version:'activity_v2',mode:'evening',date_local:'2026-09-08',study_day:5,
  available:true,completed:false,is_workday:true,template:{
    date_local:'2026-09-07',segments:[{start:540,end:1080,activity:'work'}],
    vehicle_suggestions:[{start:420,end:480,activity:'vehicle'}]
  }};
const state={status:'running',study_title:'Test',participant_id:'SYNTHETIC',calendar_date_local:task.date_local,
  study_day:5,total_days:14,progress:{},gps:{status:'live'},forms:[],lighting_tasks:[],activity_diaries:[task]};

(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.CHROMIUM_PATH||undefined});
  try{
    const page=await browser.newPage({viewport:{width:320,height:700},hasTouch:true});
    page.setDefaultTimeout(5000);
    const errors=[],posts=[];
    page.on('pageerror',e=>errors.push(e.message));
    page.on('dialog',d=>d.accept());
    await page.route('**/*',route=>{
      const u=new URL(route.request().url());
      if(u.pathname==='/p/synthetic')return route.fulfill({contentType:'text/html',body:html});
      if(u.pathname==='/api/v1/portal/synthetic')return route.fulfill({json:state});
      if(u.pathname==='/api/v1/portal/synthetic/activity-diary'&&route.request().method()==='POST'){
        posts.push(route.request().postDataJSON());
        return route.fulfill({json:{ok:true,date_local:task.date_local}});
      }
      return route.abort();
    });
    const open=async()=>{
      await page.click('[data-diary]');
      await page.waitForSelector('#diaryBody:not([hidden])');
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    };
    const submit=async()=>{
      await page.click('#diarySubmitBtn');
      await page.waitForSelector('#diaryTasks button:disabled');
      assert.equal(await page.evaluate(()=>Object.keys(localStorage).length),0);
      return posts.at(-1);
    };
    await require('./brand_assets.js')(page);
    await page.goto('https://study.example.invalid/p/synthetic');
    await page.waitForSelector('#home .portal-mark img');
    assert(await page.locator('.portal-mark img').evaluate(el=>el.naturalWidth===512));
    assert.equal(await page.locator('.console-time').evaluate(el=>getComputedStyle(el).backgroundColor),'rgb(35, 35, 51)');
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await open();
    assert(await page.isDisabled('#diarySubmitBtn'));
    await page.click('#diarySkip');
    assert.equal(posts.length,0);
    await open();
    await page.click('#diaryNeither');
    const neither=await submit();
    assert.equal(neither.outdoor_status,'none');
    assert.equal(neither.vehicle_status,'none');
    assert.equal(neither.segments.length,0);
    await page.reload();
    await open();
    await page.click('#diaryStatus summary');
    await page.click('#diaryVehicleStatus [data-status=unknown]');
    const unsure=await submit();
    assert.equal(unsure.outdoor_status,'unreported');
    assert.equal(unsure.vehicle_status,'unknown');
    await page.reload();
    await open();
    await page.click('[data-workday="0"]');
    assert(!await page.isVisible('#diaryTemplate'));
    await page.click('[data-workday="1"]');
    await page.click('#diaryTemplate');
    assert.equal(await page.locator('#diaryRanges .diary-row').count(),1);
    assert.equal(await page.locator('#diaryOutings .diary-row').count(),0);
    assert(!await page.isVisible('#diaryPreview[open]'));
    assert.match(await page.innerText('#diarySummary'),/乘车 · 未报告/);
    await page.click('#diaryRideLater');
    await page.click('#diaryRideAccept');
    assert.match(await page.innerText('#diaryRanges'),/08:00–09:00/);
    await page.click('#diaryShort');
    assert.equal(await page.inputValue('#diaryHour'),'');
    assert.equal(await page.inputValue('#diaryMinutes'),'');
    await page.click('#diarySaveRange');
    assert.match(await page.textContent('#diaryError'),/请选择/);
    await page.selectOption('#diaryHour','12');
    await page.click('[data-minutes="15"]');
    await page.click('#diarySaveRange');
    await page.click('#diaryPreview summary');
    assert.match(await page.innerText('#diaryHours'),/12:00.*45 分.*15 分/);
    await page.waitForFunction(()=>Object.keys(localStorage).some(k=>k.startsWith('lehue:activity:')));
    const encrypted=await page.evaluate(()=>Object.values(localStorage).join(''));
    assert(!/"segments"|"vehicle_status"|"short_outings"|SYNTHETIC/.test(encrypted));
    state.participant_id='OTHER';
    await page.reload();
    await open();
    assert.equal(await page.locator('#diaryRanges .diary-row').count(),0);
    state.participant_id='SYNTHETIC';
    state.calendar_date_local='2026-09-09';
    task.mode='morning';
    await page.reload();
    await open();
    assert.match(await page.innerText('#diaryDraftNotice'),/已恢复.*次晨/);
    assert.equal(await page.locator('#diaryRanges .diary-row').count(),2);
    const restored=await submit();
    assert.equal(restored.template_date,task.template.date_local);
    assert.deepEqual(restored.short_outings,[{hour:12,minutes:15}]);
    assert.equal(restored.mode,'morning');
    assert.equal(restored.date_local,task.date_local);
    await page.reload();
    await open();
    await page.click('#diaryOutdoor');
    assert.equal(await page.inputValue('#diaryStart'),'');
    assert.equal(await page.inputValue('#diaryEnd'),'');
    await page.selectOption('#diaryStart','1380');
    await page.selectOption('#diaryEnd','1500');
    await page.click('#diarySaveRange');
    await page.click('#diaryVehicle');
    await page.selectOption('#diaryStart','420');
    await page.selectOption('#diaryEnd','480');
    await page.click('#diarySaveRange');
    const both=await submit();
    assert.equal(both.outdoor_status,'reported');
    assert.equal(both.vehicle_status,'reported');
    assert.deepEqual(both.segments,[{start:420,end:480,activity:'vehicle'},{start:1380,end:1500,activity:'outdoor'}]);
    assert.deepEqual(errors,[]);
    console.log('PASS v2 diary mobile, skip, zeros, unknowns, confirmed rides, short outing, encrypted draft isolation, morning recovery and midnight.');
  }finally{await browser.close()}
})().catch(e=>{console.error(e);process.exitCode=1});
