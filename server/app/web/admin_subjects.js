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
    if (row.phone_only) actions.push(`<button class="btn small primary" data-prepare="${id}">发放设备</button>`);
    else actions.push(row.preparation_started_at_utc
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
    actions.push(`<button class="btn small" data-timeline="${id}">采集矩阵</button>`);
    actions.push(`<button class="btn small" data-activity-diary="${id}">活动日记</button>`);
  }
  return actions.join('');
}

function lightingStatus(row) {
  if (row.phone_only && row.status === 'scheduled') return '待发放';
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
      : row.phone_only ? (row.gps_test_received ? '预检已收到定位' : '手机预检中')
      : row.preparation_started_at_utc && row.status === 'scheduled' ? '准备测试中' : '';
    const s1 = row.status === 'running' || row.status === 'completed'
      ? '<br><span class="muted">' + (row.s1_confirmed_at_utc ? 'S1 已核对' : 'S1 暂无核对记录') + '</span>' : '';
    const last = row.gps_last_received_at_utc ? fmtTime(row.gps_last_received_at_utc)
      : row.gps_test_received ? '测试已收到' : '暂无回传';
    return `<tr data-participant-id="${esc(row.participant_id)}">
      <td data-label="被试编号"><strong>${esc(row.participant_id)}</strong></td>
      <td data-label="姓名及联系">${esc(row.name || '—')}<br><span class="muted">${esc(row.phone || '')}</span></td>
      <td data-label="状态">${badge(row.status)}${hint ? '<br><span class="muted">' + hint + '</span>' : ''}${s1}</td>
      <td data-label="进度">${studyProgress(row)}${row.valid_days != null && ['running','completed'].includes(row.status)
        ? `<span class="muted">采集完整 ${esc(row.valid_days)} 天</span>` : ''}</td>
      <td data-label="计划或实际日期">${esc(row.start_date || row.expected_start || '—')} → ${esc(row.end_date || row.expected_end || '—')}</td>
      <td data-label="设备包">${esc(row.pack_id || '—')} ${row.logistics_status ? badge(row.logistics_status) : ''}
        ${row.pending_return_packs?.length ? '<br>待收回 ' + esc(row.pending_return_packs.join('、')) : ''}</td>
      <td data-label="负责 RA">${esc(row.assigned_ra || '—')}</td>
      <td data-label="GPS 回传"><div class="gps-cell">${gpsBadge(row.gps_status)}<span class="muted">${last}</span></div></td>
      <td data-label="当前问卷">${row.questionnaire_today_completed || 0}/${row.questionnaire_today_expected ?? 2}</td>
      <td data-label="当前光谱">${lightingStatus(row)}</td><td data-label="工作入口">${row.portal_enabled ? badge('connected') : '未生成'}</td>
      <td data-label="操作"><div class="subject-actions">${subjectActions(row)}</div></td></tr>`;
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
  else if (data.timeline) openTimeline(data.timeline);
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

function enrollmentFields(prefix, subject) {
  const hasPhone = subject.phone_checked_at_utc || subject.gps_test_received;
  return `<div class="callout" id="${prefix}Checks">
    <label><input id="${prefix}Consent" type="checkbox" ${subject.consent_confirmed_at_utc ? 'checked disabled' : ''}> 已核对本人知情同意</label>
    ${prefix === 'prep' ? `<label><input id="prepS1" type="checkbox" ${subject.s1_confirmed_at_utc ? 'checked disabled' : ''}> 已核对外部 S1 入组问卷</label>` : ''}
    <div id="${prefix}Phone">
      ${hasPhone ? '手机预检已核对' : subject.phone_check_exception ? '已记录手机预检例外' :
        `<label>手机预检
          <select id="${prefix}PhoneMethod">
            <option value="">请选择核对结果</option>
            <option value="manual">已现场核对定位和回传</option>
            <option value="exception">暂未完成，登记例外</option>
          </select>
        </label>
        <input id="${prefix}PhoneNote" hidden maxlength="500" placeholder="请说明例外原因，仍需完成设备教学">`}
    </div></div>`;
}

function watchEnrollment(prefix) {
  const method = $(prefix + 'PhoneMethod');
  if (method) method.addEventListener('change', () => {
    $(prefix + 'PhoneNote').hidden = method.value !== 'exception';
  });
}

function enrollmentInput(prefix, phoneOnly=false) {
  const body = {consent_confirmed:$(prefix + 'Consent').checked,
    s1_confirmed:$(prefix === 'prep' ? 'prepS1' : 's1Confirmed').checked};
  if (!body.consent_confirmed || !body.s1_confirmed) {
    toast('请先核对知情同意和外部 S1 入组问卷', 'error');
    return null;
  }
  const method = $(prefix + 'PhoneMethod');
  if (!phoneOnly && method) {
    if (method.value === 'manual') body.phone_checked = true;
    else if (method.value === 'exception') body.phone_check_exception = $(prefix + 'PhoneNote').value.trim();
    if (!body.phone_checked && !body.phone_check_exception) {
      toast('请先核对手机预检，例外情况需填写原因', 'error');
      return null;
    }
  }
  return body;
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
  $('prepChecks')?.remove();
  $('prepareTitle').insertAdjacentHTML('afterend', enrollmentFields('prep',subject));
  watchEnrollment('prep');
  $('prepPack').replaceChildren(new Option(subject.phone_only
      ? (packs.length ? '请选择实际发放的设备包' : '暂无可用设备包')
      : '先做手机预检，不占用设备包',''),
    ...packs.map(x => new Option(`${x.pack_id} · Lighting ${x.light_serial || '—'} · AX3 ${x.ax3_serial || '—'}`,x.pack_id)));
  $('prepDelivery').value = $('prepTracking').value = '';
  updatePrepareMode();
  dialog.showModal();
}

function updatePrepareMode() {
  const pack = $('prepPack').value, binding = !!$('prepareDialog').snapshot.phone_only;
  $('prepPhone').hidden = !pack;
  $('prepDelivery').disabled = $('prepTracking').disabled = !pack;
  $('prepareSubmit').disabled = binding && !pack;
  $('prepareSubmit').textContent = pack || binding ? '分配设备并开始教学' : '开始手机预检';
  $('prepareDialog').querySelector('.muted').textContent = pack || binding
    ? '本次发放后按 10 秒间隔试录。有效 GPS 与本次光谱短测均通过后自动就绪。'
    : '先用研究入口测试定位回传，完成后可暂停定位。再从被试列表发放设备，保留手机连接。已现场预检可直接选包。';
}
$('prepPack').addEventListener('change', updatePrepareMode);

function prepareSubject() {
  const phoneOnly = !$('prepPack').value && !$('prepareDialog').snapshot.phone_only;
  const checks = enrollmentInput('prep', phoneOnly);
  if (!checks) return;
  if (phoneOnly)
    return submitSubject('prepareDialog','prepareSubmit','/prepare',{...checks, phone_only:true},'已开始手机预检，尚未占用设备',true);
  const pack = $('prepareDialog').availablePacks.find(x => x.pack_id === $('prepPack').value);
  if (!pack) return toast('请核对实际发放的设备包','error');
  const body = {...checks, pack_id:pack.pack_id,pack_revision:pack.revision,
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
  $('cancelPrepSent').disabled = !!original?.phone_only;
  if (original?.phone_only) {
    $('cancelPrepTitle').textContent = `取消手机预检并停收定位 · ${pid}`;
    $('cancelPrepSent').value = 'in_hand';
  }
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
  $('editReplaceDeviceBtn').classList.toggle('hidden',!canReplace || !!x.phone_only);
  $('editCancelPreparationBtn').classList.toggle('hidden',!(x.preparation_started_at_utc&&['scheduled','ready'].includes(x.status)));
  $('subjectEditDialog').showModal()
};

function planLength(subject) {
  const days = (Date.parse(subject.expected_end)-Date.parse(subject.expected_start))/86400000+1;
  return Number.isInteger(days) && days>0 ? days : 14;
}

function updateStartDuration(shift) {
  const start = $('sStart').value, planned = planLength($('startDialog').snapshot);
  if (shift && start) $('sEnd').value = addLocalDays(start,planned-1);
  const end = $('sEnd').value;
  const days = (Date.parse(end)-Date.parse(start))/86400000+1;
  const valid = Number.isInteger(days) && days>0;
  const special = valid && (days!==14 || days!==planned);
  $('startDuration').textContent = valid
    ? `共 ${days} 天 · 最终晨表 ${addLocalDays(end,1)}`
    : '请核对日期，结束不能早于开始';
  $('confirmDuration').checked = false;
  $('confirmDuration').parentElement.hidden = !special;
  $('startSubmit').disabled = !valid;
}
$('sStart').addEventListener('change', () => updateStartDuration(true));
$('sEnd').addEventListener('change', () => updateStartDuration(false));

function openStart(pid) {
  const subject = subjectCache.find(row => row.participant_id === pid);
  if (!subject) return;
  const dialog = $('startDialog');
  dialog.snapshot = {...subject};
  $('startSubmit').disabled = false;
  dialog.dataset.pack = subject.pack_id || '';
  $('s1Confirmed').checked = $('s1Confirmed').disabled = !!subject.s1_confirmed_at_utc;
  $('startDeviceFacts').innerHTML = `<strong>当前设备包 ${esc(subject.pack_id || '—')}</strong>
    <span>Lighting ${esc(subject.light_serial || '—')} · AX3 ${esc(subject.ax3_serial || '—')}</span>
    ${subject.preparation_override_reason ? `<span>人工跳过测试 · ${esc(subject.preparation_override_reason)}</span>` : ''}
    <span>如需调整设备，请在正式开始前核对设备分配。</span>
    ${enrollmentFields('start',subject)}
    <strong id="startDuration"></strong>
    <label hidden><input type="checkbox" id="confirmDuration"> 已核对特殊实验周期</label>`;
  watchEnrollment('start');
  $('sStart').value = me.date_local;
  updateStartDuration(true);
  dialog.showModal();
}

async function startSubject() {
  const dialog = $('startDialog');
  const {pack} = dialog.dataset;
  const checks = enrollmentInput('start');
  if (!checks) return;
  if (!$('confirmDuration').parentElement.hidden && !$('confirmDuration').checked)
    return toast('请核对并确认特殊实验周期', 'error');
  const body = {
    ...checks, pack_id: pack, duration_confirmed:$('confirmDuration').checked,
    start_date: $('sStart').value, end_date: $('sEnd').value,
  };
  return submitSubject('startDialog','startSubmit','/start',body,'已启动运行',true);
}
