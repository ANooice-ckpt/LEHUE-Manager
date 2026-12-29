// Offline recruitment checks with a synthetic list. No live service or credentials.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {chromium} = require(process.env.PLAYWRIGHT_MODULE || 'playwright-core');
const read = name => fs.readFileSync(path.join(__dirname, '../app/web', name), 'utf8');

(async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.CHROMIUM_PATH});
  try {
    const page = await browser.newPage({viewport:{width:1240,height:860}});
    page.setDefaultTimeout(4000);
    const errors = [];
    page.on('pageerror', error => errors.push(error.message));
    await page.route('**/*', route => route.abort());
    await page.setContent(read('index.html').replace(/<script[^>]*>.*?<\/script>|<link[^>]*>/gs, ''));
    for (const css of JSON.parse(read('admin_styles.json'))) await page.addStyleTag({content:read(css)});
    for (const name of ['app.js','admin_candidates.js']) await page.addScriptTag({content:read(name)});
    await page.evaluate(async () => {
      me = {date_local:'2026-12-25',username:'ra'};
      const list = [
        {candidate_uid:'A',name:'甲',identity_type:'测试',contact_outcome:'uncontacted',phone_os:'Android',
         exposure_mechanism:'固定位置主导 × 日光可达',work_district:'西城区',notes:'<b>自填内容</b>'},
        {candidate_uid:'B',name:'乙',contact_outcome:'no_answer',contact_next_action:'周三回访'},
        {candidate_uid:'C',name:'丙',contact_outcome:'scheduled',contact_revision:19,imported:1,s0_source_id:'survey'},
        {candidate_uid:'D',name:'丁',linked_participant_id:'006'},
        {candidate_uid:'R',name:'拒绝样本',phone:'未公开',reference_only:true,contact_outcome:'declined',can_reconfirm:true},
        {candidate_uid:'M',underage:true,reference_only:true,source_seq:99},
        {candidate_uid:'X',in_latest_snapshot:0}
      ].map(row=>({in_latest_snapshot:1,...row}));
      window.changes = [];
      window.openSubjectWorkspace = pid => { window.opened = pid; };
      api = async (url,options) => {
        if (options) {
          changes.push(JSON.parse(options.body));
          if (url.endsWith('/promote')) throw new Error('候选状态已变化，请刷新后核对');
          return {};
        }
        assertURL(url);
        return list;
      };
      function assertURL(url) { if (url!=='/api/v1/web/candidates') throw new Error(url); }
      $('appView').classList.remove('hidden');
      $('tab-candidates').classList.remove('hidden');
      $('candidateStatus').add(new Option('需要行动','needs_action'));
      $('candidateStatus').value='needs_action';
      $('promoteSubmit').onclick=promote;
      $('candidateStatus').onchange=renderCandidateRows;
      $('addCandidateBtn').onclick=addCandidate;
      document.querySelectorAll('[data-candidate-filter]').forEach(el=>el.onchange=renderCandidateRows);
      document.querySelectorAll('[data-close]').forEach(el=>el.onclick=()=>$(el.dataset.close).close());
      await renderCandidates();
    });
    const count = () => page.locator('#candidateRows tr').count();
    const fits = async selector => {
      const overflow = await page.locator(selector).evaluate(el=>el.scrollWidth-el.clientWidth);
      assert(overflow<=1,selector+' overflow: '+overflow);
    };
    assert.equal(await count(),3);
    assert.equal(await page.locator('#candidateRows [data-edit-candidate]').count(),0);
    assert.equal(await page.locator('#candidateRows [data-contact]').count(),2);
    await fits('#candidateList .table-wrap');
    await page.click('[data-profile="A"]');
    const facts = page.locator('#candidateFacts');
    assert.match(await facts.innerText(),/西城区/);
    assert.match(await facts.innerText(),/<b>自填内容<\/b>/);
    await page.click('[data-edit-candidate="A"]');
    assert.equal(await page.inputValue('#eName'),'甲');
    assert.equal(await page.inputValue('#eWork'),'西城区');
    assert.equal(await page.inputValue('#eOs'),'Android');
    assert.equal(await page.locator('#candidateEditDialog details').evaluate(el=>el.open),false);
    await page.click('[data-close="candidateEditDialog"]');
    await page.click('#toggleCandidateFilters');
    assert.equal(await page.locator('[data-candidate-filter="sex"]').isVisible(),false);
    assert.equal(await page.locator('[data-candidate-filter="phone_os"]').isVisible(),true);
    await page.selectOption('[data-candidate-filter="phone_os"]','Android');
    assert.equal(await count(),1);
    await page.click('#toggleCandidateFilters');
    assert.match(await page.innerText('#toggleCandidateFilters'),/1/);
    await page.click('#toggleCandidateFilters');
    await page.click('#resetCandidateFilters');
    assert.equal(await page.locator('#candidateFilters').isVisible(),false);
    assert.equal(await count(),3);
    await page.selectOption('#candidateStatus','follow');
    assert.equal(await count(),1);
    assert.match(await page.innerText('#candidateRows'),/周三回访/);
    await page.selectOption('#candidateStatus','ready');
    await page.click('[data-promote="C"]');
    assert.equal(await page.inputValue('#pRa'),'ra');
    assert.equal(await page.inputValue('#pEnd'),'2027-01-07');
    await page.fill('#pId','01');
    await page.click('#promoteSubmit');
    assert.match(await page.innerText('#promoteDialogError'),/三位数字/);
    assert.equal(await page.evaluate(()=>changes.length),0);
    await page.fill('#pId','009');
    await page.click('#promoteSubmit');
    assert.match(await page.innerText('#promoteDialogError'),/请刷新/);
    assert.equal(await page.evaluate(()=>changes[0].contact_revision),19);
    assert.equal(await page.evaluate(()=>changes[0].participant_id),'009');
    await page.fill('#pId','');
    await page.click('#promoteSubmit');
    assert.equal(await page.evaluate(()=>changes[1].auto_id),true);
    assert.equal(await page.evaluate(()=>Object.hasOwn(changes[1],'batch_id')),false);
    await page.click('[data-close="promoteDialog"]');
    await page.evaluate(() => openCandidateEdit('C'));
    assert.equal(await page.locator('#eSource').isVisible(),false);
    await page.keyboard.press('Escape');
    await page.evaluate(() => openCandidateEdit('A'));
    assert.equal(await page.locator('#eSource').isVisible(),true);
    await page.keyboard.press('Escape');
    await page.selectOption('#candidateStatus','linked');
    await page.click('[data-candidate-subject="006"]');
    assert.equal(await page.evaluate(()=>window.opened),'006');
    await page.selectOption('#candidateStatus','reference');
    assert.equal(await count(),2);
    assert.doesNotMatch(await page.innerText('#candidateRows'),/拒绝样本|未公开|undefined/);
    assert.match(await page.innerText('#candidateRows'),/S0 #99/);
    assert.equal(await page.locator('[data-reconfirm]').count(),1);
    for (const uid of ['M','R']) {
      await page.click('[data-profile="'+uid+'"]');
      assert.equal(await facts.locator('button').count(),0);
      await page.click('[data-close="candidateProfile"]');
    }
    await page.selectOption('#candidateStatus','all');
    for (const width of [850,390,350]) {
      await page.setViewportSize({width,height:760});
      await fits('#tab-candidates');
      await fits('#candidateList .table-wrap');
    }
    await page.click('#openS0Import');
    await fits('#s0Dialog .dialog-body');
    await page.click('[data-close="s0Dialog"]');
    await page.click('#openCandidateCreate');
    await page.click('#addCandidateBtn');
    assert.match(await page.innerText('#candidateCreateError'),/至少/);
    await page.fill('#cName','测试人');
    await page.click('#candidateCreateDialog summary');
    await page.selectOption('#cAge','35-44');
    await page.selectOption('#cOs','Android');
    await fits('#candidateCreateDialog .dialog-body');
    await page.click('#addCandidateBtn');
    await page.click('#openCandidateCreate');
    assert.equal(await page.inputValue('#cAge'),'');
    assert.equal(await page.inputValue('#cOs'),'');
    assert.deepEqual(errors,[]);
    console.log('PASS intake filters, disclosure, restrictions, handover, stale registration, clean add form and mobile layout');
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1;});
