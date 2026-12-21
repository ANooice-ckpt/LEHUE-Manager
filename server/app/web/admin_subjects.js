// Date boundaries and task assignment are provided by the server's study schedule.
function studyProgress(subject) {
  if (subject.status !== 'running' || !subject.start_date || !subject.end_date) return '—';
  const start = Date.parse(subject.start_date);
  const days = Math.max(1, Math.round((Date.parse(subject.end_date) - start) / 86400000) + 1);
  const elapsed = Math.min(days, Math.max(0, subject.study_day ?? Math.floor((Date.parse(me.date_local)-start)/86400000) + 1));
  const percent = Math.round(elapsed / days * 100);
  return `<div class="study-progress"><div class="study-progress-label">
    <strong>${elapsed ? 'Day ' + elapsed : '待开始'}</strong><span>${elapsed} / ${days} 天</span></div>
    <div class="study-progress-track" role="progressbar" aria-label="实验运行进度"
      aria-valuemin="0" aria-valuemax="${days}" aria-valuenow="${elapsed}">
      <span style="width:${percent}%"></span></div></div>`;
}

function subjectActions(row) {
  const id = esc(row.participant_id);
  const actions = [];
  if (row.status === 'scheduled') {
    actions.push(row.preparation_started_at_utc
      ? `<button class="btn small" data-skip-preparation-test="${id}">跳过测试</button>`
      : `<button class="btn small primary" data-prepare="${id}">准备测试</button>`);
  } else if (row.status === 'ready') {
    actions.push(`<button class="btn small primary" data-start="${id}" data-pack="${esc(row.pack_id)}">正式开始</button>`);
  } else if (row.status === 'running') {
    actions.push(`<button class="btn small ${row.awaiting_final_morning ? 'primary' : 'danger'}"
      data-end-study="${id}">${row.awaiting_final_morning ? '完成结题' : '实验结束'}</button>`);
  }
  actions.push(`<button class="btn small" data-edit-subject="${id}">编辑</button>`);
  if (row.status === 'running' || (row.preparation_started_at_utc && !['completed','withdrawn'].includes(row.status))) {
    actions.push(`<button class="btn small" data-onboarding="${id}">配置卡</button>`);
  }
  actions.push(`<button class="btn small" data-gps-track="${id}">轨迹</button>`);
  if (['running', 'completed'].includes(row.status)) {
    actions.push(`<button class="btn small" data-activity-diary="${id}">活动日记</button>`);
  }
  return actions.join('');
}

function lightingStatus(row) {
  if (row.status !== 'running') {
    if (!row.preparation_started_at_utc || ['completed','withdrawn'].includes(row.status)) return '—';
    return row.lighting_test_uploaded ? '测试 ✓' : '测试待上传';
  }
  if (!row.lighting_target_date) return '尚未到上传时间';
  const light = row.lighting_current;
  const status = light?.status === 'pending' ? '等待上传'
    : light?.status === 'uploaded' ? '待核查'
    : light?.uploaded ? `${badge(light.quality)} ${light.valid_pct ?? ''}%` : '未上传';
  return `${status}<br><span class="muted">${esc(row.lighting_target_date)}</span>`;
}

function renderSubjectRows() {
  const query = $('subjectSearch').value.trim().toLowerCase();
  const filter = $('subjectStatus').value;
  const rows = subjectCache.filter(row =>
    (!query || `${row.participant_id} ${row.name || ''}`.toLowerCase().includes(query)) &&
    (filter === 'all' || filter === row.status));
  $('subjectCount').textContent = `显示 ${rows.length} / 共 ${subjectCache.length}`;
  $('subjectRows').innerHTML = rows.map(row => {
    const hint = row.status === 'withdrawn' ? '已停收 · ' + esc(fmtTime(row.withdrawn_at_utc))
      : row.awaiting_final_morning ? '等待最终晨间 / S2'
      : row.preparation_started_at_utc && row.status === 'scheduled' ? '准备测试中' : '';
    const s1 = row.status === 'running' || row.status === 'completed'
      ? '<br><span class="muted">' + (row.s1_confirmed_at_utc ? 'S1 已核对' : 'S1 暂无核对记录') + '</span>' : '';
    const last = row.gps_last_received_at_utc ? fmtTime(row.gps_last_received_at_utc)
      : row.gps_test_received ? '测试已收到' : '暂无回传';
    return `<tr data-participant-id="${esc(row.participant_id)}">
      <td><strong>${esc(row.participant_id)}</strong></td>
      <td>${esc(row.name || '—')}<br><span class="muted">${esc(row.phone || '')}</span></td>
      <td>${badge(row.status)}${hint ? '<br><span class="muted">' + hint + '</span>' : ''}${s1}</td>
      <td>${studyProgress(row)}${row.valid_days != null && ['running','completed'].includes(row.status)
        ? `<span class="muted">采集完整 ${esc(row.valid_days)} 天</span>` : ''}</td>
      <td>${esc(row.start_date || row.expected_start || '—')} → ${esc(row.end_date || row.expected_end || '—')}</td>
      <td>${esc(row.pack_id || '—')} ${row.logistics_status ? badge(row.logistics_status) : ''}
        ${row.pending_return_packs?.length ? '<br>待收回 ' + esc(row.pending_return_packs.join('、')) : ''}</td>
      <td>${esc(row.assigned_ra || '—')}</td>
      <td><div class="gps-cell">${gpsBadge(row.gps_status)}<span class="muted">${last}</span></div></td>
      <td>${row.questionnaire_today_completed || 0}/${row.questionnaire_today_expected ?? 2}</td>
      <td>${lightingStatus(row)}</td><td>${row.portal_enabled ? badge('connected') : '未生成'}</td>
      <td><div class="subject-actions">${subjectActions(row)}</div></td></tr>`;
  }).join('');
}

$('subjectRows').addEventListener('click', event => {
  const button = event.target.closest('button');
  if (!button) return;
  const data = button.dataset;
  if (data.prepare) openPrepare(data.prepare);
  else if (data.start) openStart(data.start, data.pack);
  else if (data.endStudy) openEndStudy(data.endStudy);
  else if (data.editSubject) openSubjectEdit(data.editSubject);
  else if (data.onboarding) openOnboarding(data.onboarding);
  else if (data.gpsTrack) openGpsTrack(data.gpsTrack);
  else if (data.activityDiary) openActivityDiaries(data.activityDiary);
  else if (data.skipPreparationTest) skipPreparationTest(data.skipPreparationTest);
});

let endSnapshot = null;

function updateEndStudyForm() {
  const subject = endSnapshot;
  if (!subject) return;
  const type = $('endStudyType').value;
  const closing = Boolean(subject.awaiting_final_morning);
  const date = $('endStudyDate');
  $('endStudyDateField').classList.toggle('hidden', closing || type === 'withdraw');
  $('endStudyReasonField').classList.toggle('hidden', !['early','force'].includes(type));
  date.readOnly = type !== 'early';
  date.min = subject.start_date || '';
  date.max = subject.end_date < me.date_local ? subject.end_date : me.date_local;
  date.value = type === 'early' ? date.max : subject.end_date;
  $('endStudySubmit').textContent = type === 'withdraw' ? '核对退出信息' : closing ? '确认结题' : '确认结束';
  $('endStudyHint').textContent = {
    normal: '使用计划最后曝光日。需要延期时，请先编辑计划结束日期。',
    early: '仍接收实验期内缓存和补交，设备进入待回收。完全退出请选立即退出。',
    withdraw: '将停收定位、问卷和光谱，不再要求补交。下一步核对被试编号。',
    force: '强制结题后不能继续补填或完成上传。缺项和原因将保留。',
    closeout: '最终晨间、睡前问卷、S2、最终 Lighting 和待处理上传全部确认后可结题。'
  }[type];
}

function openEndStudy(pid) {
  const subject = subjectCache.find(row => row.participant_id === pid);
  if (!subject) return;
  endSnapshot = {...subject};
  const closing = subject.awaiting_final_morning;
  $('endStudyTitle').textContent = `${closing ? '完成结题' : '实验结束'} · ${pid}`;
  const outstanding = subject.closeout ? [
    ...subject.closeout.missing,
    ...subject.closeout.pending_uploads.map(row => `${row.date_local} Lighting 上传/检查未完成`)
  ] : [];
  $('endStudySummary').innerHTML = `<strong>${esc(subject.name || pid)}</strong>
    <span>${subjectDeviceText(subject)}</span>` + (closing
      ? `<span>${esc(outstanding.join('、') || '结题任务已齐全')}</span>` : '');
  $('endStudyReason').value = '';
  const choices = closing
    ? [new Option('完成结题', 'closeout'), new Option('强制结题', 'force')]
    : [new Option('按计划结束正式曝光', 'normal'), new Option('提前结束（仍愿意收尾）', 'early')];
  choices.push(new Option('立即退出（停收全部数据）','withdraw'));
  $('endStudyType').replaceChildren(...choices);
  $('endStudySubmit').textContent = closing ? '确认结题' : '确认结束';
  updateEndStudyForm();
  $('endStudyDialog').showModal();
}

async function submitEndStudy() {
  const subject = endSnapshot;
  if (!subject) return;
  const type = $('endStudyType').value, reason = $('endStudyReason').value.trim();
  if (type === 'withdraw') {
    $('endStudyDialog').close();
    return openWithdrawal(subject);
  }
  if (['early','force'].includes(type) && !reason) {
    toast('请填写原因','error');
    $('endStudyReason').focus();
    return;
  }
  const closing = ['closeout','force'].includes(type);
  const action = closing ? 'complete' : type === 'early' ? 'terminate' : 'end-exposure';
  const body = closing ? {force:type === 'force',reason} : {final_end:$('endStudyDate').value,reason};
  body.expected_revision = subject.revision;
  if (!closing && !body.final_end) return toast('请选择实际最后曝光日','error');
  $('endStudySubmit').disabled = true;
  try {
    const send = () => api(`/api/v1/web/subjects/${encodeURIComponent(subject.participant_id)}/${action}`,
      {method:'POST', body:JSON.stringify(body)});
    try {
      await send();
    } catch (error) {
      if (type !== 'early' || error.code !== 'later_records') throw error;
      if (endSnapshot !== subject || !$('endStudyDialog').open || !confirm(error.message)) return;
      body.confirm_excluded_after = body.final_end;
      await send();
    }
    if (endSnapshot !== subject) return;
    $('endStudyDialog').close();
    toast(closing ? '已结题并记录核查结果' : '正式曝光已结束，等待最终晨间与 S2');
    await renderSubjects();
  } finally {
    $('endStudySubmit').disabled = false;
  }
}

let subjectRequest = 0, preparationRequest = 0;
async function renderSubjects() {
  const request = ++subjectRequest;
  const rows = await api('/api/v1/web/subjects');
  if (request !== subjectRequest) return;
  subjectCache = rows;
  renderSubjectRows();
}

// Capture the displayed participant and revision when opening a form.
async function submitSubject(dialogId, buttonId, action, changes, message, showCard=false) {
  const dialog = $(dialogId), button = $(buttonId);
  const original = dialog.snapshot;
  if (!original || button.disabled) return;
  button.disabled = true;
  const body = {...changes, expected_revision:original.revision};
  try {
    const result = await api(`/api/v1/web/subjects/${encodeURIComponent(original.participant_id)}${action}`,
      {method:'POST', body:JSON.stringify(body)});
    const same = dialog.open && dialog.snapshot === original;
    if (same) dialog.close();
    toast(`${original.participant_id} · ${message}`);
    if (same && showCard) showOnboarding(result);
    await renderSubjects();
  } finally {
    if (dialog.snapshot === original) button.disabled = false;
  }
}

function saveSubjectEdit() {
  const body = {batch_id:$('seBatch').value,assigned_ra:$('seRa').value,notes:$('seNotes').value};
  if (!$('seStart').disabled) body.planned_start = $('seStart').value;
  if (!$('seEnd').disabled) body.planned_end = $('seEnd').value;
  return submitSubject('subjectEditDialog','subjectEditSubmit','',body,'被试信息已更新');
}

async function openPrepare(pid) {
  const subject = subjectCache.find(x => x.participant_id === pid);
  if (!subject) return;
  const request = ++preparationRequest;
  const packs = (await api('/api/v1/web/devices')).filter(x => x.status === 'available' && !x.current_participant_id);
  if (request !== preparationRequest || document.querySelector('dialog[open]')) return;
  const dialog = $('prepareDialog');
  dialog.snapshot = {...subject};
  dialog.availablePacks = packs;
  $('prepareTitle').textContent = `准备与回传测试 · ${pid} ${subject.name || ''}`;
  $('prepPack').replaceChildren(new Option(packs.length ? '请选择实际发放的设备包' : '暂无可用设备包',''),
    ...packs.map(x => new Option(`${x.pack_id} · Lighting ${x.light_serial || '—'} · AX3 ${x.ax3_serial || '—'}`,x.pack_id)));
  $('prepareSubmit').disabled = true;
  $('prepDelivery').value = $('prepTracking').value = '';
  dialog.showModal();
}

$('prepPack').addEventListener('change', () => $('prepareSubmit').disabled = !$('prepPack').value);

function prepareSubject() {
  const pack = $('prepareDialog').availablePacks.find(x => x.pack_id === $('prepPack').value);
  if (!pack) return toast('请核对实际发放的设备包','error');
  const body = {pack_id:pack.pack_id,pack_revision:pack.revision,
    delivery_method:$('prepDelivery').value,tracking_number:$('prepTracking').value};
  return submitSubject('prepareDialog','prepareSubmit','/prepare',body,'已进入准备测试',true);
}

function openCancelPreparation(pid) {
  const source = $('subjectEditDialog').snapshot;
  const original = source?.participant_id === pid ? source : subjectCache.find(x => x.participant_id === pid);
  $('cancelPreparationDialog').snapshot = {...original,participant_id:pid};
  $('cancelPrepTitle').textContent = `取消准备测试 · ${pid}`;
  $('cancelPrepSubmit').disabled = false;
  $('cancelPrepReason').value = $('cancelPrepSent').value = '';
  $('cancelPreparationDialog').showModal();
}

function cancelPreparation() {
  if (!$('cancelPrepSent').value) {
    toast('请选择设备实际去向','error');
    $('cancelPrepSent').focus();
    return;
  }
  return submitSubject('cancelPreparationDialog','cancelPrepSubmit','/cancel-preparation',
    {reason:$('cancelPrepReason').value,device_sent:$('cancelPrepSent').value==='sent'},'准备已取消，凭据已撤销');
}

function openWithdrawal(subject) {
  const dialog = $('withdrawDialog');
  dialog.snapshot = {...subject};
  $('withdrawTitle').textContent = `登记退出 · ${subject.participant_id} ${subject.name || ''}`;
  $('withdrawSummary').textContent = `当前设备包 ${subject.pack_id || '未分配'}。在外设备将继续跟进回收。`;
  $('withdrawConfirm').value = $('withdrawNote').value = '';
  $('withdrawSubmit').disabled = true;
  dialog.showModal();
}

$('editWithdrawBtn').addEventListener('click', () => {
  $('subjectEditDialog').close();
  openWithdrawal($('subjectEditDialog').snapshot);
});
$('withdrawConfirm').addEventListener('input', () => {
  $('withdrawSubmit').disabled = $('withdrawConfirm').value !== $('withdrawDialog').snapshot.participant_id;
});
$('withdrawSubmit').addEventListener('click', () =>
  submitSubject('withdrawDialog','withdrawSubmit','/withdraw',
    {confirm_participant_id:$('withdrawConfirm').value,reason:$('withdrawNote').value.trim()},
    '已退出并停收数据，请核对在外设备'));

function subjectDeviceText(subject){return subject.pack_id?`当前设备包 ${esc(subject.pack_id)} · Lighting ${esc(subject.light_serial||'—')} · AX3 ${esc(subject.ax3_serial||'—')}`:'当前未分配设备包'}
function openSubjectEdit(pid){
  const x=subjectCache.find(row=>row.participant_id===pid);if(!x)return;
  $('subjectEditDialog').snapshot = {...x};
  $('subjectEditSubmit').disabled = false;
  $('editWithdrawBtn').classList.toggle('hidden',!['scheduled','ready','running'].includes(x.status));
  selectedEditSubject=pid;$('subjectEditTitle').textContent=`编辑被试 ${pid}`;
  $('seBatch').value=x.batch_id||'';$('seRa').value=x.assigned_ra||'';
  $('seStart').value=x.start_date||x.expected_start||'';$('seEnd').value=x.end_date||x.expected_end||'';$('seNotes').value=x.notes||'';
  const exposureEnded=Boolean(x.final_end||x.awaiting_final_morning||x.exposure_ended_at_utc||['completed','withdrawn'].includes(x.status));
  const startLocked=exposureEnded||x.status==='running'||Boolean(x.start_date);
  $('seStart').disabled=startLocked;$('seEnd').disabled=exposureEnded;
  $('subjectEditDateHint').textContent=exposureEnded?'曝光已结束，实验日期已锁定；修改备注、批次或负责人不会恢复采集。':startLocked?'正式运行后开始日期已锁定；如需延期，请在结束曝光前调整结束日期。提前结束请使用“实验结束”入口。':'预约日期可调整；正式开始后锁定开始日期，结束曝光后锁定全部实验日期。';
  $('subjectEditDevice').innerHTML=`<strong>设备归属</strong><span>${subjectDeviceText(x)}</span>`;
  const canReplace=Boolean(x.preparation_started_at_utc)&&(['scheduled','ready'].includes(x.status)||(x.status==='running'&&!exposureEnded));
  $('editReplaceDeviceBtn').classList.toggle('hidden',!canReplace);
  $('editCancelPreparationBtn').classList.toggle('hidden',!(x.preparation_started_at_utc&&['scheduled','ready'].includes(x.status)));
  $('subjectEditDialog').showModal()
};

function openStart(pid) {
  const subject = subjectCache.find(row => row.participant_id === pid);
  if (!subject) return;
  const dialog = $('startDialog');
  dialog.snapshot = {...subject};
  $('startSubmit').disabled = false;
  dialog.dataset.pack = subject.pack_id || '';
  $('s1Confirmed').checked = false;
  $('startDeviceFacts').innerHTML = `<strong>当前设备包 ${esc(subject.pack_id || '—')}</strong>
    <span>Lighting ${esc(subject.light_serial || '—')} · AX3 ${esc(subject.ax3_serial || '—')}</span>
    <span>如需调整设备，请在正式开始前核对设备分配。</span>`;
  $('sStart').value = me.date_local;
  $('sEnd').value = subject.expected_end || addLocalDays(me.date_local, 13);
  dialog.showModal();
}

async function startSubject() {
  const dialog = $('startDialog');
  const {pack} = dialog.dataset;
  const body = {
    pack_id: pack, s1_confirmed: $('s1Confirmed').checked,
    start_date: $('sStart').value, end_date: $('sEnd').value,
  };
  return submitSubject('startDialog','startSubmit','/start',body,'已启动运行',true);
}
