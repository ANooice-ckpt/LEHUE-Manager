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
  if (!confirm(message + '\n\n确认复制以上文字及个人入口？请核对接收人和最近一次联系情况。')) return;
  const data = await api(`/api/v1/web/subjects/${encodeURIComponent(participant)}/contact-link?date_local=${encodeURIComponent(day)}`);
  if (!data.portal_url) return toast('该被试已暂停催补、结束参与或入口不可用，请刷新后核对。','error');
  await copyText(message + `\n入口：${data.portal_url}`);
}



let qcPreviewVersion = 0;
async function previewQcContact(pid, day, fromIncidents = false) {
  const version = ++qcPreviewVersion;
  const base = '/api/v1/web/subjects/' + encodeURIComponent(pid);
  const url = base + '/qc-contact?date_local=' + encodeURIComponent(day) + '&incidents_only=' + Boolean(fromIncidents);
  const changed = '该日已补交、暂停或状态已变，请刷新核对。';
  const contactState = data => {
    const last = data.recent;
    if (!last) return '';
    const word = {claimed:'认领',contacted:'联系',waiting:'登记等待回复'}[last.status] || '跟进';
    return '上次由 ' + last.operator + ' 于 ' + fmtTime(last.at_utc) + ' ' + word +
      '，复核时间 ' + fmtTime(last.next_at_utc) + '。';
  };
  const preview = await api(url);
  if (version !== qcPreviewVersion) return;
  if (!preview.contact_text) return toast(preview.blocked ? contactState(preview) || changed : changed,'error');
  const note = contactState(preview);
  if (!confirm((note ? note + '\n\n' : '') + preview.contact_text +
      '\n\n确认后将认领本日跟进并复制以上文字和个人入口。请核对接收人，实际联系后再登记。')) return;
  if (!preview.claimed) {
    await api(base + '/followup',{method:'POST',body:JSON.stringify({
      date_local:day, status:'claimed', previous_id:preview.recent?.id || 0,
    })});
  }
  const current = await api(url + '&with_link=true');
  if (version !== qcPreviewVersion) return;
  if (!current.portal_url || current.contact_text !== preview.contact_text)
    return toast(current.blocked ? contactState(current) || changed : changed,'error');
  await copyText(current.contact_text + '\n入口：' + current.portal_url);
  if (version === qcPreviewVersion && typeof showFollowup === 'function') await showFollowup(pid, day);
}

let qcHoursRequest = 0;
async function openQcHours(uploadUid, pid, day) {
  const request = ++qcHoursRequest;
  let dialog = $('qcHours');
  if (!dialog) {
    dialog = document.createElement('dialog');
    dialog.id = 'qcHours';
    dialog.setAttribute('aria-labelledby','qcHoursTitle');
    dialog.innerHTML = '<div class="dialog-body"><h2 id="qcHoursTitle"></h2>' +
      '<div id="qcHoursBody"></div><div class="form-actions"><button class="btn">关闭</button></div></div>';
    dialog.querySelector('button').addEventListener('click', () => dialog.close());
    dialog.addEventListener('close', () => {
      if (dialog.open) return;
      ++qcHoursRequest;
      $('qcHoursBody').replaceChildren();
    });
    document.body.appendChild(dialog);
  }
  const box = $('qcHoursBody');
  $('qcHoursTitle').textContent = '被试 ' + pid + ' · ' + day + ' 光谱时间覆盖';
  box.textContent = '正在读取逐小时记录…';
  if (!dialog.open) dialog.showModal();
  try {
    const data = await api('/api/v1/web/lighting/' + encodeURIComponent(uploadUid) + '/hours');
    if (!dialog.open || request !== qcHoursRequest) return;
    if (data.participant_id !== pid || data.date_local !== day || data.upload_uid !== uploadUid)
      throw new Error('归属已变化，请刷新后核对。');
    if (data.hourly_status !== 'available') {
      box.textContent = data.hourly_status === 'legacy' ? '历史文件未计算逐小时结果。' : '没有可归属的时间格，请核对原件。';
      return;
    }
    const seconds = value => value == null ? '未计算' : esc(value) + ' 秒';
    const rows = data.hours.map(h => {
      const observed = h.observed_bins > 0, marked = observed && h.spectrum_bins < h.observed_bins;
      return `<tr ${marked?'data-partial':''}>
        <td>${h.hour >= 24 ? '次日 ' : ''}${esc(String(h.clock_hour).padStart(2,'0'))}:00</td>
        <td>${esc(h.observed_bins)}</td>
        <td><progress max="360" value="${esc(h.spectrum_bins)}" aria-label="有效光谱格"></progress>
          ${esc(h.spectrum_bins)}</td><td>${esc(h.saturated_bins)}</td>
        <td>${seconds(h.longest_spectrum_gap_seconds)}</td></tr>`;
    }).join('');
    box.innerHTML = `<p>间隔中位数 ${seconds(data.light_interval_seconds)} · 记录内最长无有效光谱时段 ${seconds(data.light_gap_seconds)}</p>
      ${data.light_warning ? '<p class="badge warn">'+esc(data.light_warning)+'</p>' : ''}
      <details class="field-notes"><summary>统计口径 · ${esc(data.study_timezone)}</summary>
        <p>每小时 360 个 10 秒格。小时缺口包含录制前后，记录内缺口只计首末观测之间。覆盖不代表佩戴。</p>
      </details>
      <div class="table-wrap"><table><thead><tr><th>整点</th><th>有记录</th><th>有效光谱格</th>
      <th>饱和格</th><th>小时最长缺口</th></tr></thead><tbody>${rows}</tbody></table></div>`;
  } catch (error) {
    if (dialog.open && request === qcHoursRequest) box.textContent = '读取失败。' + error.message;
  }
}

function qcRow(row) {
  const outstanding = row.pending_lighting_count
    ? `<div class="muted">${row.pending_lighting_count} 份待确认</div>` : '';
  const range = row.light_record_start && row.light_record_end
    ? `${row.light_record_start.replace('T',' ')} → ${row.light_record_end.replace('T',' ')}`
    : '时间范围未知';
  const duration = row.light_coverage_minutes == null ? '' : ` · ${(row.light_coverage_minutes / 60).toFixed(1)}h`;
  const issues = (row.issues || []).filter(issue => (row.contact_types ||
    ['missing_morning','missing_evening','missing_light','pending_light']).includes(issue.type));
  const attrs = `data-pid="${esc(row.participant_id)}" data-date="${esc(row.date_local)}"`;
  const action = row.contact_held ? '<span class="badge warn">暂停催补</span>'
    : row.contact_allowed !== false && row.status === 'missing' && issues.length
    ? `<button class="btn small" data-qc-contact="${esc(row.participant_id)}" ${attrs}
         data-issues="${esc(issues.map(i => i.label).join('、'))}">预览联系文本</button>` : '';
  const waiting = row.status === 'pending';
  const neutral = label => `<span class="badge">${label}</span>`;
  const upcoming = row.awaiting_morning ? '未到时' : '待交';
  const form = (yes, next) => !yes && waiting ? neutral(next ? upcoming : '待交') : yesNo(yes);
  const lighting = waiting && row.lighting === 'missing' ? neutral(upcoming) : badge(row.lighting);
  const gps = waiting && !row.gps ? neutral('待核查') : badge(row.gps_quality);
  const interval = row.light_interval_seconds == null ? '' : ' · 间隔 ' + esc(row.light_interval_seconds) + ' 秒';
  const details = row.light_upload_uid ?
    `<button class="btn small" data-hours-uid="${esc(row.light_upload_uid)}" ${attrs}>逐小时</button>` : '';
  return `<tr class="qc-data-row">
    <td><button class="text-btn" data-qc-day ${attrs} title="查看当日采集详情">${esc(row.participant_id)}</button></td>
    <td>${esc(row.study_day)}</td><td>${badge(row.status)}</td><td>${form(row.evening,false)}</td>
    <td>${lighting}${row.light_valid_pct == null ? '' : ' ' + row.light_valid_pct + '%'}${interval} ${details}
      ${row.light_records_total == null ? '' : '<div class="muted">'+esc(range)+duration+' · '+row.light_records_total+' 条</div>'}
      ${row.light_spectrum_bins == null ? '' : '<div class="muted">'+esc(row.light_spectrum_bins)+' 个有效光谱格</div>'}
      ${outstanding}</td>
    <td>${gps}${row.gps_point_count ? ' ' + row.gps_point_count + '点' : ''}</td>
    <td>${form(row.morning,true)}${row.waking_date ? '<div class="muted">'+esc(row.waking_date)+'</div>' : ''}</td>
    <td>${row.light_warning ? '<div class="badge warn">主试核对</div> '+esc(row.light_warning)+'<br>' : ''}
      ${esc(row.missing_items || '—')} ${action}</td></tr>`;
}

$('qcRows').addEventListener('click', event => {
  const button = event.target.closest('button');
  if (!button) return;
  const {pid, date, hoursUid, qcContact} = button.dataset;
  if (button.hasAttribute('data-qc-day')) return openTimeline(pid,date);
  if (hoursUid) return openQcHours(hoursUid,pid,date);
  if (qcContact) return previewQcContact(qcContact,date);
});

let qcSnapshotRows = [], qcPage = 0;
const qcPageSize = 60;
function setupQcFilters() {
  if ($('qcTools')) return;
  $('qcMetrics').insertAdjacentHTML('afterend', `<div class="row" id="qcTools">
    <input type="search" id="qcFind" placeholder="被试 ID 或负责人" aria-label="查找核查记录">
    <input type="date" id="qcDay" aria-label="按暴露日筛选">
    <select id="qcFilter" aria-label="按状态筛选"><option value="">全部状态</option>
    <option value="missing">采集异常</option><option value="pending">待核查</option>
    <option value="ok">采集完整</option><option value="review">光谱时间待核对</option>
    <option value="contact">可补交</option><option value="held">暂停催补</option></select>
    <button class="btn small" id="qcReset">清除筛选</button>
    <button class="btn small" id="qcPrev">上一页</button>
    <span class="muted" id="qcResultCount" aria-live="polite"></span>
    <button class="btn small" id="qcNext">下一页</button></div>`);
  for (const id of ['qcFind','qcDay','qcFilter']) $(id).addEventListener('input',()=>{
    qcPage = 0;
    drawQcRows();
  });
  $('qcPrev').addEventListener('click',()=>{ qcPage--; drawQcRows(); });
  $('qcNext').addEventListener('click',()=>{ qcPage++; drawQcRows(); });
  $('qcReset').addEventListener('click',()=>{
    $('qcFind').value = $('qcDay').value = $('qcFilter').value = '';
    qcPage = 0;
    drawQcRows();
  });
}

function drawQcRows() {
  const query = $('qcFind').value.trim().toLowerCase(), status = $('qcFilter').value, day = $('qcDay').value;
  const selected = qcSnapshotRows.filter(row =>
    (!query || [row.participant_id,row.assigned_ra].join(' ').toLowerCase().includes(query)) &&
    (!day || day === row.date_local) &&
    (!status || row.status === status || (status === 'held' && row.contact_held) ||
      (status === 'review' && row.light_warning) || (status === 'contact' && row.contact_types?.length)));
  const pages = Math.max(1,Math.ceil(selected.length / qcPageSize));
  qcPage = Math.min(Math.max(0,qcPage),pages-1);
  $('qcPrev').disabled = qcPage === 0;
  $('qcNext').disabled = qcPage === pages-1;
  $('qcPrev').hidden = $('qcNext').hidden = pages<=1;
  $('qcReset').hidden = !(query||status||day);
  $('qcResultCount').textContent = '筛选 ' + selected.length + ' / ' + qcSnapshotRows.length +
    ' 个暴露日 · 第 ' + (qcPage+1) + ' / ' + pages + ' 页';
  const groups = new Map();
  for (const row of selected.slice(qcPage * qcPageSize, (qcPage+1) * qcPageSize)) {
    if (!groups.has(row.date_local)) groups.set(row.date_local, []);
    groups.get(row.date_local).push(row);
  }
  $('qcRows').innerHTML = Array.from(groups.keys()).map(day => {
    const rows = groups.get(day);
    return `<tr class="qc-date-group"><td colspan="8"><strong>${esc(day)}</strong>
        <span>本页 ${rows.length} 位被试</span></td></tr>` + rows.map(qcRow).join('');
  }).join('') || '<tr><td colspan="8" class="muted">暂无符合条件的暴露日</td></tr>';
}

async function renderDailyQc(run = false) {
  const request = ++qcRequest;
  const url = '/api/v1/web/daily-qc';
  let q;
  try {
    q = run ? await api(url + '/run', {method:'POST',body:'{}'}) : await api(url);
  } catch (error) {
    if (request !== qcRequest) return;
    $('qcMetrics').textContent = '核查数据刷新失败，请重试。';
    qcSnapshotRows = [];
    if ($('qcTools')) drawQcRows();

    throw error;
  }
  if (request !== qcRequest) return;
  if (run) toast(`核查完成，完整 ${q.summary.ok}，异常 ${q.summary.missing}，待完成 ${q.summary.pending}`);
  const labels = [['暴露日','total'],['采集完整','ok'],['异常','missing'],['待核查','pending']];
  $('qcMetrics').innerHTML = labels.map(([label,key]) =>
    `<div class="metric"><div class="label">${label}</div><div class="value">${q.summary[key] || 0}</div></div>`
  ).join('');
  qcSnapshotRows = q.rows.slice().sort((a,b)=>b.date_local.localeCompare(a.date_local) ||
    a.participant_id.localeCompare(b.participant_id));
  setupQcFilters();
  drawQcRows();
}

let uploadRequest=0;
async function renderUploads(){
  const request=++uploadRequest;
  $('uploadLimit').hidden=true;
  const params=new URLSearchParams();
  const pid=$('uploadPid').value.trim(), date=$('uploadDate').value;
  if(pid)params.set('participant_id',pid);
  if(date)params.set('date_local',date);
  const status=msg=>$('lightingRows').innerHTML='<tr><td colspan="8" class="muted">'+msg+'</td></tr>';
  status('正在读取原件…');
  let light;
  try {
    light=await api('/api/v1/web/lighting'+(params.toString()?'?'+params:''));
  }catch(error){
    if(request!==uploadRequest)return;
    status('读取失败，请重新查询。');
    throw error;
  }
  if(request!==uploadRequest)return;
  $('uploadLimit').hidden=light.length<1000;
  if(!light.length)return status('没有符合条件的光谱原件');
  $('lightingRows').innerHTML = light.map(row => `<tr><td>${esc(row.date_local)}</td>
    <td><strong>${esc(row.participant_id)}</strong></td><td>${esc(row.original_filename)}</td>
    <td>${uploadLabel(row)}</td><td>${row.records_valid}/${row.records_total}</td><td>${row.valid_pct}%</td>
    <td>${fmtTime(row.uploaded_at_utc)}</td><td>${esc(row.parse_error || '—')} ${uploadActions(row)}</td></tr>`).join('');
}

$('uploadFind').addEventListener('submit',event=>{
  event.preventDefault();
  renderUploads().catch(e=>toast(e.message,'error'));
});
$('uploadFind').addEventListener('reset',event=>{
  event.preventDefault();
  $('uploadPid').value=$('uploadDate').value='';
  renderUploads().catch(e=>toast(e.message,'error'));
});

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
    await renderUploads();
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
