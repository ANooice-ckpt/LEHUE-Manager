// Offline browser coverage with an invented roster. No accounts or stored participant data.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const read = name => fs.readFileSync(path.resolve(__dirname,'../app/web',name),'utf8');
const day = n=>'2026-09-'+String(n).padStart(2,'0');
const running = [11,8,14,9,5,7,14,4].map((n,i)=>{
  const start=i===2?1:16-n;
  return {
    participant_id:String(31+i).padStart(3,'0'),assigned_ra:i%2?'助理 B':'助理 A',
    pack_id:'D0'+(i+1),study_day:n,status:'running',start_date:day(start),end_date:day(start+13),total_days:14,
    awaiting_final_morning:i===2,gps_status:i===3?'backfilling':i===4?'offline':'live',
    collection_days:Array.from({length:n},(_,j)=>{
      const due=j+start<14;
      const review=(i===1&&j===3)||(i===6&&j===6);
      const missed=(i===0&&j===3)||(i===2&&j===8)||(i===4&&j>=2);
      return {morning:!missed&&j+start<15&&!(i===0&&j+start===14),evening:j+start<15,due,
        held:i===4,light:review?'review':j+start>=15?'missing':'ok'};
    })
  };
});
const item=(group,n,title,detail,more={})=>({group,date_local:day(n),title,detail,...more});
const tasks=[
  [item('morning',14,'晨表未收 · 12:00 前','今日晨起。先核对是否已提交待同步。请勿为填写叫醒被试。',{contact:'morning'}),
    item('morning',8,'往日晨表待补','上次核查记录，以最新回执为准。',{contact:'qc'})],
  [item('light',11,'光谱需核对','检查采样间隔。',{upload_uid:'test'})],
  [item('device',14,'等待收尾','请核对设备与腕表原件。')],
  [item('gps',15,'GPS 正在补传','等待缓存回传后再看覆盖。')],
  [item('review',15,'暂停催补','请核对故障。',{held:true})],
  [],[item('device',15,'已到计划结束日','核对是否延期。'),item('light',8,'光谱需核对','检查采样间隔。')],[],
].flatMap((items,i)=>items.length?[{participant_id:running[i].participant_id,items}]:[]);
const data={
  running,metrics:{scheduled:8,ready:3,completed:23,available_packs:6,open_incidents:3,actionable:18},
  workbench:{tasks,local_time:day(15)+'T10:30:00',date_local:day(15),counts:{
    morning_received:6,morning_due:8,morning_open:1,morning_in_window:5,
    light_received:8,light_due:8,light_eligible:8,evening_due:7},
    returns:[{pack_id:'D11',status:'returning'},{pack_id:'D12',status:'returned',ax3_pending_assignment:5}]},
  maintenance:{gps:{},lighting:{},jobs:{},qc_enabled:true}
};

(async()=>{
  const browser=await chromium.launch({headless:true,executablePath:process.env.CHROMIUM_PATH||undefined});
  try {
    const page=await browser.newPage({viewport:{width:1440,height:1000}});
    const errors=[],requests=[];
    page.setDefaultTimeout(4000);
    page.on('pageerror',e=>errors.push(e.message));
    let broken=false,localDemo=false;
    await page.route('**/*',route=>{
      const u=new URL(route.request().url());
      const send=(body,contentType)=>route.fulfill({body,contentType});
      const json=value=>route.fulfill({json:value});
      const api=u.pathname.replace('/api/v1/web/','');
      if(api==='/admin')return send(read('index.html'),'text/html');
      if(api==='/admin/app.js')return send(JSON.parse(read('admin_scripts.json')).map(read).join('\n;\n'),'application/javascript');
      if(api==='/admin/style.css')return send(JSON.parse(read('admin_styles.json')).map(read).join('\n'),'text/css');
      if(api.startsWith('/admin/vendor/'))return send('',api.endsWith('js')?'application/javascript':'text/css');
      requests.push(api);
      if(api==='me')return json({role:'pi',local_demo:localDemo,username:'演示账号',study_timezone:'Asia/Shanghai',date_local:day(15)});
      if(api==='dashboard')return broken?route.fulfill({status:503,json:{detail:'读取失败'}}):json(data);
      if(api==='users')return json([
        {username:'演示账号',display_name:'值班主试',role:'pi',is_active:true,created_at_utc:'2026-09-01T01:00:00Z'},
        {username:'ra01',display_name:'助理 A',role:'ra',is_active:true,created_at_utc:'2026-09-03T01:00:00Z'}
      ]);
      if(api==='subjects')return json(running);
      if(api==='subjects/031/timeline')return json({participant_id:'031',total_days:14,complete:8,pending:2,
        days:running[0].collection_days.map((row,i)=>({
          date_local:day(5+i),study_day:i+1,morning_calendar:day(6+i),status:row.due?'missing':'pending',
          packs:['D01'],gps_point_count:500,wear:[],periods:[],lighting:'valid'
        }))});
      if(api==='incidents')return json(['closed','open'].map((status,i)=>({participant_id:i?'035':'032',status,
        issues:[{incident_uid:'i'+i,status,hold_contact:!!i,source:'设备',summary:'检查记录'}]})));
      if(api==='incidents/group-status')return json({ok:true});
      errors.push(api);return route.abort();
    });
    await require('./brand_assets.js')(page);
    await page.goto('http://test.local/admin');
    await page.waitForSelector('.heat-row[data-selected=true]');
    assert(await page.locator('.app-mark img').evaluate(el=>el.complete && el.naturalWidth===512));
    assert.equal(await page.locator('.app-bar .tab.active').evaluate(el=>getComputedStyle(el).color),'rgb(35, 35, 51)');
    assert.equal(await page.locator('.heat-row[data-selected]').count(),8);
    assert.match(await page.locator('#deskStats>div').first().innerText(),/待收 2/);
    assert.equal(await page.locator('[data-metric=scheduled] b').innerText(),'5');
    assert.equal(await page.locator('[data-metric=collecting] b').innerText(),'7');
    assert.equal(await page.locator('[data-metric=closing] b').innerText(),'1');
    assert.equal(await page.locator('.heat-due[data-detail-id="031"]').count(),1);
    assert.equal(await page.locator('.heat-review[data-detail-id="032"]').count(),1);
    const strip = page.locator('.heat-row[data-selected=true] .heat-strip');
    assert.equal(await strip.locator(':scope > *').count(),14);
    assert.equal(await strip.locator('button').count(),11);
    assert.equal(await page.locator('.heat-row[data-selected] .heat-strip').evaluateAll(
      bars=>bars.every(bar=>!bar.textContent.trim() && !bar.querySelector('svg,img,i'))),true);
    assert.equal(await page.locator('#metrics svg').count(),0);
    assert.match(await strip.locator('.heat-due').getAttribute('aria-label'),/D4.*缺项.*次晨未收/);
    assert.equal(await page.locator('.heat-strip [data-held]').count(),5);
    assert.match(await page.locator('.heat-strip [data-held]').first().getAttribute('title'),/暂停催补/);
    assert(await page.isVisible('#heldLegend'));
    assert.doesNotMatch(await page.innerText('#deskLegend'),/✓|Ⅱ|−|!/);
    assert(!requests.some(x=>x.includes('timeline')||x.includes('daily-qc')));
    for(const width of [1440,1024,941,940,721,390,320]){
      await page.setViewportSize({width,height:width>1000?1000:840});
      const overflow=await page.evaluate(()=>document.documentElement.scrollWidth-innerWidth);
      assert(await page.locator('#deskList').evaluate(el=>el.scrollWidth<=el.clientWidth),'incomplete daily view at '+width);
      assert(overflow<=0,'viewport overflow at '+width+': '+overflow);
      const sizes=await strip.locator('.heat-due').evaluate(b=>({
        bar:parseFloat(getComputedStyle(b,'::before').height),target:b.getBoundingClientRect().height
      }));
      assert(sizes.bar>0 && sizes.bar<=10 && sizes.target>=30,'thin bar with full hit area at '+width);
      if(process.env.WORKBENCH_PREVIEW && [1440,390].includes(width))
        await page.screenshot({path:path.join(process.env.WORKBENCH_PREVIEW,'workbench-'+width+'.png'),fullPage:true});
    }
    await strip.locator('.heat-due').click({position:{x:6,y:3}});
    await page.waitForSelector('#dayEvidence h2');
    assert.match(await page.innerText('#dayEvidence h2'),/D4 · 2026-09-08/);
    await page.click('#matrixIncident');
    assert.equal(await page.inputValue('#iPid'),'031');
    assert.equal(await page.inputValue('#iDate'),day(8));
    await page.click('[data-close="incidentDialog"]');
    await page.click('[data-close="timelineDialog"]');
    await page.selectOption('#deskGroup','held');
    assert.equal(await page.locator('.heat-row[data-selected]').count(),1);
    assert.equal(await page.locator('[data-desk-follow]').count(),0);
    await page.click('[data-incident-pid="035"]');
    await page.waitForSelector('[data-igroup="1"]');
    assert.equal(await page.inputValue('#incidentSearch'),'035');
    assert.equal(await page.locator('[data-igroup]').count(),1);
    await page.selectOption('#incidentFilter','closed');
    await page.fill('#incidentSearch','032');
    await page.waitForSelector('[data-igroup="0"]');
    await page.click('[data-tab="overview"]');
    await page.click('#deskReset');
    await page.fill('#deskSearch','036');
    assert.equal(await page.isVisible('#heldLegend'),false);
    assert.match(await page.innerText('#deskDetail'),/当前没有待办/);
    await page.click('#deskReset');
    await page.click('[data-metric=closing]');
    await page.waitForSelector('[data-participant-id="033"]');
    assert.equal(await page.locator('#subjectRows [data-participant-id]').count(),1);
    await page.click('[data-tab="overview"]');
    await page.waitForSelector('[data-work-day="2026-09-08"] summary');
    await page.click('[data-work-day="2026-09-08"] summary');
    await page.evaluate(()=>renderDashboard());
    assert(await page.locator('[data-work-day="2026-09-08"]').evaluate(d=>d.open));
    assert.equal(await page.isVisible('#demoFlag'),false);
    localDemo=true;
    await page.reload();
    await page.waitForSelector('#demoFlag');
    await page.click('[data-tab="system"]');
    await page.waitForSelector('#userRows tr');
    const downloads=page.locator('.exports a[download]');
    assert.deepEqual(await downloads.evaluateAll(nodes=>nodes.map(a=>a.getAttribute('href'))),[
      '/api/v1/web/study-days/export','/api/v1/web/questionnaires/export',
      '/api/v1/web/activity-diaries/export','/api/v1/web/lighting/hourly-export'
    ]);
    assert.equal(await page.locator('.exports details[open]').count(),0);
    assert.equal(await page.locator('.exports dd').first().isVisible(),false);
    assert.doesNotMatch(await page.innerText('.exports'),/仅 PI|原始回答|自由文本|participant_id/);
    for(const width of [1440,1024,390,320]){
      await page.setViewportSize({width,height:width>1000?900:810});
      assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'export overflow '+width);
      assert(await page.locator('#demoFlag').isVisible());
      assert(await page.locator('.app-mark img').isVisible());
      assert(await page.locator('#tabs').evaluate(el=>el.scrollWidth<=el.clientWidth),'navigation overflow '+width);
      assert(await page.locator('.accounts .table-wrap').evaluate(el=>el.scrollWidth<=el.clientWidth),'table overflow '+width);
      assert(await page.locator('.app-bar').evaluate(el=>el.scrollWidth<=el.clientWidth),'header overflow '+width);
      if(process.env.WORKBENCH_PREVIEW && [1440,390,320].includes(width))
        await page.screenshot({path:path.join(process.env.WORKBENCH_PREVIEW,'exports-'+width+'.png'),fullPage:true});
    }
    await page.click('.exports details summary');
    await page.waitForSelector('.exports dd');
    assert.match(await page.innerText('.exports'),/participant_id/);
    assert(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth));
    await page.click('[data-tab="overview"]');
    await page.waitForSelector('.heat-row[data-selected=true]');
    broken=true;
    await page.click('#refreshBtn');
    await page.waitForSelector('#deskClock.desk-error');
    assert.equal(await page.isVisible('#deskLegend'),false);
    assert.equal(await page.locator('[data-desk-follow]').count(),0);
    broken=false;
    await page.click('#refreshBtn');
    await page.waitForSelector('.heat-row[data-selected=true]');
    assert.deepEqual(errors,[]);
    console.log('PASS workbench stages, heatmap, day evidence, scoped incidents, holds, refresh, recovery, compact exports and mobile layout');
  } finally {await browser.close()}
})().catch(error=>{console.error(error);process.exitCode=1});
