// Synthetic event ordering. No network, credentials, map tiles or real tracks.
const fs=require('node:fs');
const path=require('node:path');
const vm=require('node:vm');
const assert=require('node:assert/strict');

const elements=new Map(), requests=[], alerts=[], copied=[], contacts=[];
const $=id=>{
  if(!elements.has(id)) elements.set(id, {
    open:false, classList:{toggle(){}}, addEventListener(type,fn){this['on'+type]=fn},
    showModal(){ this.open=true }, close(){ this.open=false; this.onclose?.() },
  });
  return elements.get(id);
};
let drawn=0;
const context=vm.createContext({
  document:{querySelectorAll:()=>[]}, $, selectedTrackSubject:'', fmtTime:x=>x,
  confirm:()=>true,copyText:s=>copied.push(s),showFollowup:(...args)=>contacts.push(args),
  api:(url,options)=>new Promise((resolve,reject)=>requests.push({url,options,resolve,reject})),
  setTimeout:()=>{}, toast:m=>alerts.push(m),esc:s=>s??'',badge:s=>'['+s+']',yesNo:v=>v?'Y':'[missing]',
  L:{
    map:()=>({setView(){},fitBounds(){}}),
    layerGroup:()=>({addTo(){return this},clearLayers(){drawn=0}}),
    tileLayer:()=>({addTo(){return this}}),polyline:()=>({addTo(){drawn++}}),
    circleMarker:()=>({bindTooltip(){return this},addTo(){drawn++}}),latLngBounds:()=>({isValid:()=>true}),
  },
});
for(const script of ['admin_gps.js','admin_qc.js']){
  vm.runInContext(fs.readFileSync(path.join(__dirname,'../app/web',script),'utf8'),context);
}
const tick=()=>new Promise(resolve=>setImmediate(resolve));
const data=(pid,hours,n)=>({
  participant_id:pid,window_hours:hours,total_point_count:n,
  points:Array.from({length:n},()=>({lat:39.9,lon:116.4})),poor_accuracy_percentage:null,map:{},
});

async function gps(){
  const first=context.openGpsTrack('001'), second=context.openGpsTrack('002');
  requests[1].resolve(data('002',12,2)); await second;
  requests[0].resolve(data('001',12,1)); await first;
  assert.equal($('trackCount').textContent,'2');
  assert.equal(drawn,3);assert.match($('gpsTrackTitle').textContent,/002/);
  const long=context.loadGpsTrack(24),short=context.loadGpsTrack(1);
  assert.equal($('trackCount').textContent,'—');assert.equal(drawn,0);
  requests[3].resolve(data('002',1,1));await short;
  requests[2].reject(new Error('old error'));await long;
  assert.equal($('trackCount').textContent,'1');
  assert.doesNotMatch($('gpsTrackMessage').textContent,/old error/);
  const bad=context.openGpsTrack('003');
  assert.equal(drawn,0);assert.equal($('gpsTrackMap').hidden,true);
  requests[4].reject(new Error('offline'));await bad;
  assert.equal($('trackCount').textContent,'—');assert.equal(drawn,0);
  const closed=context.openGpsTrack('004');
  $('gpsTrackDialog').close();
  requests[5].resolve(data('004',12,3));await closed;
  assert.equal(drawn,0);
  const mismatch=context.openGpsTrack('005');
  requests[6].resolve(data('004',12,1));await mismatch;
  assert.equal(drawn,0);assert.match($('gpsTrackMessage').textContent,/归属/);
}

async function outreach(){
  const day='2026-09-03';
  const submitted=context.previewQcContact('001',day,true);
  requests.at(-1).resolve({contact_text:'A',claimed:true});await tick();
  assert.match(requests.at(-1).url,/incidents_only=true&with_link=true/);
  requests.at(-1).resolve({contact_text:'',portal_url:''});await submitted;
  assert.equal(copied.length,0);
  const claimed=context.previewQcContact('001',day);
  requests.at(-1).resolve({contact_text:'B',recent:null});await tick();
  assert.match(requests.at(-1).url,/followup$/);
  assert.equal(JSON.parse(requests.at(-1).options.body).status,'claimed');
  requests.at(-1).resolve({claimed:true});await tick();
  requests.at(-1).resolve({contact_text:'B',portal_url:'example'});await claimed;
  assert.deepEqual(copied,['B\n入口：example']);
  assert.deepEqual(contacts,[['001',day]]);
  const html=context.qcRow({status:'pending',lighting:'missing',gps_quality:'missing',awaiting_morning:true});
  assert.match(html,/未到时/);assert.doesNotMatch(html,/\[missing\]|data-qc-contact/);
  const gpsOnly=context.qcRow({status:'missing',issues:[{type:'last_day_partial'}]});
  assert.doesNotMatch(gpsOnly,/data-qc-contact/);
}

function pages(){
  for(const id of ['qcFind','qcDay','qcFilter'])$(id).value='';
  vm.runInContext("qcSnapshotRows=Array.from({length:70},(_,i)=>({participant_id:String(101+i),date_local:'2026-09-01',assigned_ra:'ra'+i,status:'pending'}))",context);
  context.drawQcRows();
  assert.equal(($('qcRows').innerHTML.match(/qc-data-row/g)||[]).length,60);
  assert.equal($('qcNext').disabled,false);
  vm.runInContext('qcPage++;drawQcRows()',context);
  assert.equal(($('qcRows').innerHTML.match(/qc-data-row/g)||[]).length,10);
  assert.equal($('qcNext').disabled,true);
  $('qcFind').value='RA28';context.drawQcRows();
  assert.equal(($('qcRows').innerHTML.match(/qc-data-row/g)||[]).length,1);
  assert.match($('qcRows').innerHTML,/>129</);
}

(async()=>{await gps();await outreach();pages();console.log('PASS GPS identity, range, stale responses, close, pending QC, outreach races, filtering, pagination')})()
  .catch(e=>{console.error(e);process.exitCode=1});
