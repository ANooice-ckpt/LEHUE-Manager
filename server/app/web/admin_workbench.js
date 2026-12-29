// The roster, receipt grid and handover panel always use one server snapshot.
let deskRequest=0, desk=null, deskPage=0, deskSelected='', deskWindow=0;
const deskNames={morning:'晨表',evening:'晚表',light:'光谱',gps:'GPS',device:'设备与收尾',review:'人工核对',held:'暂停催补'};
const followLabels={claimed:'认领中',contacted:'已联系',waiting:'等回复'};
const deskStages=[
  ['actionable','待跟进候选'],['scheduled','预约准备'],['ready','就绪待启动'],
  ['collecting','采集中'],['closing','收尾中'],['completed','已结题']
];

function filterOptions(id,values,label){
  const el=$(id),old=el.value;
  const options=[...new Set(values.filter(Boolean))].sort();
  el.replaceChildren(new Option(label,''),...options.map(x=>new Option(x,x)));
  if(options.includes(old))el.value=old;
  el.hidden=!el.value && new Set(values.map(v=>v||'')).size<2;
}

function drawDesk(data){
  const running=data.running||[], metrics=data.metrics||{};
  const snapshot=data.workbench||{date_local:me.date_local,counts:{},tasks:[],returns:[]};
  const byId=new Map(running.map(s=>[s.participant_id,s]));
  const ordered=new Map(snapshot.tasks.map(s=>[s.participant_id,s.items]));
  for(const pid of byId.keys())if(!ordered.has(pid))ordered.set(pid,[]);
  desk={...snapshot,people:Array.from(ordered,([pid,items])=>({...byId.get(pid),participant_id:pid,items}))};
  const c=desk.counts, d=desk.date_local;
  if(d)me.date_local=d;
  $('deskClock').classList.remove('desk-error');
  $('deskClock').textContent=[d,desk.local_time?desk.local_time.slice(11,16)+' 更新':'',me.study_timezone].filter(Boolean).join(' · ');
  const closing=running.filter(s=>s.awaiting_final_morning).length;
  const totals={...metrics,scheduled:Math.max(0,(metrics.scheduled||0)-(metrics.ready||0)),collecting:running.length-closing,closing};
  $('metrics').innerHTML=deskStages.map(([key,label])=>
    `<button data-metric="${key}"><span>${label}</span><b>${totals[key]??'—'}</b></button>`).join('');
  const outstanding=(due,received)=>Math.max(0,(due||0)-(received||0));
  const tiles=[
    ['今晨问卷',c.morning_received,c.morning_due,`窗内 ${c.morning_in_window||0} · 待收 ${outstanding(c.morning_due,c.morning_received)}`],
    ['昨日光谱',c.light_received,c.light_due,`达标 ${c.light_eligible||0}`],
    ['今晚问卷',c.evening_received,c.evening_due,`待收 ${outstanding(c.evening_due,c.evening_received)}`]
  ];
  $('deskStats').innerHTML=tiles.map(([name,value,total,hint])=>
    `<div><span>${name}</span><strong>${value||0}<small> / ${total||0}</small></strong>
        ${total?'<small>'+hint+'</small>':''}</div>`).join('');
  filterOptions('deskRa',running.map(x=>x.assigned_ra),'全部负责人');
  const returns=desk.returns||[];
  $('deskReturns').innerHTML=`<button data-metric="open_incidents"><span>未归档异常</span><b>${metrics.open_incidents||0}</b></button>
     <button data-metric="available_packs"><span>可用设备</span><b>${metrics.available_packs||0}</b></button>
     <button data-metric="returns"><span>回收与整备</span><b>${returns.length}</b>
     <small>${returns.slice(0,3).map(x=>esc(x.pack_id)+' '+(x.status==='returning'?'待回收':x.ax3_pending_assignment?'待核对 AX3':'待整备')).join('　')}${returns.length>3?' …':''}</small></button>`;
  drawQueue();
}

function handoverText(last){
  return last ? `${last.operator} · ${followLabels[last.status]} · ${fmtTime(last.at_utc)}，下次复核 ${fmtTime(last.next_at_utc)}` : '';
}

function receiptCell(person,index){
  const n=index+1, r=person.collection_days?.[index];
  if(!r)return n<=person.total_days?'<span class="heat-future" title="未开始"></span>':'<span class="heat-blank"></span>';
  const day=addLocalDays(person.start_date,index);
  const ready=r.morning&&r.evening&&r.light==='ok';
  const review=r.light==='review'||r.light==='pending';
  const mode=review?'review':ready?'ok':r.due?'due':'wait';
  const status={review:'光谱待核',ok:'已齐',due:'缺项',wait:'未到核查时间'}[mode];
  const details=[person.participant_id,'D'+n,day,status,r.evening?'晚表已收':'晚表未收',r.morning?'次晨已收':'次晨未收',
    {ok:'光谱达标',pending:'光谱待确认',review:'光谱待核对',missing:'光谱未收'}[r.light],r.held?'暂停催补':''].filter(Boolean).join(' · ');
  return `<button class="heat-${mode}" data-detail-id="${esc(person.participant_id)}" data-focus-day="${day}"
    ${r.held?'data-held':''} title="${esc(details)}" aria-label="${esc(details)}"></button>`;
}

function drawQueue(){
  if(!desk)return;
  const query=$('deskSearch').value.trim(),ra=$('deskRa').value;
  const matching=desk.people.filter(s=>(!ra||s.assigned_ra===ra)&&s.participant_id.includes(query));
  const filter=$('deskGroup'),group=filter.value;
  const items=(s,g)=>!g||g==='tasks'?s.items:s.items.filter(x=>g==='held'?x.held:!x.held&&x.group===g);
  const filters=[['','全部在组'],['tasks','有待办'],...Object.entries(deskNames)];
  filter.replaceChildren(...filters.map(([g,label])=>new Option(g?label+' · '+matching.filter(s=>items(s,g).length).length:label,g)));
  filter.value=group;
  $('deskReset').hidden=!(query||ra||group);
  const rows=matching.filter(s=>!group||items(s,group).length);
  const size=12,pages=Math.ceil(rows.length/size);
  deskPage=Math.max(0,Math.min(pages-1,deskPage));
  const chunk=rows.slice(deskPage*size,(deskPage+1)*size);
  const person=chunk.find(s=>s.participant_id===deskSelected)||chunk[0];
  deskSelected=person?.participant_id||'';
  const maxDay=Math.max(14,...rows.map(r=>r.total_days||r.collection_days?.length||0));
  deskWindow=Math.max(0,Math.min(deskWindow,Math.ceil(maxDay/14)-1));
  const days=Array.from({length:14},(_,i)=>i+14*deskWindow);
  $('deskCount').textContent=`${rows.length} 人 · ${rows.filter(s=>s.items.length).length} 人有待办`;
  const rowHTML=chunk.map(s=>{
    const pid=esc(s.participant_id), active=items(s,group),first=active[0];
    const follow=first?.followup;
    const note=first?.held?'暂停催补':follow&&follow.next_at_utc>new Date().toISOString()?followLabels[follow.status]:'';
    const todo=note||(first?active.length+' 项待办':'无待办');
    return `<div class="heat-row" data-selected="${person===s}">
      <button data-desk-id="${pid}" aria-pressed="${person===s}" title="${esc([s.assigned_ra,s.pack_id].filter(Boolean).join(' · '))}">
        <strong>${pid}</strong><small>${s.awaiting_final_morning?'收尾':s.study_day?'D'+s.study_day:'—'}</small></button>
      <div class="heat-strip">${days.map(i=>receiptCell(s,i)).join('')}</div>
      <button class="gps-link" data-desk-track="${pid}" title="${esc(pid+' · 最近回传 '+fmtTime(s.gps_last_received_at_utc))}">${gpsBadge(s.gps_status)}</button>
      <button data-desk-id="${pid}" class="heat-action ${first&&!note?'action-needed':''}"
        aria-label="${pid} · ${esc(todo)}" title="${esc(first?.title||todo)}">${esc(note || active.length || '—')}</button></div>`;
  }).join('');
  $('deskList').innerHTML=rows.length?`<div class="heat-table"><div class="heat-row heat-heading"><span>编号</span>
     <div class="heat-strip">${days.map(i=>'<span>'+(i+1)+'</span>').join('')}</div>
     <span>GPS</span><span>待办</span></div>${rowHTML}</div>`:'<p class="empty-line">没有符合条件的在组被试</p>';
  $('deskLegend').hidden=!rows.length;
  $('heldLegend').hidden=!chunk.some(s=>days.some(i=>s.collection_days?.[i]?.held));
  $('deskPager').innerHTML=(maxDay>14?`<button class="btn small" data-window-step="-1" ${deskWindow?'':'disabled'}>前 14 天</button>
      <button class="btn small" data-window-step="1" ${days[13]+1>=maxDay?'disabled':''}>后 14 天</button>`:'')+
    (pages>1?`<button class="btn small" data-page-step="-1" ${deskPage?'':'disabled'}>上一页</button>
      <span>${deskPage+1} / ${pages}</span><button class="btn small" data-page-step="1" ${deskPage+1>=pages?'disabled':''}>下一页</button>`:'');
  if(!person){
    $('deskDetail').dataset.person='';
    $('deskDetail').innerHTML='<h2>跟进详情</h2><p class="empty-line">选择在组被试后查看待办与跟进记录</p>';
    return;
  }
  const pid=esc(person.participant_id);
  const panel=$('deskDetail');
  const samePerson=panel.dataset.person===pid;
  const previous=Array.from(panel.querySelectorAll('[data-work-day]'));
  const expanded=new Map(previous.map(el=>[el.dataset.workDay,el.open]));
  const scroll=samePerson?panel.scrollTop:0;
  panel.dataset.person=pid;
  const selected=items(person,group);
  const grouped=new Map();
  for(const item of selected){
    const key=item.date_local||'';
    if(!grouped.has(key))grouped.set(key,[]);
    grouped.get(key).push(item);
  }
  const dates=Array.from(grouped,([day,list],i)=>{
    const first=list[0], follow=list.find(x=>x.contact==='qc')||list.find(x=>x.contact);
    const last=first.followup, held=list.some(x=>x.held);
    const opened=samePerson&&expanded.has(day)?expanded.get(day):i===0;
    return `<details class="day-tasks" data-work-day="${esc(day)}" ${opened?'open':''}><summary>${esc(day||'全部日期')}<span>${esc(first.title)}${list.length>1?'<em>等 '+list.length+' 项</em>':''}</span></summary>
      ${list.map((a,j)=>`<div class="work-item">${j?'<b>'+esc(a.title)+'</b>':''}<p>${esc(a.detail)}</p>
        ${a.swap_id?`<button class="btn small" data-swap-id="${a.swap_id}">登记已核验</button>`:''}
        ${a.upload_uid?`<button class="btn small" data-desk-light="${person.items.indexOf(a)}">逐小时核对</button>`:''}</div>`).join('')}
      ${last?'<small>'+esc(handoverText(last))+'</small>':''}
      ${held?'<span class="badge warn">已暂停催补</span>':follow?`<button class="btn primary small" data-desk-follow="${person.items.indexOf(follow)}">核对并跟进</button>`:''}
      ${list.some(a=>a.group==='review'||a.held)?`<button class="btn small" data-incident-pid="${pid}">查异常</button>`:''}
      ${list.some(a=>a.pending_uploads)?`<button class="btn small" data-uploads="${pid}" data-exposure="${esc(day)}">查待确认原件</button>`:''}
      </details>`;
  });
  $('deskDetail').innerHTML=`<div class="desk-block-title"><h2>被试 ${pid}</h2><span class="badge info">${person.awaiting_final_morning?'收尾中':'第 '+(person.study_day||'—')+' 天'}</span>
    <button class="text-btn" data-desk-subject="${pid}">被试操作 ›</button></div>
    <div class="person-meta">${esc([person.assigned_ra||'未分配',person.pack_id||'无设备包'].join('　·　'))}</div>
    <div class="person-actions"><button data-detail-id="${pid}">采集矩阵</button><button data-desk-track="${pid}">GPS 轨迹</button>
      <button data-person-alert="${pid}">记录异常</button></div>
    ${dates.join('')||'<p class="empty-line">当前没有待办</p>'}
    <button class="text-btn mobile-only" data-queue-back>返回列表</button>`;
  panel.scrollTop=scroll;
}

function resetDesk(){
  for(const key of ['deskRa','deskSearch','deskGroup'])$(key).value='';
  deskPage=deskWindow=0;deskSelected='';drawQueue();
}
$('deskReset').addEventListener('click',resetDesk);
for(const id of ['deskRa','deskSearch','deskGroup'])$(id).addEventListener('input',()=>{
  deskPage=0;deskSelected='';drawQueue();
});

function openDeskStage(stage){
  if(stage==='actionable'){
    resetCandidateScope();
    return showTab('candidates');
  }
  if(stage==='open_incidents')return showIncidentList();
  if(stage==='available_packs'||stage==='returns'){
    setDeviceView(stage==='returns'?'attention':'available');
    return showTab('devices');
  }
  $('subjectSearch').value='';$('subjectStatus').value=stage;
  return showTab('subjects');
}

$('tab-overview').addEventListener('click',event=>{
  const b=event.target.closest('button');
  if(!b||!desk)return;
  const d=b.dataset;
  if(d.detailId)return openTimeline(d.detailId,d.focusDay);
  if(d.deskTrack)return openGpsTrack(d.deskTrack);
  if(d.deskSubject)return openSubjectWorkspace(d.deskSubject);
  if(d.metric)return openDeskStage(d.metric);
  if(d.personAlert)return openIncidentForm(d.personAlert);
  if(d.incidentPid)return showIncidentList(d.incidentPid);
  if(d.uploads){
    $('uploadPid').value=d.uploads;$('uploadDate').value=d.exposure;
    return showTab('uploads');
  }
  if(d.queueBack!==undefined)return $('deskSearch').scrollIntoView({block:'center'});
  if(d.swapId){
    const pid=deskSelected;
    if(!confirm('已核对被试 '+pid+' 的新光谱仪、10 秒间隔和实际开录状态？'))return;
    b.disabled=true;
    return api('/api/v1/web/subjects/'+encodeURIComponent(pid)+'/swap-check',
      {method:'POST',body:JSON.stringify({assignment_id:Number(d.swapId),confirmed:true})})
      .then(()=>renderDashboard()).finally(()=>{b.disabled=false});
  }
  if(d.deskFollow!==undefined||d.deskLight!==undefined){
    const s=desk.people.find(x=>x.participant_id===deskSelected);
    const a=s?.items[Number(d.deskFollow??d.deskLight)];
    if(!a)return;
    if(d.deskLight!==undefined)return openQcHours(a.upload_uid,s.participant_id,a.date_local);
    if(a.contact==='qc')return previewQcContact(s.participant_id,a.date_local,false);
    return showFollowup(s.participant_id,a.date_local,a.contact);
  }
  if(d.windowStep)deskWindow+=Number(d.windowStep);
  else if(d.pageStep)deskPage+=Number(d.pageStep);
  else if(d.deskId)deskSelected=d.deskId;
  else return;
  drawQueue();
  if(d.deskId&&matchMedia('(max-width:940px)').matches)$('deskDetail').scrollIntoView({block:'start'});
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
    <span class="muted">${r.contact_held?'暂停催补 · ':''}设备 ${esc(r.packs.join(' / ')||'未记录')}${r.pack_time_review?' · 起止时刻不全，请核对设备归属':''}</span></div>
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
    ${r.diary?'<button class="btn" id="matrixDiary">查看活动日记</button>':''}
    <button class="btn" id="matrixIncident">记录当天异常</button></div>`;
  $('matrixIncident').onclick=()=>openIncidentForm(pid,r.date_local);
  if($('matrixHours'))$('matrixHours').onclick=()=>openQcHours(r.light_upload_uid,pid,r.date_local);
  if($('matrixDiary'))$('matrixDiary').onclick=()=>openActivityDiaries(pid,r.date_local);
}
let timelineRequest=0;
async function openTimeline(pid,focusDay='') {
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
    body.innerHTML=`<div class="callout">计划 ${data.total_days} 天 · 采集完整 ${data.complete} 天 · 待核 ${data.pending} 天</div>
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
      const pos=days.findIndex(day=>day.date_local===focusDay);
      const selected=pos<0?days.length-1:pos;
      pick(selected);
      const wrap=body.querySelector('.table-wrap'),cell=wrap.querySelector('[data-day="'+selected+'"]');
      wrap.scrollLeft=cell.getBoundingClientRect().left-wrap.getBoundingClientRect().left-wrap.clientWidth/2+cell.clientWidth/2;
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
      me.date_local=state.date_local;
    }
  }catch(e){toast('同步失败，请刷新后再操作。','error')}
  finally{refreshInProgress=false}
}
setInterval(refreshDeskIfVisible,120000);
document.addEventListener('visibilitychange',refreshDeskIfVisible);
