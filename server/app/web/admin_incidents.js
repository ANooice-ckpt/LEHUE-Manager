// A hold is tied to an individual incident. Closing that record lifts its hold.
let incidentGroups = [];
let incidentRequest=0;

function showIncidentList(pid=''){
  $('incidentSearch').value=pid;
  $('incidentFilter').value='open';
  return showTab('incidents');
}

function openIncidentForm(pid='',day='',hold=false){
  if($('addIncidentBtn').disabled)return;
  $('incidentError').textContent='';
  $('iPid').value=pid;
  $('iDate').value=day||(hold?'':me.date_local);
  $('iSummary').value='';
  $('iHold').checked=hold;
  $('iSource').value='Manual';
  updateHoldScope();
  $('incidentDialog').showModal();
  $(pid?'iSummary':'iPid').focus();
}

function updateHoldScope(){
  const day=$('iDate').value;
  const scope=$('holdScope');
  scope.hidden=!$('iHold').checked;
  scope.textContent=scope.hidden?'':(day?'只暂停 '+day+' 的催补。清空日期可暂停所有日期。':'将暂停全部日期的催补。')+'采集继续，归档此记录可解除暂停。';
}
$('iHold').addEventListener('change',updateHoldScope);
$('iDate').addEventListener('input',updateHoldScope);

function incidentRow(group, index) {
  const open = group.status === 'open';
  const visible = group.issues.filter(issue => open ? issue.status !== 'closed' : true);
  const details = visible.map(issue => {
    const hold = issue.hold_contact && open
      ? `<button class="btn small" data-resolve-hold="${esc(issue.incident_uid)}">归档此项并解除暂停</button>`
      : '';
    const label = issue.hold_contact ? (group.date_local ? '该日暂停催补' : '全部日期暂停催补') : '';
    return `<span>${label && open ? '<strong>' + label + '</strong> · ' : ''}
      ${esc(issue.source)} · ${esc(issue.summary || issue.incident_type)} ${hold}</span>`;
  }).join('');
  const copy = open && group.contact_allowed
    ? `<button class="btn small" data-incident-contact="${index}">预览联系文本</button>` : '';
  return `<div class="incident-row ${open ? '' : 'archived'}"><div class="incident-main">
    <div><strong>${esc(group.participant_id || '—')} · ${esc(group.date_local || '未指定日期')}</strong>
    <span class="badge ${open ? 'danger' : ''}">${open ? '未归档' : '已归档'}</span>
    <span class="badge">${visible.length} 项</span></div>
    <div class="incident-issues">${details}</div></div>
    <div class="row">${copy}<button class="btn small" data-igroup="${index}">
      ${open ? '全部归档' : '取消归档'}</button></div></div>`;
}

function drawIncidents(){
  const query=$('incidentSearch').value.trim().toLowerCase(),filter=$('incidentFilter').value;
  const rows=[];
  incidentGroups.forEach((g,i)=>{
    if(filter==='held'){
      if(!g.issues.some(x=>x.status!=='closed'&&x.hold_contact))return;
    }else if(filter&&g.status!==filter)return;
    if(query&&![g.participant_id,g.date_local,...g.issues.flatMap(x=>[x.source,x.summary,x.incident_type])]
         .some(value=>value?.toLowerCase().includes(query)))return;
    rows.push(incidentRow(g,i));
  });
  $('incidentCount').textContent=rows.length+' / '+incidentGroups.length+' 组';
  $('incidentList').innerHTML=rows.join('')||'<p class="empty-line">没有符合条件的异常记录</p>';
}
$('incidentSearch').addEventListener('input',drawIncidents);
$('incidentFilter').addEventListener('change',drawIncidents);

async function renderIncidents(){
  const request=++incidentRequest;
  try{
    const groups=await api('/api/v1/web/incidents');
    if(request!==incidentRequest)return;
    incidentGroups=groups;
    drawIncidents();
  }catch(e){
    if(request!==incidentRequest)return;
    incidentGroups=[];
    $('incidentCount').textContent='';
    $('incidentList').textContent='异常记录读取失败，请刷新重试。';
    throw e;
  }
}

async function addIncident() {
  const body = {
    participant_id:$('iPid').value.trim(), date_local:$('iDate').value,
    source:$('iSource').value, summary:$('iSummary').value.trim(), hold_contact:$('iHold').checked,
  };
  const error=$('incidentError');
  error.textContent='';
  if(!body.summary){error.textContent='请填写异常描述';return}
  if(body.hold_contact&&!body.participant_id){error.textContent='暂停催补需要填写被试编号';return}
  if (body.hold_contact && !confirm(`暂停被试 ${body.participant_id} 的${body.date_local || '全部日期'}催补？采集仍然继续。`)) return;
  $('addIncidentBtn').disabled = true;
  try {
    await api('/api/v1/web/incidents', {method:'POST',body:JSON.stringify(body)});
    $('iSummary').value = $('iDate').value = $('iPid').value = '';
    $('iHold').checked = false;
  } catch(e){
    if($('incidentDialog').open)error.textContent=e.message;
    else toast(e.message,'error');
    return;
  } finally {
    $('addIncidentBtn').disabled = false;
  }
  toast('异常已记录');
  if($('incidentDialog').open){
    $('incidentDialog').close();
    // A new hold changes both the timeline and the workbench. Don't leave a stale contact status on screen.
    if($('timelineDialog').open)$('timelineDialog').close();
    if(activeTab==='incidents'||activeTab==='overview'||activeTab==='qc')await loadTab(activeTab);
  }
}

$('incidentList').addEventListener('click', async event => {
  const button = event.target.closest('button');
  if (!button) return;
  const {incidentContact, igroup, resolveHold} = button.dataset;
  if (incidentContact !== undefined) {
    const group = incidentGroups[incidentContact];
    return previewQcContact(group.participant_id, group.date_local, true);
  }
  const group = incidentGroups[igroup];
  const status = resolveHold || group.status === 'open' ? 'closed' : 'open';
  const targets = resolveHold
    ? [{incident_uid:resolveHold,hold_contact:true}]
    : group.issues.filter(issue => issue.status !== status);
  if (targets.some(issue => issue.hold_contact) &&
      !confirm(status === 'closed' ? '归档会解除所选记录的暂停催补，确认继续？' : '重新打开将再次暂停催补，确认继续？')) return;
  button.disabled = true;
  try {
    await api('/api/v1/web/incidents/group-status', {
      method:'POST',body:JSON.stringify({incident_uids:targets.map(issue => issue.incident_uid),status}),
    });
    await renderIncidents();
  } finally {
    button.disabled = false;
  }
});
