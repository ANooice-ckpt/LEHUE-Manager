// Offline field forms against a synthetic study and simulated HTTP responses.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const read = name => fs.readFileSync(path.join(__dirname, '../app/web', name), 'utf8');

(async () => {
  const browser = await chromium.launch({headless:true,executablePath:process.env.CHROMIUM_PATH});
  try {
    const page = await browser.newPage({viewport:{width:390,height:820}});
    page.setDefaultTimeout(3500);
    const errors = [];
    page.on('pageerror', e => errors.push(e.message));
    await page.route('**/*', r => r.abort());
    await page.setContent(read('index.html').replace(/<script[^>]*>.*?<\/script>|<link[^>]*>/gs, ''));
    for (const css of JSON.parse(read('admin_styles.json'))) await page.addStyleTag({content:read(css)});
    for (const script of ['app.js','admin_subjects.js','admin_devices.js']) {
      await page.addScriptTag({content:read(script)});
    }
    await page.evaluate(() => {
      me = {date_local:'2026-09-03'};
      window.writes = [];
      window.subject = {participant_id:'001',revision:2,status:'scheduled',s1_confirmed_at_utc:'stale',
        expected_start:'2026-09-01',expected_end:'2026-09-14'};
      window.pack = {pack_id:'D01',revision:4,status:'available',light_serial:'L1',ax3_serial:'A1'};
      subjectCache = [subject];
      api = async (url,options) => {
        if (options?.method === 'POST') {
          writes.push(JSON.parse(options.body));
          return {};
        }
        return url.endsWith('/devices') ? [pack] : [subject];
      };
      showOnboarding = () => {};
      $('prepareSubmit').onclick = prepareSubject;
      $('startSubmit').onclick = startSubject;
      $('cancelPrepSubmit').onclick = cancelPreparation;
      $('appView').classList.remove('hidden');
      return openPrepare('001');
    });
    const written = () => page.evaluate(() => window.writes);
    const fits = async id => {
      const overflow = await page.locator(id+' .dialog-body').evaluate(el => el.scrollWidth-el.clientWidth);
      assert(overflow <= 1, id+' overflows the phone by '+overflow+'px');
    };
    await fits('#prepareDialog');
    assert.equal(await page.locator('#prepDelivery').isVisible(),false);
    assert.equal(await page.locator('#prepTracking').isVisible(),false);
    await page.click('#prepareSubmit');
    assert.equal((await written()).length,0);
    await page.check('#prepConsent');
    await page.check('#prepS1');
    await page.click('#prepareSubmit');
    assert.equal((await written())[0].phone_only,true);
    await page.evaluate(() => {
      Object.assign(subject,{phone_only:1,phone_checked_at_utc:'now',gps_test_received:true,
        s1_confirmed_at_utc:'now',consent_confirmed_at_utc:'now',preparation_started_at_utc:'now'});
      openCancelPreparation('001');
    });
    assert.equal(await page.inputValue('#cancelPrepSent'),'in_hand');
    assert.equal(await page.locator('#cancelPrepSent').isVisible(),false);
    await page.evaluate(() => {
      $('cancelPreparationDialog').close();
      return openPrepare('001');
    });
    assert.equal(await page.locator('#prepareSubmit').isDisabled(),true);
    await page.selectOption('#prepPack','D01');
    assert.equal(await page.locator('#prepChecks').count(),0);
    assert.equal(await page.locator('#prepDelivery').isVisible(),true);
    assert.equal(await page.locator('#prepTracking').isVisible(),false);
    await page.selectOption('#prepDelivery','快递');
    await page.fill('#prepTracking','old');
    await page.selectOption('#prepDelivery','');
    await page.click('#prepareSubmit');
    assert.equal((await written())[1].pack_revision,4);
    assert.equal((await written())[1].tracking_number,'');
    assert.equal((await written())[1].consent_confirmed,undefined);
    await page.evaluate(() => {
      Object.assign(subject,{status:'ready',pack_id:'D01',phone_only:0});
      openStart('001');
    });
    assert.equal(await page.locator('#startChecks').count(),0);
    assert.equal(await page.inputValue('#sEnd'),'2026-09-16');
    await fits('#startDialog');
    assert.match(await page.innerText('#startDuration'),/14 天.*09-17/);
    await page.fill('#sStart','2026-09-05');
    await page.dispatchEvent('#sStart','change');
    assert.equal(await page.inputValue('#sEnd'),'2026-09-18');
    await page.fill('#sEnd','2026-09-16');
    await page.dispatchEvent('#sEnd','change');
    await page.click('#startSubmit');
    assert.equal((await written()).length,2);
    await page.check('#confirmDuration');
    await page.click('#startSubmit');
    assert.equal((await written())[2].duration_confirmed,true);
    await page.evaluate(() => {
      Object.assign(pack,{status:'returned',current_participant_id:'001',ax3_pending_assignment:17});
      $('tab-overview').classList.add('hidden');
      $('tab-devices').classList.remove('hidden');
      return renderDevices();
    });
    await page.click('[data-flow="D01"]');
    await fits('#ax3Dialog');
    await page.selectOption('#ax3Result','exception');
    await page.click('[data-review-ax3="make-available"]');
    assert.equal((await written()).length,3);
    await page.fill('#ax3Note','腕表未使用');
    await page.click('[data-review-ax3="make-available"]');
    assert.deepEqual((await written())[3],{
      expected_revision:4,assignment_id:17,action:'make-available',
      ax3_review_status:'exception',ax3_review_note:'腕表未使用',
    });
    assert.deepEqual(errors,[]);
    console.log('PASS phone preflight, custody, shifted dates, special length and AX3 return');
  } finally {
    await browser.close();
  }
})().catch(e => {console.error(e);process.exitCode=1});
