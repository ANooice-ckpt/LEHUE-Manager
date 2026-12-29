// Offline browser regression for custody, unavailable equipment, and concurrent edits.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const read = file => fs.readFileSync(path.join(__dirname,'../app/web',file),'utf8');

(async () => {
  const browser = await chromium.launch({headless:true,executablePath:process.env.CHROMIUM_PATH});
  try {
    const page = await browser.newPage({viewport:{width:1340,height:820}});
    page.setDefaultTimeout(4000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => route.abort());
    await page.setContent(read('index.html').replace(/<script[^>]*>.*?<\/script>|<link[^>]*>/gs,''));
    for (const css of JSON.parse(read('admin_styles.json'))) await page.addStyleTag({content:read(css)});
    for (const js of ['app.js','admin_subjects.js','admin_devices.js']) await page.addScriptTag({content:read(js)});
    await page.evaluate(async () => {
      me = {date_local:'2026-09-15'};
      loadTab = name => { window.lastTab = name; };
      $('appView').classList.remove('hidden');
      $('tab-overview').classList.add('hidden');
      $('tab-devices').classList.remove('hidden');
      $('saveDeviceBtn').onclick = saveDevice;
      window.writes = [];
      window.packs = [
        {pack_id:'D01',status:'disabled',revision:3,light_serial:'L-01',ax3_serial:'A-01',notes:'未整备'},
        {pack_id:'D02',status:'repair',revision:2,ax3_pending_assignment:32,ax3_pending_participant_id:'002',ax3_pending_serial:'A-02'},
        {pack_id:'D03',status:'returned',revision:12,current_participant_id:'003',returned_date:'2026-09-14'},
        {pack_id:'D04',status:'returning',revision:17,current_participant_id:'004',expected_return_date:'2026-09-13'},
        {pack_id:'D05',status:'in_use',revision:1,current_participant_id:'005',light_serial:'L-05',ax3_serial:'A-05'},
        {pack_id:'D06',status:'available',revision:1,light_serial:'L-06',notes:'test <strong>check</strong>'},
      ];
      api = async (_, options) => {
        if (!options?.body) return structuredClone(packs);
        const body = JSON.parse(options.body);
        writes.push(body);
        if (body.pack_id === 'D01' && body.expected_revision !== packs[0].revision) throw new Error('模拟版本冲突');
        return {ok:true};
      };
      await renderDevices();
    });
    const rows = page.locator('#deviceRows tr');
    const written = () => page.evaluate(() => window.writes);
    const pick = group => page.click('[data-device-filter="' + group + '"]');
    const edit = id => page.click('[data-edit-device="' + id + '"]');
    const choices = () => page.locator('#dStatus option').allTextContents();
    const save = async () => {
      await page.click('#saveDeviceBtn');
      await page.locator('#deviceEditor').waitFor({state:'hidden'});
    };
    const fits = async selector => {
      const extra = await page.locator(selector).evaluate(el => el.scrollWidth - el.clientWidth);
      assert(extra <= 1, selector + ' overflowed by ' + extra);
    };
    assert.equal(await rows.count(),6);
    assert.equal(await page.locator('#deviceRows .device-notes strong').count(),0);
    assert.match(await page.locator('.device-overdue').innerText(),/逾期/);
    await fits('#tab-devices .table-wrap');
    await pick('unavailable');
    assert.deepEqual(await page.locator('.device-stage').allTextContents(),['暂不可用','暂不可用']);
    await edit('D01');
    assert.deepEqual(await choices(),['暂不可用','可用']);
    await page.fill('#dNotes','仅更新备注');
    await save();
    assert.deepEqual((await written())[0],{pack_id:'D01',status:'disabled',light_serial:'L-01',
      ax3_serial:'A-01',notes:'仅更新备注',expected_revision:3});

    await edit('D01');
    await page.evaluate(async () => { packs[0].revision++; await renderDevices(); });
    await page.click('#saveDeviceBtn');
    assert.match(await page.innerText('#deviceError'),/版本冲突/);
    assert.equal((await written())[1].expected_revision,3);
    await page.click('#cancelDeviceBtn');
    await pick('attention');
    assert.equal(await rows.count(),3);
    await page.fill('#deviceSearch','a-02');
    assert.equal(await rows.count(),1);
    await edit('D02');
    assert.deepEqual(await choices(),['暂不可用']);
    assert.equal(await page.locator('#dAx3').evaluate(x => x.readOnly),true);
    await page.click('#cancelDeviceBtn');
    await page.click('[data-flow="D02"]');
    assert.match(await page.innerText('#ax3Dialog'),/被试 002.*A-02/);
    assert.equal(await page.locator('[data-review-ax3="make-available"]').count(),0);
    await page.selectOption('#ax3Result','exception');
    await page.click('[data-review-ax3="review-ax3"]');
    assert.match(await page.innerText('#ax3Error'),/原因/);
    assert.equal((await written()).length,2);
    await page.fill('#ax3Note','本次未使用');
    await page.click('[data-review-ax3="review-ax3"]');
    assert.equal((await written())[2].assignment_id,32);

    await page.fill('#deviceSearch','');
    await pick('all');
    await page.setViewportSize({width:360,height:800});
    await fits('#tab-devices');
    await fits('#tab-devices .table-wrap');
    await edit('D05');
    await fits('#deviceEditor .dialog-body');
    assert.deepEqual(await choices(),['使用中']);
    assert.equal(await page.locator('#dLight').evaluate(x => x.readOnly),true);
    await page.click('#cancelDeviceBtn');
    await page.click('#addDeviceBtn');
    assert.deepEqual(await choices(),['可用','暂不可用']);
    await page.fill('#dPack','d01');
    await page.click('#saveDeviceBtn');
    assert.match(await page.innerText('#deviceError'),/已登记/);
    await page.fill('#dPack','d07');
    await page.selectOption('#dStatus','repair');
    await save();
    assert.deepEqual((await written())[3],{pack_id:'D07',status:'repair',light_serial:'',ax3_serial:'',notes:'',create_only:true});
    await page.click('[data-device-subject="005"]');
    assert.equal(await page.evaluate(() => window.lastTab),'subjects');
    assert.equal(await page.inputValue('#subjectSearch'),'005');
    assert.deepEqual(errors,[]);
    console.log('PASS device ledger filters, mobile, edit conflicts, disabled status retention and AX3 checks');
  } finally {
    await browser.close();
  }
})().catch(error=>{console.error(error);process.exitCode=1});
