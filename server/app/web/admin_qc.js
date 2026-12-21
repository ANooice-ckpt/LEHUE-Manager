// Use a single response for totals, row details, grouping and contact actions.
let qcRequest = 0;

function renderMaintenance(state) {
  const box = $('maintenanceStatus');
  if (!state) { box.hidden = true; return; }
  box.hidden = false;
  const gps = state.gps, light = state.lighting, jobs = state.jobs;
  const jobLabels = {daily_qc: '每日核查', gps_archive: 'GPS 归档检查', oss_backup: '异地备份'};
  const status = Object.entries(jobLabels).map(([key, label]) => {
    const job = jobs[key];
    if (!job) return `${label} · 暂无执行记录`;
    const error = job.error ? ` · 最近失败 ${esc(job.error)}（${fmtTime(job.last_attempt_utc)}）` : '';
    return `${label} · 上次成功 ${fmtTime(job.last_success_utc)} · ${job.duration_ms} ms${error}`;
  });
  if (!state.qc_enabled) status.push('定时核查未启用');
  if (state.qc_overdue) status.push('每日核查已超过两个运行周期未成功');
  const warn = state.qc_overdue || gps.pending || gps.conflicts || gps.invalid || light.pending ||
    Object.values(jobs).some(job => job.error);
  box.innerHTML = `<div class="row"><strong>采集服务</strong>
    <span class="badge ${warn ? 'warn' : ''}">${warn ? '需核对' : '近期状态'}</span></div>
    <p>GPS 待归档 ${gps.pending} 条${gps.pending ? ' · 最早 ' + fmtTime(gps.oldest_pending_at_utc) : ''}
    · 异常 ${gps.invalid} 条 · 事件冲突 ${gps.conflicts} 条
    · 光谱待确认 ${light.pending} 份${light.pending ? ' · 最早 ' + fmtTime(light.oldest) : ''}</p>
    <div class="muted">${status.join('<br>')}</div>`;
}

async function copyContact(participant, message, day = '') {
  if (!participant || !message) return;
  const data = await api(`/api/v1/web/subjects/${encodeURIComponent(participant)}/contact-link?date_local=${encodeURIComponent(day)}`);
  if (!data.portal_url) return toast('该被试已暂停催补、结束参与或入口不可用，请刷新后核对。','error');
  await copyText(message + `\n入口：${data.portal_url}`);
}

function qcRow(row) {
  const outstanding = row.pending_lighting_count
    ? `<div class="muted">${row.pending_lighting_count} 份待确认</div>` : '';
  const range = row.light_record_start && row.light_record_end
    ? `${row.light_record_start.replace('T',' ')} → ${row.light_record_end.replace('T',' ')}`
    : '时间范围未知';
  const duration = row.light_coverage_minutes == null ? '' : ` · ${(row.light_coverage_minutes / 60).toFixed(1)}h`;
  const issues = (row.issues || []).filter(issue => issue.type !== 'first_day_partial');
  const action = row.contact_held ? '<span class="badge warn">暂停催补</span>'
    : row.contact_allowed !== false && row.status === 'missing' && issues.length
    ? `<button class="btn small" data-qc-contact="${esc(row.participant_id)}"
         data-date="${esc(row.date_local)}" data-issues="${esc(issues.map(i => i.label).join('、'))}">复制联系文本</button>`
    : '';
  return `<tr class="qc-data-row">
    <td>${esc(row.date_local)}</td><td><strong>${esc(row.participant_id)}</strong></td>
    <td>${esc(row.study_day)}</td><td>${badge(row.status)}</td><td>${yesNo(row.evening)}</td>
    <td>${badge(row.lighting)}${row.light_valid_pct == null ? '' : ' ' + row.light_valid_pct + '%'}
      <div class="muted">${esc(range)}${duration} · ${row.light_records_total ?? 0} 条</div>${outstanding}</td>
    <td>${badge(row.gps_quality)}${row.gps_point_count ? ' ' + row.gps_point_count + '点' : ''}</td>
    <td>${yesNo(row.morning)}</td><td>${esc(row.missing_items || '—')} ${action}</td></tr>`;
}

async function renderDailyQc(run = false) {
  const request = ++qcRequest;
  const url = '/api/v1/web/daily-qc';
  const q = run ? await api(url + '/run', {method:'POST',body:'{}'}) : await api(url);
  if (request !== qcRequest) return;
  if (run) toast(`核查完成，完整 ${q.summary.ok}，异常 ${q.summary.missing}，待完成 ${q.summary.pending}`);
  const labels = [['暴露日','total'],['采集完整','ok'],['异常','missing'],['待核查','pending']];
  $('qcMetrics').innerHTML = labels.map(([label,key]) =>
    `<div class="metric"><div class="label">${label}</div><div class="value">${q.summary[key] || 0}</div></div>`
  ).join('');
  const groups = new Map();
  for (const row of q.rows) {
    if (!groups.has(row.date_local)) groups.set(row.date_local, []);
    groups.get(row.date_local).push(row);
  }
  $('qcRows').innerHTML = Array.from(groups.keys()).sort().reverse().map(day => {
    const rows = groups.get(day).sort((a, b) => a.participant_id.localeCompare(b.participant_id));
    return `<tr class="qc-date-group"><td colspan="9"><strong>${esc(day)}</strong>
        <span>${rows.length} 位被试</span></td></tr>` + rows.map(qcRow).join('');
  }).join('');
  $('qcRows').querySelectorAll('[data-qc-contact]').forEach(button => {
    const {qcContact, date, issues} = button.dataset;
    button.addEventListener('click', () => copyContact(qcContact,
      `LEHUE 采集提醒｜被试 ${qcContact}\n${date} 实验日需要确认的项目有${issues}。请打开被试入口补充或检查，已处理可忽略。`, date));
  });
  const light = await api('/api/v1/web/lighting');
  if (request !== qcRequest) return;
  $('lightingRows').innerHTML = light.map(row => `<tr><td>${esc(row.date_local)}</td>
    <td><strong>${esc(row.participant_id)}</strong></td><td>${esc(row.original_filename)}</td>
    <td>${uploadLabel(row)}</td><td>${row.records_valid}/${row.records_total}</td><td>${row.valid_pct}%</td>
    <td>${fmtTime(row.uploaded_at_utc)}</td><td>${esc(row.parse_error || '—')} ${uploadActions(row)}</td></tr>`).join('');
}

function uploadLabel(row) {
  const label = {pending:'等待上传',uploaded:'待核查',abandoned:'已停止跟进'}[row.upload_status];
  return label || badge(row.parse_error && row.quality === 'valid' ? 'needs_review' : row.quality);
}

function uploadActions(row) {
  if (row.upload_status === 'abandoned') return '';
  const id = esc(row.upload_uid);
  const pending = ['pending','uploaded'].includes(row.upload_status);
  const qc = `<button class="btn small" data-check-upload="${id}">${pending ? '继续确认' : '重新核查'}</button>`;
  return pending ? qc + `<button class="btn small" data-abandon="${id}">停止跟进</button>` : qc;
}

$('lightingRows').addEventListener('click', async event => {
  const button = event.target.closest('button');
  if (!button) return;
  const {checkUpload, abandon} = button.dataset;
  const reason = abandon ? prompt('请填写停止跟进这份待上传文件的原因。原始对象保留，此项不再阻止结题。')?.trim() : '';
  if (abandon && !reason) return;
  button.disabled = true;
  try {
    const url = `/api/v1/web/lighting/${encodeURIComponent(checkUpload || abandon)}/${abandon ? 'abandon' : 'qc'}`;
    await api(url, {method:'POST',body:JSON.stringify({reason})});
    toast(abandon ? '已保留停止跟进的原因' : '光谱核查完成');
    await renderDailyQc();
  } finally {
    button.disabled = false;
  }
});

async function runDailyQc() {
  $('runQcBtn').disabled = true;
  try {
    await renderDailyQc(true);
  } finally {
    $('runQcBtn').disabled = false;
  }
}
