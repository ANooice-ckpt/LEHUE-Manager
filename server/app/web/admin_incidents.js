// A hold is tied to an individual incident. Closing that record lifts its hold.
let incidentGroups = [];
function incidentBadge(status) {
  return status === 'closed' ? '<span class="badge">已归档</span>' : '<span class="badge danger">未归档</span>';
}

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
    ? `<button class="btn small" data-incident-contact="${index}">复制联系文本</button>` : '';
  return `<div class="incident-row ${open ? '' : 'archived'}"><div class="incident-main">
    <div><strong>${esc(group.participant_id || '—')} · ${esc(group.date_local || '未指定日期')}</strong>
    <span class="badge ${open ? 'danger' : ''}">${open ? '未归档' : '已归档'}</span>
    <span class="badge">${visible.length} 项</span></div>
    <div class="incident-issues">${details}</div></div>
    <div class="row">${copy}<button class="btn small" data-igroup="${index}">
      ${open ? '全部归档' : '取消归档'}</button></div></div>`;
}

async function renderIncidents() {
  incidentGroups = await api('/api/v1/web/incidents');
  $('incidentList').innerHTML = incidentGroups.map(incidentRow).join('') || '<div class="muted">暂无异常记录</div>';
}

async function addIncident() {
  const body = {
    participant_id:$('iPid').value.trim(), date_local:$('iDate').value,
    source:$('iSource').value, summary:$('iSummary').value.trim(), hold_contact:$('iHold').checked,
  };
  if (!body.summary) return toast('请填写异常描述');
  if (body.hold_contact && !body.participant_id) return toast('请先填写被试编号','error');
  if (body.hold_contact && !confirm(`暂停被试 ${body.participant_id} 的${body.date_local || '全部日期'}催补？采集仍然继续。`)) return;
  $('addIncidentBtn').disabled = true;
  try {
    await api('/api/v1/web/incidents', {method:'POST',body:JSON.stringify(body)});
    $('iSummary').value = $('iDate').value = $('iPid').value = '';
    $('iHold').checked = false;
    toast('异常已记录');
    await renderIncidents();
  } finally {
    $('addIncidentBtn').disabled = false;
  }
}

$('incidentList').addEventListener('click', async event => {
  const button = event.target.closest('button');
  if (!button) return;
  const {incidentContact, igroup, resolveHold} = button.dataset;
  if (incidentContact !== undefined) {
    const group = incidentGroups[incidentContact];
    return copyContact(group.participant_id, group.contact_text, group.date_local);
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
