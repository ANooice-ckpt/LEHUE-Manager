// A single server snapshot contains all running subjects and no map coordinates.
let deskRequest = 0, desk = null, deskGroup = '', deskPage = 0, deskSelected = '';
const deskNames = {morning:'晨表',evening:'晚表',light:'光谱',gps:'GPS',device:'设备与收尾',review:'核对',held:'暂停'};
const followLabels = {claimed:'认领中', contacted:'已联系', waiting:'等回复'};

function filterOptions(id, values, label) {
  const el = $(id), old = el.value;
  const options = [...new Set(values.filter(Boolean))].sort();
  el.replaceChildren(new Option(label,''), ...options.map(x=>new Option(x,x)));
  if (options.includes(old)) el.value = old;
}

function drawDesk(snapshot, running) {
  if (!snapshot) return; // older test fixtures have only metrics
  desk = snapshot;
  const c = desk.counts, d = desk.date_local;
  if (!$('iDate').value || $('iDate').value===me.date_local) {
    if (!$('iSummary').value && !$('iPid').value) $('iDate').value=d;
  }
  me.date_local = d;
  $('deskClock').classList.remove('desk-error');
  $('deskClock').textContent = d+' · 研究当地时间 '+desk.local_time.slice(11,16)+' 更新 · '+running.length+' 人运行中';
  const ratio = (n,m) => (c[n]||0)+' / '+(c[m]||0);
  const tiles = [
    ['今晨已收',ratio('morning_received','morning_due'),'按次晨实际日期统计','morning'],
    ['窗内即时记录',ratio('morning_in_window','morning_due'),'以已收晨表时间为准','morning'],
    ['关窗前未收',c.morning_open||0,'12:00 关窗 · 排除暂停','morning'],
    ['前日光谱已核查',ratio('light_received','light_due'),'文件达标 '+(c.light_eligible||0)+' 份','light'],
    ['今天晚表已收',ratio('evening_received','evening_due'),'未到睡前不催填','evening'],
  ];
  $('deskStats').innerHTML=tiles.map(([name,n,hint,g])=>`<button class="desk-stat" data-desk-group="${g}">
    ${name}<strong>${esc(n)}</strong><small>${esc(hint)}</small></button>`).join('');
  filterOptions('deskRa',running.map(x=>x.assigned_ra),'全部负责人');
  filterOptions('deskBatch',running.map(x=>x.batch_id),'全部批次');
  $('deskReturns').innerHTML=desk.returns.length?`<div class="card row"><button class="btn" data-desk-tab="devices">设备回收与整备</button>
    ${desk.returns.map(x=>`<span>${esc(x.pack_id)} · ${x.status==='returning'?'待回收':x.ax3_pending_assignment?'待核对 AX3':'已收回待整备'}</span>`).join('')}</div>`:'';
  drawQueue();
}

function handoverText(last) {
  return last ? `${last.operator} · ${followLabels[last.status]} · ${fmtTime(last.at_utc)}，下次复核 ${fmtTime(last.next_at_utc)}` : '';
}

function drawQueue() {
  if (!desk) return;
  const matching=desk.tasks.filter(s=>
    (!$('deskRa').value||s.assigned_ra===$('deskRa').value) &&
    (!$('deskBatch').value||s.batch_id===$('deskBatch').value) &&
    s.participant_id.includes($('deskSearch').value.trim()));
  const items=(s,g)=>g?s.items.filter(x=>g==='held'?x.held:!x.held&&x.group===g):s.items;
  const groups=[['','全部'],...Object.entries(deskNames)];
  $('deskTabs').innerHTML=groups.map(([g,label])=>{
    const count=matching.filter(s=>items(s,g).length).length;
    return g&&!count&&deskGroup!==g?'':`<button class="btn small" data-desk-group="${g}" aria-pressed="${g===deskGroup}">${label} ${count}</button>`;
  }).join('');
  const rows=matching.filter(s=>items(s,deskGroup).length);
  const size=10, pages=Math.ceil(rows.length/size);
  deskPage=Math.max(0,Math.min(pages-1,deskPage));
  const chunk=rows.slice(deskPage*size,(deskPage+1)*size);
  const person=chunk.find(x=>x.participant_id===deskSelected)||chunk[0];
  deskSelected=person?.participant_id||'';
  $('deskCount').textContent='待核对 · '+rows.length+' 人';
  $('deskList').innerHTML=chunk.map(s=>{
    const active=items(s,deskGroup), a=active[0];
    const note=a.held?'暂停催补':a.followup?followLabels[a.followup.status]:'待核对';
    return `<button class="desk-row" data-desk-id="${esc(s.participant_id)}" aria-pressed="${person===s}">
      <span><b>${esc(s.participant_id)}</b><small>${esc(s.assigned_ra||'未分配')}</small></span>
      <span><b>${esc(a.title)}</b><small>${esc(a.date_local||'全部日期')} · ${esc(s.batch_id||'未分批')} · 共 ${active.length} 项</small></span>
      <span class="badge ${a.priority===1&&!a.held?'warn':'info'}">${note}</span></button>`;
  }).join('')||'<p class="muted">当前筛选下没有待办。</p>';
  $('deskPager').innerHTML=pages>1?`<button class="btn small" data-page-step="-1" ${deskPage?'':'disabled'}>上一页</button>
    <span>${deskPage+1} / ${pages}</span><button class="btn small" data-page-step="1" ${deskPage+1>=pages?'disabled':''}>下一页</button>`:'';
  if (!person) {
    $('deskDetail').innerHTML='<h2>核对说明</h2><p>未收件可能仍在本机待同步。日记选填，未交不计异常。</p>';
    return;
  }
  const pid=esc(person.participant_id);
  $('deskDetail').innerHTML=`<div class="section-head"><h2>被试 ${pid} · 第 ${person.study_day} 天</h2>
    <button data-detail-id="${pid}" class="btn primary">采集矩阵</button></div>
    <div class="row"><button class="btn small" data-desk-subject="${pid}">被试运行</button>
    <button class="btn small" data-desk-track="${pid}">轨迹</button>
    <button class="btn small" data-desk-tab="incidents">异常记录</button></div>`+
    items(person,deskGroup).map(a=>{
      const id=person.items.indexOf(a);
      return `<div class="desk-item"><small>${esc(a.date_local||'全部日期')} ${a.held?' · 暂停催补':''}</small>
      <b>${esc(a.title)}</b><p>${esc(a.detail)}</p><small>${esc(handoverText(a.followup))}</small>
      ${a.swap_id?`<button class="btn small" data-swap-id="${a.swap_id}">登记已核验</button>`:''}
      ${a.contact?`<button class="btn small" data-desk-follow="${id}">核对并跟进</button>`:''}
      ${a.upload_uid?`<button class="btn small" data-desk-light="${id}">逐小时核对</button>`:''}</div>`;
    }).join('')+'<button class="btn small mobile-only" data-queue-back>回到列表</button>';
}

for(const id of ['deskRa','deskBatch','deskSearch']) $(id).addEventListener('input',()=>{
  deskPage=0;deskSelected='';drawQueue();
});

$('tab-overview').addEventListener('click',event=>{
  const b=event.target.closest('button');
  if(!b)return;
  const d=b.dataset;
  if(d.detailId)return openTimeline(d.detailId);
  if(d.deskTrack)return openGpsTrack(d.deskTrack);
  if(d.deskTab)return showTab(d.deskTab);
  if(d.queueBack!==undefined)return $('deskTabs').scrollIntoView();
  if(d.metric||d.deskSubject){
    const tab={candidates:'candidates',open_incidents:'incidents',available_packs:'devices'}[d.metric]||'subjects';
    if(tab==='subjects'){
      $('subjectSearch').value=d.deskSubject||'';
      $('subjectStatus').value=['running','ready','scheduled'].includes(d.metric)?d.metric:'all';
    }
    return showTab(tab);
  }
  if(!desk)return;
  if(d.swapId){
    const pid=deskSelected;
    if(!confirm('已核对被试 '+pid+' 的新光谱仪、10 秒间隔和实际开录状态？'))return;
    b.disabled=true;
    return api('/api/v1/web/subjects/'+encodeURIComponent(pid)+'/swap-check',
      {method:'POST',body:JSON.stringify({assignment_id:Number(d.swapId),confirmed:true})})
      .then(()=>renderDashboard()).finally(()=>{b.disabled=false});
  }
  if(d.deskFollow!==undefined||d.deskLight!==undefined){
    const s=desk.tasks.find(x=>x.participant_id===deskSelected);
    const a=s?.items[Number(d.deskFollow??d.deskLight)];
    if(!a)return;
    if(d.deskLight!==undefined)return openQcHours(a.upload_uid,s.participant_id,a.date_local);
    if(a.contact==='qc')return previewQcContact(s.participant_id,a.date_local,false);
    return showFollowup(s.participant_id,a.date_local,a.contact);
  }
  if(d.deskGroup!==undefined){deskGroup=d.deskGroup;deskPage=0;deskSelected=''}
  else if(d.pageStep)deskPage+=Number(d.pageStep);
  else if(d.deskId)deskSelected=d.deskId;
  else return;
  drawQueue();
  if(d.deskId&&matchMedia('(max-width:860px)').matches)$('deskDetail').scrollIntoView();
});

let followRequest=0;
async function showFollowup(pid,day,kind='',change=null,copy=false) {
  const request=++followRequest;
  const dialog=$('followDialog'), body=$('followBody');
  $('followTitle').textContent='被试 '+pid+' · '+day+' 跟进';
  body.textContent='正在核对回执和联系状态…';
  if(!dialog.open)dialog.showModal();
  const path='/api/v1/web/subjects/'+encodeURIComponent(pid)+'/followup';
  try{
    const state=change?await api(path,{method:'POST',body:JSON.stringify({...change,date_local:day,kind})}):
      await api(path+'?'+new URLSearchParams({date_local:day,kind}));
    if(request!==followRequest||!dialog.open||pid!==state.participant_id||day!==state.date_local)return;
    if(copy&&state.message)await copyText(state.message,'已复制，尚未登记联系');
    if(request!==followRequest||!dialog.open)return;
    body.replaceChildren();
    const note=document.createElement('p');
    note.textContent=handoverText(state.last)||'当天暂无人工跟进记录。';
    body.append(note);
    function action(label,status) {
      const b=document.createElement('button');b.type='button';b.className='btn';
      b.textContent=label;
      b.onclick=()=>showFollowup(pid,day,kind,status?{status,previous_id:state.last?.id||0}:null,!status);
      body.append(b);
    }
    if(state.blocked)body.append('已有人跟进，请在复核时间后再核对。');
    else if(!state.claimed)action('认领 30 分钟','claimed');
    else{
      if(state.message){
        const msg=document.createElement('div');msg.className='callout';msg.textContent=state.message;
        body.append(msg);action('复核并复制话术','');
      }
      body.append(Object.assign(document.createElement('p'),{textContent:'仅在人工联系后登记，不会自动发送消息。'}));
      action('已联系 · 4 小时后复核','contacted');
      action('等回复 · 12 小时后复核','waiting');
    }
    if(change&&activeTab==='overview')loadTab('overview');
  }catch(e){
    if(request===followRequest)body.textContent=e.message;
    if(activeTab==='overview')loadTab('overview');
  }
}
$('followDialog').addEventListener('close',()=>{
  if(!$('followDialog').open){++followRequest;$('followBody').replaceChildren()}
});


// Matrix contains no identity contacts, locations or raw questionnaire answers.
const momentLabels={in_window:'窗内',missed:'错过',untimed:'无时刻',clock_conflict:'时钟冲突',late:'窗外'};
const wearLabels={none:'无',uncertain:'不确定',light_off:'吊坠摘下或遮挡',phone_away:'手机离身',ax3_off:'腕表摘下',other:'其他'};
const periodLabels={morning:'上午',afternoon:'下午',evening:'晚上',unknown:'记不清'};
const momentLabel=r=>r?momentLabels[r.moment_status]||'未知':'';
function formCell(r,open){
  return !r?(open?'未收':'未到'):momentLabel(r);
}
function wearText(r) {
  return r.wear.map(x=>wearLabels[x]).join('、')||'—';
}
function cellLabel(r,k) {
  const pending=r.status==='pending';
  if(k==='morning'||k==='evening')return formCell(r[k],r[k+'_open']);
  if(k==='diary')return ({morning:'次晨',evening:'睡前'})[r.diary]||'—';
  if(k==='wear')return r.wear.length?(r.wear[0]==='none'?'无':r.wear[0]==='uncertain'?'不确定':'有'):'—';
  if(k==='gps')return r.gps_boundary?'边界':r.gps_quality==='ok'?'完整':pending?'待核':'核对';
  if(k==='lighting')return r.light_warning?'核对':r.lighting==='valid'?'达标':r.lighting==='pending'?'待确认':
    !r.morning_open&&r.lighting==='missing'?'未到':pending&&r.lighting==='missing'?'未收':'核对';
  return ({pending:'待核',ok:'完整',missing:'核对'})[r.status]||'—';
}
function timelineDay(r,pid) {
  const panel=$('dayEvidence');
  const minutes=r.wake_to_first_minutes;
  const delta=minutes==null?'无法推算':minutes<0?'首条早于醒时，需核对':minutes+' 分钟';
  const at=s=>s?String(s).replace('T',' '):'—';
  const clockRow=(name,x)=>`<div><b>${name} · ${x?'已收 / '+momentLabel(x):'无回执'}</b>${x?
    `<small>即时 ${fmtTime(x.alertness_at_utc)}　手机提交 ${fmtTime(x.client_submitted_at_utc)}　收件 ${fmtTime(x.submitted_at_utc)}</small>`:''}</div>`;
  panel.innerHTML=`<div class="section-head"><h2>D${r.study_day} · ${esc(r.date_local)}　次晨 ${esc(r.morning_calendar)}</h2>
    <span class="muted">${r.contact_held?'暂停催补 · ':''}设备 ${esc(r.packs.join(' / ')||'未记录')}</span></div>
    ${clockRow('睡前',r.evening)}${clockRow('次晨',r.morning)}
    <div><b>光谱 · ${cellLabel(r,'lighting')}</b>　有效 ${r.light_records_valid??'—'} 条 · 间隔 ${r.light_interval_seconds??'—'} 秒 · 有效光谱格 ${r.light_spectrum_bins??'—'}
    <small>${esc(at(r.light_record_start))} 至 ${esc(at(r.light_record_end))}　跨度 ${r.light_coverage_minutes==null?'—':(r.light_coverage_minutes/60).toFixed(1)+' 小时'}　最长缺口 ${r.light_gap_seconds??'—'} 秒</small>
    <small>当日醒时 ${esc(r.wake_time||'未知')} · 至首条记录 ${delta}，未核实佩戴</small>
    ${r.light_warning?`<p class="desk-error">${esc(r.light_warning)}</p>`:''}</div>
    <div><b>GPS</b>　${r.gps_point_count} 点 · 最长缺口 ${formatGap(r.gps_max_gap_seconds)}
    <small>首点 ${fmtTime(r.gps_first_recorded_at_utc)}　末点 ${fmtTime(r.gps_last_recorded_at_utc)}</small></div>
    <div><b>佩戴自报</b>　${wearText(r)}　${r.periods.map(x=>periodLabels[x]).join('、')}</div>
    <div class="muted">${esc(r.missing_items||'')}　选填日记 ${cellLabel(r,'diary')}</div>
    <div class="row">${r.light_upload_uid?'<button class="btn" id="matrixHours">逐小时光谱</button>':''}
    ${r.diary?'<button class="btn" id="matrixDiary">查看活动日记</button>':''}</div>`;
  if($('matrixHours'))$('matrixHours').onclick=()=>openQcHours(r.light_upload_uid,pid,r.date_local);
  if($('matrixDiary'))$('matrixDiary').onclick=()=>openActivityDiaries(pid,r.date_local);
}
let timelineRequest=0;
async function openTimeline(pid) {
  const request=++timelineRequest, dialog=$('timelineDialog'), body=$('timelineContent');
  $('timelineTitle').textContent='被试 '+pid+' · 采集矩阵';
  body.textContent='读取中…';
  if(!dialog.open)dialog.showModal();
  try{
    const data=await api('/api/v1/web/subjects/'+encodeURIComponent(pid)+'/timeline');
    if(request!==timelineRequest||!dialog.open||data.participant_id!==pid)return;
    const days=data.days;
    const fields={evening:'晚表',morning:'次晨表',lighting:'光谱',gps:'GPS',diary:'日记 · 选填',wear:'佩戴异常',status:'采集核查'};
    const cells=k=>days.map((r,i)=>{
      const text=cellLabel(r,k);
      const cls=['窗内','达标','完整'].includes(text)?'yes':
        ['核对','有','错过','时钟冲突','窗外','边界'].includes(text)||text==='未收'&&r.status==='missing'?'check':'';
      return `<td><button class="${cls}" data-day="${i}" title="${r.date_local} · ${fields[k]}">${text}</button></td>`;
    }).join('');
    body.innerHTML=`<div class="callout">计划 ${data.total_days} 天 · 采集完整 ${data.complete} 天 · 待核 ${data.pending} 天
      <span>按暴露日排列，点击任意格查看详情。研究有效日和补贴另行核定。</span></div>
      ${data.risk?`<p class="desk-error">${esc(data.risk)}</p>`:''}
      <div class="table-wrap"><table class="study-matrix"><thead><tr><th>暴露日</th>
      ${days.map(r=>`<th>D${r.study_day}<br>${r.date_local.slice(5)}</th>`).join('')}</tr></thead>
      <tbody>${Object.keys(fields).map(k=>`<tr><th>${fields[k]}</th>${cells(k)}</tr>`).join('')}</tbody></table></div>
      <div id="dayEvidence"></div>`;
    function pick(i){
      body.querySelectorAll('[data-day]').forEach(b=>b.setAttribute('aria-pressed',String(+b.dataset.day===i)));
      timelineDay(days[i],pid);
    }
    body.querySelector('.study-matrix').onclick=e=>{
      const b=e.target.closest('[data-day]');if(b)pick(Number(b.dataset.day));
    };
    if(days.length){
      pick(days.length-1);
      const wrap=body.querySelector('.table-wrap');wrap.scrollLeft=wrap.scrollWidth;
    }else $('dayEvidence').textContent='暂无已到日期。';
  }catch(e){if(request===timelineRequest)body.textContent=e.message}
}
$('timelineDialog').addEventListener('close',()=>{
  if(!$('timelineDialog').open){++timelineRequest;$('timelineContent').replaceChildren()}
});

// Refresh only the read model, never an operator's open form.
let refreshInProgress=false;
async function refreshDeskIfVisible(){
  if(refreshInProgress||!me||document.hidden||$('appView').classList.contains('hidden')||document.querySelector('dialog[open]'))return;
  refreshInProgress=true;
  try{
    if(activeTab==='overview')await renderDashboard();
    else{
      const state=await api('/api/v1/web/me');
      if(state.date_local!==me.date_local){
        if($('iDate').value===me.date_local&&!$('iSummary').value&&!$('iPid').value)$('iDate').value=state.date_local;
        me.date_local=state.date_local;
      }
    }
  }catch(e){toast('同步失败，请刷新后再操作。','error')}
  finally{refreshInProgress=false}
}
setInterval(refreshDeskIfVisible,120000);
document.addEventListener('visibilitychange',refreshDeskIfVisible);
