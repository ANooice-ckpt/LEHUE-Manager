// Date boundaries and task assignment are provided by the server's study schedule.
function studyProgress(subject) {
  const end = subject.final_end || subject.end_date;
  if (subject.status !== 'running' || !subject.start_date || !end) return '—';
  const start = Date.parse(subject.start_date);
  const days = Math.max(1, Math.round((Date.parse(end) - start) / 86400000) + 1);
  const elapsed = Math.min(days, Math.max(0, subject.study_day ?? Math.floor((Date.parse(me.date_local)-start)/86400000) + 1));
  const percent = Math.round(elapsed / days * 100);
  return `<div class="study-progress"><div class="study-progress-label">
    <strong>${elapsed ? 'Day ' + elapsed : '待开始'}</strong><span>共 ${days} 天</span></div>
    <div class="study-progress-track" role="progressbar" aria-label="实验运行进度"
      aria-valuemin="0" aria-valuemax="${days}" aria-valuenow="${elapsed}">
      <span style="width:${percent}%"></span></div></div>`;
}

const subjectPageSize = 25;
let subjectPage = 0, subjectFilterKey = '', subjectExpanded = '', subjectTarget = '';
let subjectLoadState = '';

function subjectFilter(row, filter) {
  switch (filter) {
    case 'all': return true;
    case 'preparing': return row.status === 'scheduled' && !!row.preparation_started_at_utc;
    case 'collecting': return row.status === 'running' && !row.awaiting_final_morning;
    case 'closing': return row.status === 'running' && !!row.awaiting_final_morning;
    case 'pending_return': return !!row.pending_return_packs?.length || row.logistics_status === 'returning';
    case 'cancelled': return ['cancelled','canceled'].includes(row.status);
    default: return row.status === filter;
  }
}

function subjectStage(row) {
  if (row.status === 'running') {
    if (row.awaiting_final_morning) return '<span class="badge warn">收尾中</span>';
    if (row.end_date && row.end_date <= me.date_local) return '<span class="badge warn">待结束曝光</span>';
    return '<span class="badge ok">采集中</span>';
  }
  if (row.status === 'ready') return '<span class="badge info">待启动</span>';
  if (row.status === 'completed') return '<span class="badge">已结题</span>';
  if (row.status === 'scheduled' && row.preparation_started_at_utc)
    return '<span class="badge info">' + (row.phone_only ? '手机预检' : '设备教学') + '</span>';
  return badge(row.status);
}

function subjectTiming(row) {
  const start = row.start_date || row.expected_start;
  const end = row.final_end || row.end_date || row.expected_end;
  const interval = start && end ? `${start} 至 ${start.slice(0,4)===end.slice(0,4)?end.slice(5):end}`
    : start ? start + ' 起' : end ? end + ' 截止' : '日期待定';
  const progress = row.status==='running' ? studyProgress(row) : '';
  return `${progress}<span class="subject-sub">${esc(interval)}</span>`;
}

function subjectSignal(label, text, tone='') {
  return `<span class="subject-signal ${tone}"><span>${esc(label)}</span>${esc(text)}</span>`;
}

function subjectSignals(row) {
  if (row.status === 'withdrawn') return '已停收<span class="subject-sub">' + esc(fmtTime(row.withdrawn_at_utc)) + '</span>';
  if (row.status === 'completed') return row.valid_days!=null ? '质检完整 ' + esc(row.valid_days) + ' 天' : '—';
  if (row.status !== 'running') {
    if (!['scheduled','ready'].includes(row.status)) return '—';
    if (!row.preparation_started_at_utc) return row.status === 'scheduled' ? '待预检' : '—';
    return subjectSignal('GPS',row.gps_test_received?'已收到':'未收到',row.gps_test_received?'ok':'')
      + (row.phone_only ? subjectSignal('设备','待发放') :
        subjectSignal('光谱',row.lighting_test_uploaded?'已通过':'待测试',row.lighting_test_uploaded?'ok':''));
  }
  const expected = row.questionnaire_today_expected || 0;
  const received = row.questionnaire_today_completed || 0;
  const forms = subjectSignal('问卷', expected ? received + '/' + expected : '未到期', expected && received===expected ? 'ok' : '');
  const light = row.lighting_current;
  const quality = {needs_review:'待核对',insufficient:'样本不足',unreadable:'无法解析'};
  const lightState = !row.lighting_target_date ? ['未到期','']
    : light?.status==='done' ? ['合格','ok']
    : light?.status==='pending' ? ['待上传','warn']
    : light?.status==='uploaded' ? ['待核查','warn']
    : light?.uploaded ? [quality[light.quality] || '需复核','warn'] : ['未收','warn'];
  return `<span class="subject-signal"><span>GPS</span>${gpsBadge(row.gps_status)}</span>`
    + forms + subjectSignal('光谱', ...lightState);
}

function subjectAction(key, id, label, tone='') {
  return `<button type="button" class="btn small ${tone}" data-${key}="${esc(id)}">${label}</button>`;
}

function subjectActions(row) {
  const pid = row.participant_id;
  let main = '';
  if (row.status === 'scheduled') {
    main = row.phone_only || !row.preparation_started_at_utc
      ? subjectAction('prepare',pid,row.phone_only?'发放设备':'预检 / 发机','primary')
      : subjectAction('onboarding',pid,'查看配置卡','primary');
  } else if (row.status === 'ready') {
    main = `<button class="btn small primary" data-start="${esc(pid)}" data-pack="${esc(row.pack_id)}">正式开始</button>`;
  } else if (['running','completed'].includes(row.status)) {
    main = subjectAction('timeline',pid,'采集矩阵','subject-matrix');
    if (row.status==='running' && (row.awaiting_final_morning || (row.end_date && row.end_date <= me.date_local)))
      main += subjectAction('end-study',pid,row.awaiting_final_morning?'完成结题':'结束曝光');
  }
  const expanded = subjectExpanded === pid;
  return `${main}<button type="button" class="btn small subject-more" data-subject-more="${esc(pid)}"
      aria-expanded="${expanded}" aria-label="${esc(pid)} ${expanded?'收起':'详情与处置'}">${expanded?'收起':'详情与处置'}</button>`;
}

function subjectCanReplace(row) {
  if (row.phone_only || row.awaiting_final_morning || row.final_end || row.exposure_ended_at_utc) return false;
  return row.status === 'running' || (row.preparation_started_at_utc && ['scheduled','ready'].includes(row.status));
}

function subjectOutstanding(row) {
  if (!row.closeout) return [];
  return [
    ...(row.closeout.missing || []),
    ...(row.closeout.pending_uploads || []).map(item => `${item.date_local} 光谱上传或检查未完成`)
  ];
}

function subjectPanel(row) {
  const pid = row.participant_id;
  const running = row.status==='running';
  const preparing = row.preparation_started_at_utc && ['scheduled','ready'].includes(row.status);
  const actions = [subjectAction('edit-subject',pid,'编辑资料')];
  if (running || (preparing && (row.phone_only || row.status==='ready'))) actions.push(subjectAction('onboarding',pid,'配置卡'));
  actions.push(subjectAction('gps-track',pid,'GPS 轨迹'));
  if (running || row.status==='completed') actions.push(subjectAction('activity-diary',pid,'活动日记'));
  const field = [subjectAction('subject-incident',pid,'登记异常')];
  if (running) field.push(subjectAction('subject-hold',pid,'暂停催补'));
  if (subjectCanReplace(row)) field.push(subjectAction('subject-swap',pid,'更换设备'));
  if (preparing) {
    if (row.status==='scheduled' && !row.phone_only) field.push(subjectAction('skip-preparation-test',pid,'跳过测试'));
    field.push(subjectAction('subject-cancel',pid,'取消准备'));
  }
  if (running && !row.awaiting_final_morning && (!row.end_date || row.end_date > me.date_local))
    field.push(subjectAction('end-study',pid,'结束曝光'));
  if (['scheduled','ready','running'].includes(row.status)) field.push(subjectAction('subject-withdraw',pid,'立即退出','danger'));
  const checks = [];
  if (preparing || running) {
    if (!row.s1_confirmed_at_utc) checks.push('缺少 S1 核对记录');
    if (row.portal_enabled === false) checks.push('请在配置卡生成被试入口');
  }
  const light = row.lighting_current;
  const outstanding = subjectOutstanding(row);
  const facts = [
    ['联系', [row.phone, row.wechat && '微信 ' + row.wechat].filter(Boolean).join(' · ')],
    ['GPS 回传', row.gps_last_received_at_utc && fmtTime(row.gps_last_received_at_utc)],
    ['光谱', row.lighting_target_date && row.lighting_target_date + (light?.valid_pct!=null ? ' · 有效 ' + light.valid_pct + '%' : '')],
  ].filter(([,value]) => value);
  return `<tr data-subject-panel="${esc(pid)}"><td colspan="6">
    <div class="subject-detail" role="region" aria-label="${esc(pid)} 详情与处置">
      ${facts.length ? `<dl>${facts.map(([label,value]) => `<div><dt>${label}</dt><dd>${esc(value)}</dd></div>`).join('')}</dl>` : ''}
      ${checks.length ? `<p class="subject-notes subject-alert">${checks.join(' · ')}</p>` : ''}
      ${outstanding.length ? `<p class="subject-notes subject-alert">结题待办　${esc(outstanding.join('、'))}</p>` : ''}
      ${light?.message && !['pending','uploaded'].includes(light.status) ? `<p class="subject-notes subject-alert">光谱　${esc(light.message)}</p>` : ''}
      ${row.notes ? `<p class="subject-notes">备注　${esc(row.notes)}</p>` : ''}
      <div class="subject-buttons"><strong>资料与采集</strong>${actions.join('')}</div>
      <div class="subject-buttons"><strong>现场处置</strong>${field.join('')}</div>
    </div>
  </td></tr>`;
}

function subjectRow(row) {
  const pid = row.participant_id;
  const packs = (row.pending_return_packs || []).filter(id => row.logistics_status!=='returning' || id!==row.pack_id);
  const returns = packs.length ? '待收回 ' + packs.join('、') : '';
  const missing = subjectOutstanding(row).length;
  const stageNote = row.closeout ? (missing ? '待核对 ' + missing + ' 项' : '结题任务齐全')
    : row.valid_days!=null && row.status==='running' ? '质检完整 ' + row.valid_days + ' 天' : '';
  return `<tr data-participant-id="${esc(pid)}" class="${pid===subjectExpanded?'subject-open':''}">
    <td><strong class="subject-name"><span>${esc(pid)}</span> ${esc(row.name)}</strong>
      <span class="subject-sub">${esc(row.assigned_ra||'待分配负责人')}</span></td>
    <td>${subjectStage(row)}${stageNote ? `<span class="subject-sub${missing?' subject-alert':''}">${esc(stageNote)}</span>` : ''}</td>
    <td data-label="进度">${subjectTiming(row)}</td>
    <td data-label="设备包">${esc(row.pack_id || '未分配')} ${row.logistics_status ? badge(row.logistics_status) : ''}
      ${returns?`<span class="subject-sub subject-alert">${esc(returns)}</span>`:''}</td>
    <td data-label="当前采集"><div class="subject-signals">${subjectSignals(row)}</div></td>
    <td><div class="subject-buttons">${subjectActions(row)}</div></td></tr>
    ${pid===subjectExpanded?subjectPanel(row):''}`;
}

function renderSubjectRows() {
  const search = $('subjectSearch').value.trim().toLowerCase();
  const filter = $('subjectStatus').value || 'all';
  $('subjectReset').hidden = !search && filter==='all';
  if (subjectLoadState) {
    $('subjectPager').hidden = true;
    $('subjectCount').textContent = subjectLoadState==='loading' ? '读取中…' : '读取失败';
    $('subjectRows').innerHTML = `<tr class="subject-empty"><td colspan="6">${subjectLoadState==='loading'
      ? '正在读取被试名册…' : '暂时无法读取名册。 <button class="btn small" data-subject-retry>重试</button>'}</td></tr>`;
    return;
  }
  const key = filter + ':' + search;
  if (key!==subjectFilterKey) {
    subjectFilterKey = key;
    subjectPage = 0;
    subjectExpanded = '';
  }
  if (subjectTarget && subjectTarget.toLowerCase()!==search) subjectTarget = '';
  const tokens = search.split(/\s+/);
  const rows = subjectCache.filter(row => {
    if (!subjectFilter(row,filter)) return false;
    if (subjectTarget) return row.participant_id===subjectTarget;
    if (!search) return true;
    const fields = [row.participant_id,row.name,row.assigned_ra,row.pack_id,...(row.pending_return_packs||[])].join(' ').toLowerCase();
    return tokens.every(token=>fields.includes(token));
  });
  const pages = Math.max(1,Math.ceil(rows.length / subjectPageSize));
  subjectPage = Math.max(0, Math.min(pages-1,subjectPage));
  const visible = rows.slice(subjectPage*subjectPageSize, (subjectPage+1)*subjectPageSize);
  $('subjectCount').textContent = rows.length===subjectCache.length ? `共 ${rows.length} 人` : `${rows.length} / ${subjectCache.length} 人`;
  $('subjectRows').innerHTML = visible.map(subjectRow).join('') ||
    `<tr class="subject-empty"><td colspan="6">${subjectCache.length?'暂无匹配被试':'暂无被试'}</td></tr>`;
  $('subjectPager').hidden = pages<=1;
  $('subjectPageInfo').textContent = `第 ${subjectPage+1} / ${pages} 页`;
  $('subjectPrev').disabled = subjectPage===0;
  $('subjectNext').disabled = subjectPage===pages-1;
}

function openSubjectWorkspace(pid) {
  subjectExpanded = subjectTarget = String(pid);
  $('subjectSearch').value = subjectTarget;
  $('subjectStatus').value = 'all';
  subjectFilterKey = 'all:' + subjectTarget.toLowerCase();
  subjectPage = 0;
  return showTab('subjects');
}

$('subjectReset').addEventListener('click', () => {
  $('subjectSearch').value = '';
  $('subjectStatus').value = 'all';
  subjectTarget = '';
  renderSubjectRows();
  $('subjectSearch').focus();
});
for (const [id,step] of [['subjectPrev',-1],['subjectNext',1]]) {
  $(id).addEventListener('click', () => {
    subjectPage += step;
    subjectExpanded = '';
    renderSubjectRows();
    $('subjectSearch').scrollIntoView({block:'center'});
  });
}

$('subjectRows').addEventListener('click', event => {
  const button = event.target.closest('button');
  if (!button) return;
  const data = button.dataset;
  if (data.subjectRetry!==undefined) renderSubjects();
  else if (data.subjectMore) {
    subjectExpanded = subjectExpanded===data.subjectMore ? '' : data.subjectMore;
    renderSubjectRows();
    const toggle = [...$('subjectRows').querySelectorAll('[data-subject-more]')].find(b=>b.dataset.subjectMore===data.subjectMore);
    toggle?.focus({preventScroll:true});
    if (subjectExpanded) $('subjectRows').querySelector('[data-subject-panel]')?.scrollIntoView({block:'nearest'});
  }
  else if (data.subjectIncident || data.subjectHold) openIncidentForm(data.subjectIncident || data.subjectHold, '', !!data.subjectHold);
  else if (data.subjectSwap) openReplaceDevice(data.subjectSwap);
  else if (data.subjectWithdraw || data.subjectCancel) {
    const row = subjectCache.find(x => x.participant_id === (data.subjectWithdraw || data.subjectCancel));
    if (!row) return;
    if (data.subjectWithdraw) openWithdrawal(row);
    else openCancelPreparation(row.participant_id, row);
  }
  else if (data.prepare) openPrepare(data.prepare);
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
  const outstanding = subjectOutstanding(subject);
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
  subjectLoadState = 'loading';
  renderSubjectRows();
  try {
    const rows = await api('/api/v1/web/subjects');
    if (request !== subjectRequest) return;
    subjectCache = rows;
    subjectLoadState = '';
  } catch (error) {
    if (request !== subjectRequest) return;
    subjectLoadState = 'failed';
    renderSubjectRows();
    throw error;
  }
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
  const body = {assigned_ra:$('seRa').value,notes:$('seNotes').value};
  if (!$('seStart').disabled) body.planned_start = $('seStart').value;
  if (!$('seEnd').disabled) body.planned_end = $('seEnd').value;
  return submitSubject('subjectEditDialog','subjectEditSubmit','',body,'被试信息已更新');
}

function enrollmentFields(prefix, subject) {
  // A cancelled preparation invalidates earlier checks, just as on the server.
  const current = subject.preparation_started_at_utc ? subject : {};
  const phoneDone = current.phone_checked_at_utc || current.gps_test_received;
  const checks = [];
  if (!current.consent_confirmed_at_utc)
    checks.push(`<label><input id="${prefix}Consent" type="checkbox"> 已核对本人知情同意</label>`);
  if (!current.s1_confirmed_at_utc)
    checks.push(`<label><input id="${prefix}S1" type="checkbox"> 已核对外部 S1 入组问卷</label>`);
  if (!phoneDone) {
    const phone = current.phone_check_exception
      ? `手机预检例外 · ${esc(current.phone_check_exception)}`
      : `<label>手机预检
          <select id="${prefix}PhoneMethod">
            <option value="">请选择核对结果</option>
            <option value="manual">已现场核对定位和回传</option>
            <option value="exception">暂未完成，登记例外</option>
          </select>
        </label>
        <input id="${prefix}PhoneNote" hidden maxlength="500" placeholder="请说明例外原因，仍需完成设备教学">`;
    checks.push(`<div id="${prefix}Phone">${phone}</div>`);
  }
  return checks.length ? `<div class="callout" id="${prefix}Checks">${checks.join('')}</div>` : '';
}

function watchEnrollment(prefix) {
  const method = $(prefix + 'PhoneMethod');
  if (method) method.addEventListener('change', () => {
    $(prefix + 'PhoneNote').hidden = method.value !== 'exception';
  });
}

function enrollmentInput(prefix, phoneOnly=false) {
  const subject = $(prefix === 'prep' ? 'prepareDialog' : 'startDialog').snapshot;
  const current = subject.preparation_started_at_utc ? subject : {};
  const body = {};
  if (!current.consent_confirmed_at_utc) body.consent_confirmed = !!$(prefix + 'Consent')?.checked;
  if (!current.s1_confirmed_at_utc) body.s1_confirmed = !!$(prefix + 'S1')?.checked;
  if (body.consent_confirmed === false || body.s1_confirmed === false) {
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
  if ($('prepPhone')) {
    $('prepPhone').hidden = !pack;
    $('prepChecks').hidden = !pack && !$('prepConsent') && !$('prepS1');
  }
  $('prepDelivery').parentElement.hidden = $('prepDelivery').disabled = !pack;
  $('prepTracking').parentElement.hidden = $('prepTracking').disabled = !pack || !$('prepDelivery').value;
  $('prepareSubmit').disabled = binding && !pack;
  $('prepareSubmit').textContent = pack || binding ? '分配设备并开始教学' : '开始手机预检';
}
$('prepPack').addEventListener('change', updatePrepareMode);
$('prepDelivery').addEventListener('change', updatePrepareMode);

function prepareSubject() {
  const phoneOnly = !$('prepPack').value && !$('prepareDialog').snapshot.phone_only;
  const checks = enrollmentInput('prep', phoneOnly);
  if (!checks) return;
  if (phoneOnly)
    return submitSubject('prepareDialog','prepareSubmit','/prepare',{...checks, phone_only:true},'已开始手机预检，尚未占用设备',true);
  const pack = $('prepareDialog').availablePacks.find(x => x.pack_id === $('prepPack').value);
  if (!pack) return toast('请核对实际发放的设备包','error');
  const body = {...checks, pack_id:pack.pack_id,pack_revision:pack.revision,
    delivery_method:$('prepDelivery').value,tracking_number:$('prepTracking').disabled ? '' : $('prepTracking').value};
  return submitSubject('prepareDialog','prepareSubmit','/prepare',body,'已进入准备测试',true);
}

function openCancelPreparation(pid, source = $('subjectEditDialog').snapshot) {
  const original = source?.participant_id === pid ? source : subjectCache.find(x => x.participant_id === pid);
  $('cancelPreparationDialog').snapshot = {...original,participant_id:pid};
  $('cancelPrepTitle').textContent = `取消准备测试 · ${pid}`;
  $('cancelPrepSubmit').disabled = false;
  $('cancelPrepReason').value = $('cancelPrepSent').value = '';
  $('cancelPrepSent').parentElement.hidden = $('cancelPrepSent').disabled = !!original?.phone_only;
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
  $('subjectEditTitle').textContent=`编辑被试 ${pid}`;
  $('seRa').value=x.assigned_ra||'';
  $('seNotes').value=x.notes||'';
  setReservationDates('se',x.start_date||x.expected_start,x.end_date||x.expected_end);
  const exposureEnded=Boolean(x.final_end||x.awaiting_final_morning||x.exposure_ended_at_utc||['completed','withdrawn'].includes(x.status));
  const startLocked=exposureEnded||x.status==='running'||Boolean(x.start_date);
  $('seStart').disabled=startLocked;$('seEnd').disabled=exposureEnded;
  $('seStart').parentElement.hidden = $('seEnd').parentElement.hidden = exposureEnded;
  $('subjectEditDevice').hidden = !x.pack_id;
  $('subjectEditDevice').innerHTML = subjectDeviceText(x);
  $('subjectEditDialog').showModal()
};

function updateStartDuration(shift) {
  const subject = $('startDialog').snapshot;
  const start = $('sStart').value, planned = planDays(subject.expected_start,subject.expected_end);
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
  $('startDeviceFacts').innerHTML = `<strong>当前设备包 ${esc(subject.pack_id || '—')}</strong>
    <span>Lighting ${esc(subject.light_serial || '—')} · AX3 ${esc(subject.ax3_serial || '—')}</span>
    ${subject.preparation_override_reason ? `<span>人工跳过测试 · ${esc(subject.preparation_override_reason)}</span>` : ''}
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
