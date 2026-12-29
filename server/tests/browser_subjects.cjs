// Offline roster, stage filters and on-site actions with a synthetic cohort.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const read = name => fs.readFileSync(path.join(__dirname, '../app/web', name), 'utf8');

(async () => {
  const browser = await chromium.launch({headless:true,executablePath:process.env.CHROMIUM_PATH});
  try {
    const page = await browser.newPage({viewport:{width:1440,height:900}});
    page.setDefaultTimeout(4500);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', route => route.abort());
    await page.setContent(read('index.html').replace(/<script[^>]*>.*?<\/script>|<link[^>]*>/gs, ''));
    for (const css of JSON.parse(read('admin_styles.json'))) await page.addStyleTag({content:read(css)});
    for (const script of ['app.js','admin_subjects.js','admin_incidents.js']) await page.addScriptTag({content:read(script)});
    await page.evaluate(async () => {
      me = {date_local:'2026-09-03'};
      $('appView').classList.remove('hidden');
      const running = {revision:6,status:'running',start_date:'2026-09-01',end_date:'2026-09-14',
        assigned_ra:'测试助理',gps_status:'live',questionnaire_today_completed:1,questionnaire_today_expected:2,
        s1_confirmed_at_utc:'2026-08-29T09:00:00Z',portal_enabled:true,
        valid_days:2,lighting_target_date:'2026-09-02',logistics_status:'in_use'};
      const rows = [
        {...running,participant_id:'001',name:'甲',pack_id:'D04',pending_return_packs:['D02'],
          phone:'000-0000-0001',wechat:'DEMO_001',gps_last_received_at_utc:'2026-09-03T02:12:00Z',
          notes:'<img src=x>',lighting_current:{status:'insufficient',quality:'insufficient',uploaded:true,valid_pct:34,message:'核对采样间隔'}},
        {...running,participant_id:'002',name:'乙',pack_id:'D12',gps_status:'offline',awaiting_final_morning:true,
          final_end:'2026-09-02',logistics_status:'returning',pending_return_packs:['D12'],
          lighting_current:{status:'pending',message:'等待上传完成'},
          closeout:{missing:['S2'],pending_uploads:[]}},
        {participant_id:'003',revision:2,status:'scheduled',phone_only:true,preparation_started_at_utc:'2026-08-29',portal_enabled:false},
        {participant_id:'004',revision:4,status:'ready',pack_id:'D08',preparation_started_at_utc:'2026-08-27'},
        {participant_id:'005',status:'scheduled',assigned_ra:'值班 001',expected_start:'2026-09-01',expected_end:'2026-09-08'},
        ...Array.from({length:25},(_,i)=>({participant_id:String(i+6).padStart(3,'0'),status:'completed'}))
      ];
      window.actions = [];
      window.openReplaceDevice = pid => actions.push(['swap',pid]);
      api = async (url,opts={}) => {
        if (url!=='/api/v1/web/subjects' || opts.method) throw Error('Unexpected request '+url);
        return rows;
      };
      loadTab = name => {
        if (name!=='subjects') throw Error('Unexpected tab '+name);
        return renderSubjects();
      };
      $('subjectSearch').addEventListener('input',renderSubjectRows);
      $('subjectStatus').addEventListener('change',renderSubjectRows);
      await showTab('subjects');
    });
    const rows = page.locator('#subjectRows [data-participant-id]');
    const first = rows.first();
    assert.equal(await rows.count(),25);
    assert.equal(await first.locator('button').count(),2);
    assert.match(await first.innerText(),/样本不足/);
    await page.click('#subjectNext');
    assert.equal(await rows.count(),5);
    await page.fill('#subjectSearch','测试助理 d02');
    assert.equal(await rows.count(),1);
    assert.equal(await first.getAttribute('data-participant-id'),'001');
    await page.fill('#subjectSearch','值班 001');
    assert.equal(await rows.count(),1);
    assert.equal(await first.getAttribute('data-participant-id'),'005');
    await page.evaluate(() => openSubjectEdit('005'));
    await page.fill('#seStart','2026-12-30');
    await page.dispatchEvent('#seStart','change');
    assert.equal(await page.inputValue('#seEnd'),'2027-01-06');
    await page.keyboard.press('Escape');
    await page.evaluate(() => openSubjectEdit('002'));
    assert.equal(await page.locator('#seStart').isVisible(),false);
    assert.equal(await page.locator('#seEnd').isVisible(),false);
    await page.keyboard.press('Escape');
    await page.click('#subjectReset');
    for (const [stage,total] of Object.entries({collecting:1,closing:1,running:2,pending_return:2,
      preparing:1,scheduled:2,ready:1,completed:25,withdrawn:0})) {
      await page.selectOption('#subjectStatus',stage);
      assert.equal(await rows.count(),total,stage);
    }
    await page.evaluate(async () => {
      const saved = api;
      let release;
      api = () => new Promise(resolve => { release=resolve; });
      const previous = openSubjectWorkspace('002');
      api = saved;
      await openSubjectWorkspace('001');
      release([]);
      await previous;
    });
    assert.equal(await rows.count(),1); // A responsible operator name also contains this ID.
    const detail = page.locator('[data-subject-panel="001"]');
    assert.equal(await detail.locator('img').count(),0);
    assert.deepEqual(await detail.locator('dt').allTextContents(),['联系','GPS 回传','光谱']);
    assert.doesNotMatch(await detail.innerText(),/批次|入组核对|S1|工作入口|已生成/);
    assert.match(await detail.innerText(),/DEMO_001/);
    assert.match(await detail.innerText(),/34%/);
    assert.match(await detail.innerText(),/核对采样间隔/);
    await detail.locator('[data-edit-subject]').click();
    assert.equal(await page.locator('#seBatch').count(),0);
    assert.equal(await page.locator('#seStart').isDisabled(),true);
    assert.equal(await page.locator('#seEnd').isDisabled(),false);
    await page.keyboard.press('Escape');
    for (const width of [1440,1024,861,768,390,320]) {
      await page.setViewportSize({width,height:820});
      const overflow = await page.locator('#tab-subjects .table-wrap').evaluate(el => el.scrollWidth-el.clientWidth);
      assert(overflow<=1,'roster overflow at '+width);
    }
    await detail.locator('[data-subject-incident]').click();
    assert.equal(await page.inputValue('#iPid'),'001');
    assert.equal(await page.inputValue('#iDate'),'2026-09-03');
    assert(!await page.isChecked('#iHold'));
    await page.keyboard.press('Escape');
    await detail.locator('[data-subject-hold]').click();
    assert.equal(await page.inputValue('#iPid'),'001');
    assert(await page.isChecked('#iHold'));
    await page.fill('#iDate','2026-09-01');
    assert.match(await page.innerText('#holdScope'),/2026-09-01/);
    await page.keyboard.press('Escape');
    await detail.locator('[data-subject-swap]').click();
    assert.deepEqual(await page.evaluate(()=>actions),[['swap','001']]);
    await detail.locator('[data-subject-withdraw]').click();
    assert(await page.isDisabled('#withdrawSubmit'));
    assert.equal(await page.evaluate(()=>$('withdrawDialog').snapshot.revision),6);
    await page.keyboard.press('Escape');
    await page.click('#subjectReset');
    await page.click('[data-subject-more="002"]');
    assert.equal(await page.locator('[data-subject-swap]').count(),0);
    assert.match(await page.locator('[data-subject-panel]').innerText(),/S2/);
    assert.doesNotMatch(await page.locator('[data-subject-panel]').innerText(),/等待上传完成/);
    assert.equal(await page.locator('[data-participant-id="002"] [role=progressbar]').getAttribute('aria-valuemax'),'2');
    await page.click('[data-subject-more="005"]');
    assert.equal(await page.locator('[data-subject-panel] dl').count(),0);
    assert.equal(await page.locator('[data-subject-panel] .subject-alert').count(),0);
    await page.click('[data-subject-more="003"]');
    assert.equal(await page.locator('[data-subject-panel]').count(),1);
    assert.match(await page.locator('[data-subject-panel]').innerText(),/缺少 S1 核对记录.*生成被试入口/);
    await page.click('[data-subject-cancel="003"]');
    assert.equal(await page.evaluate(()=>$('cancelPreparationDialog').snapshot.revision),2);
    assert(await page.isDisabled('#cancelPrepSent'));
    await page.keyboard.press('Escape');
    await page.evaluate(async () => {
      const saved = api;
      api = async () => { throw Error('test offline'); };
      try { await renderSubjects(); } catch {}
      api = saved;
    });
    assert.equal(await rows.count(),0);
    await page.click('[data-subject-retry]');
    await first.waitFor();
    assert.deepEqual(errors,[]);
    console.log('OK: subject stages, search, paging, mobile layout, exception controls and retry');
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode=1; });
