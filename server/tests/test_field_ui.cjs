// Offline control-flow tests for the shipped scripts. No browser or network.
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const assert = require('node:assert/strict');
const read = name => fs.readFileSync(path.resolve(__dirname,'../app/web',name),'utf8');
const noop = () => {};
function page(html) {
  const elements = {};
  for (const [, id] of html.matchAll(/\bid="([^"]+)"/g)) {
    elements[id] = {
      value:'',dataset:{},classList:{toggle:noop,add:noop,remove:noop},
      querySelector:()=>null,querySelectorAll:()=>[],insertBefore:noop,focus:noop,
      replaceChildren(...items){ this.value=items[0]?.value || ''; },
      addEventListener(type,callback){ this[type]=callback; },
      showModal(){ this.open=true; }, close(){ this.open=false; },
    };
  }
  const store = {};
  const context = vm.createContext({
    document:{getElementById:id=>elements[id],querySelector:()=>null,querySelectorAll:()=>[],addEventListener:noop},
    window:{addEventListener:noop}, Option:class {constructor(text,value){this.value=value;}},
    location:{pathname:'/p/synthetic'},crypto:require('node:crypto').webcrypto, TextEncoder, TextDecoder,
    localStorage:{setItem:(k,v)=>store[k]=v, getItem:k=>store[k]??null, removeItem:k=>delete store[k]},
    setTimeout:noop,setInterval:noop,alert:noop,confirm:()=>true,AbortSignal,btoa,atob,
    fetch:async()=>{throw new Error('offline')},
  });
  return {elements,store,run:script=>vm.runInContext(script,context)};
}

async function admin() {
  const {elements:e,run}=page(read('index.html'));
  run(JSON.parse(read('admin_scripts.json')).map(read).join('\n;\n'));
  await run(`(async()=>{
    await initialize();
    me={date_local:'2026-09-15'};
    subjectCache=[{participant_id:'001',status:'running',revision:5,start_date:'2026-09-01',end_date:'2026-09-14'}];
    varResult=[];
    api=async(url,options={})=>{
      if(options.method==='POST')varResult.push([url,JSON.parse(options.body)]);
      if(url.endsWith('/contact-link?date_local=2026-09-04'))return {portal_url:''};
      if(url.endsWith('/incidents') || url.includes('/device-assignments?'))return [];
      if(url.endsWith('/devices'))return [{pack_id:'D02',status:'available',revision:3}];
      return subjectCache;
    };
    copyText=async()=>{throw new Error('contact hold must block clipboard')};
    await copyContact('001','hold','2026-09-04');
    openEndStudy('001');
    subjectCache[0].revision=6;
  })()`);
  assert.equal(e.endStudyDate.value,'2026-09-14');
  e.endStudyType.value='withdraw';
  e.endStudyType.change();
  await e.endStudySubmit.click();
  assert.equal(e.withdrawDialog.open,true);
  e.withdrawConfirm.value='002';
  e.withdrawConfirm.input();
  assert.equal(e.withdrawSubmit.disabled,true);
  e.withdrawConfirm.value='001';
  e.withdrawConfirm.input();
  assert.equal(e.withdrawSubmit.disabled,false);
  await e.withdrawSubmit.click();
  assert.equal(run('varResult[0][0]'),'/api/v1/web/subjects/001/withdraw');
  assert.equal(run('varResult[0][1].expected_revision'),5);
  await run("openReplaceDevice('001')");
  assert.equal(e.replaceDeviceSubmit.disabled,true);
  e.replacePack.value='D02';
  e.replacePack.change();
  await e.replaceDeviceSubmit.click();
  assert.equal(run('varResult[1][1].pack_revision'),3);
  assert.equal(run('varResult[1][1].expected_revision'),6);
  e.iPid.value='001';e.iHold.checked=true;e.iSummary.value='设备故障';
  await e.addIncidentBtn.click();
  assert.equal(run('varResult[2][1].hold_contact'),true);
}

async function portal() {
  const html=read('participant.html');
  const {run,store}=page(html);
  const script=html.split('<script>')[1].split('</script>')[0];
  // No initial network request. Enter through a server snapshot supplied by the test.
  run(script.replace(/\nboot\(\);\s*$/, ''));
  await run(`(async()=>{
    const task={task_id:'morning:2026-09-01',date_local:'2026-09-01',key:'morning',version:'v1'};
    state={participant_id:'001',status:'running',forms:[task],questionnaire_receipts:{}};
    await loadDrafts();
    const draft={taskId:task.task_id,day:task.date_local,key:task.key,version:task.version,owner:'001',
      answers:{answer:'private-synthetic'},sentAt:'2026-09-02T09:00:00.001Z',expires:Date.now()+50000};
    await storeDraft(draft);
    state.questionnaire_receipts[draft.taskId]={form_version:'v1',client_submitted_at_utc:'2026-09-02T09:01:00Z'};
    reconcileDrafts();
  })()`);
  assert.equal(run('drafts.size'),1);
  assert.equal(run('canSync([...drafts.values()][0])'),false);
  assert.equal(Object.keys(store).length,1);
  assert(!JSON.stringify(store).includes('private-synthetic'));
  run("Object.values(state.questionnaire_receipts)[0].client_submitted_at_utc='2026-09-02T09:00:00.001000Z';reconcileDrafts()");
  assert.equal(run('drafts.size'),0);
  assert.equal(Object.keys(store).length,0);
}

(async()=>{await admin();await portal();console.log('OK: withdrawal, stale forms, replacement, reminders, encrypted drafts, conflicting and matched receipts')})()
  .catch(error=>{console.error(error);process.exitCode=1});
