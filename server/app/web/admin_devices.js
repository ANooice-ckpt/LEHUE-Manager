let deviceCache = [], editingDevice = null;
let deviceListRequest = 0, replacementRequest = 0, replacement = null;
const deviceWrites = new Set();
const deviceLabels = {
  available:'可用', outbound:'配送中', in_use:'使用中', returning:'待回收', returned:'待整备',
  repair:'暂不可用', disabled:'暂不可用',
};
let deviceFilter = 'all';

function deviceUnavailable(row) {
  return row.status === 'repair' || row.status === 'disabled';
}

function editDevice(pack = '') {
  const current = pack ? deviceCache.find(x => x.pack_id === pack) : null;
  if (pack && !current) return toast('设备信息已变化，请刷新核对', 'error');
  const dialog = $('deviceEditor');
  if (dialog.open) return;
  // A background list refresh must not silently advance the open form's revision.
  editingDevice = {pack, revision:current?.revision};
  const status = current?.status || 'available';
  const outside = ['outbound','in_use','returning'].includes(status);
  const pending = Boolean(current?.ax3_pending_assignment);
  // Keep the original value for historical repair/disabled records even on a notes-only edit.
  const choices = [status];
  if (status === 'returned' || (status === 'available' && !current?.current_participant_id)) choices.push('repair');
  if (current && deviceUnavailable(current) && !pending && !current.current_participant_id) choices.push('available');
  $('dStatus').replaceChildren(...choices.map(key => new Option(deviceLabels[key] || '待核对', key)));
  $('dStatus').parentElement.hidden = $('dStatus').disabled = choices.length < 2;
  $('deviceEditorTitle').textContent = current ? '编辑设备包 · ' + pack : '新增设备包';
  $('dPack').value = pack;
  $('dPack').readOnly = !!pack;
  $('dLight').value = current?.light_serial || '';
  $('dAx3').value = current?.ax3_serial || '';
  $('dLight').readOnly = outside;
  $('dAx3').readOnly = outside || pending;
  $('dNotes').value = current?.notes || '';
  $('deviceError').textContent = '';
  $('deviceHint').textContent = outside ? '设备已发放。需要换机时，请在对应被试的记录中办理。'
    : pending ? '请先核对 AX3 取数结果，再更换腕表或恢复可用。'
    : status === 'returned' ? '完成检查、清洁和充电后，回到列表确认整备完成。'
    : current && deviceUnavailable(current) ? '恢复可用前，请核实设备完好、原件已保存，并完成清洁和充电。' : '';
  dialog.showModal();
  $(pack ? 'dNotes' : 'dPack').focus();
}

$('addDeviceBtn').addEventListener('click', () => editDevice());
$('cancelDeviceBtn').addEventListener('click', () => $('deviceEditor').close());

async function writeDevice(pack, url, body, success, errorBox = null) {
  if (deviceWrites.has(pack)) return false;
  deviceWrites.add(pack);
  let saved = false;
  try {
    await api(url, {method:'POST', body:JSON.stringify(body)});
    saved = true;
    toast(success);
    await renderDevices();
    return true;
  } catch (error) {
    if (!saved && errorBox?.closest('dialog')?.open) errorBox.textContent = error.message;
    else toast(saved ? '设备已更新，列表刷新失败，请手动刷新核对' : error.message, 'error');
    return saved;
  } finally {
    deviceWrites.delete(pack);
  }
}

async function saveDevice() {
  const pack = $('dPack').value.trim().toUpperCase();
  const editor = editingDevice;
  if (!$('deviceEditor').open || !editor || $('saveDeviceBtn').disabled || deviceWrites.has(pack)) return;
  const errorBox = $('deviceError');
  errorBox.textContent = '';
  if (!/^[A-Z][A-Z0-9_-]{1,15}$/.test(pack)) {
    errorBox.textContent = '请填写 2–16 位设备包编号，字母开头，可含数字、短横线和下划线。';
    $('dPack').focus();
    return;
  }
  if (editor.pack ? editor.pack !== pack : deviceCache.some(x => x.pack_id === pack)) {
    errorBox.textContent = '设备包已登记或编号已变化，请在列表点击编号编辑。';
    return;
  }
  const body = {pack_id:pack, status:$('dStatus').value, light_serial:$('dLight').value,
    ax3_serial:$('dAx3').value, notes:$('dNotes').value};
  if (editor.pack) body.expected_revision = editor.revision ?? undefined;
  else body.create_only = true;
  $('saveDeviceBtn').disabled = true;
  try {
    const saved = await writeDevice(pack, '/api/v1/web/devices', body, '设备包已保存', errorBox);
    if (saved && editingDevice === editor && $('dPack').value.trim().toUpperCase() === pack &&
        $('dStatus').value === body.status && $('dLight').value === body.light_serial &&
        $('dAx3').value === body.ax3_serial && $('dNotes').value === body.notes) {
      $('deviceEditor').close();
    }
  } finally {
    $('saveDeviceBtn').disabled = false;
  }
}

function reviewAx3(row) {
  if ($('ax3Dialog')) return;
  const dialog = document.createElement('dialog');
  const participant = row.ax3_pending_participant_id || row.current_participant_id || '历史交接';
  const canRestock = row.status === 'returned';
  dialog.id = 'ax3Dialog';
  dialog.innerHTML = `<div class="dialog-body">
    <h2>核对 AX3 · ${esc(row.pack_id)}</h2>
    <div class="callout">被试 ${esc(participant)} · 腕表 ${esc(row.ax3_pending_serial || row.ax3_serial || '未登记')}</div>
    <div class="dialog-grid">
      <label class="full">取数结果
        <select id="ax3Result">
          <option value="">请先核对本次回收的腕表原件</option>
          <option value="backed_up">已导出、确认可读并完成备份</option>
          <option value="exception">无法取数或本次未使用</option>
        </select>
      </label>
      <input id="ax3Note" class="full" hidden maxlength="500" placeholder="请说明未取数或未使用的原因" aria-label="未取数或未使用的原因">
    </div>
    <p class="muted">仅登记核对结果。请在本地保存原件。核对后仍需检查、清洁和充电，再恢复可用。</p>
    <p id="ax3Error" role="alert"></p>
    <div class="form-actions">
      <button class="btn" id="ax3Cancel">取消</button>
      <button class="btn" data-review-ax3="review-ax3">仅登记取数</button>
      ${canRestock ? '<button class="btn primary" data-review-ax3="make-available">登记并确认整备完成</button>' : ''}
    </div>
  </div>`;
  document.body.append(dialog);
  dialog.addEventListener('close', () => dialog.remove(), {once:true});
  $('ax3Cancel').onclick = () => dialog.close();
  $('ax3Result').onchange = () => { $('ax3Note').hidden = $('ax3Result').value !== 'exception'; };
  const buttons = dialog.querySelectorAll('[data-review-ax3]');
  buttons.forEach(button => button.onclick = async () => {
    const result = $('ax3Result').value;
    const note = result === 'exception' ? $('ax3Note').value.trim() : '';
    $('ax3Error').textContent = '';
    if (!result || (result === 'exception' && !note)) {
      (result ? $('ax3Note') : $('ax3Result')).focus();
      $('ax3Error').textContent = '请核对结果，未取数时请填原因';
      return;
    }
    buttons.forEach(b => b.disabled = true);
    try {
      const saved = await writeDevice(row.pack_id, `/api/v1/web/devices/${encodeURIComponent(row.pack_id)}/flow`, {
        expected_revision:row.revision, assignment_id:row.ax3_pending_assignment,
        action:button.dataset.reviewAx3, ax3_review_status:result, ax3_review_note:note,
      }, 'AX3 取数核对已登记', $('ax3Error'));
      if (saved && dialog.open) dialog.close();
    } finally { buttons.forEach(b => b.disabled = false); }
  });
  dialog.showModal();
}

async function deviceFlow(button) {
  const {flow:pack, action, revision} = button.dataset;
  if (button.disabled || deviceWrites.has(pack)) return;
  if (action === 'review-ax3') {
    const row = deviceCache.find(x => x.pack_id === pack && x.revision === Number(revision));
    if (!row) return toast('设备信息已变化，请刷新核对', 'error');
    return reviewAx3({...row});
  }
  button.disabled = true;
  try {
    await writeDevice(pack, `/api/v1/web/devices/${encodeURIComponent(pack)}/flow`, {
      action, expected_revision:revision == null ? undefined : Number(revision),
    }, '设备状态已更新');
  } finally {
    button.disabled = false;
  }
}

function deviceGroup(row) {
  if (row.status === 'returning' || row.status === 'returned') return 'attention';
  if (deviceUnavailable(row)) return 'unavailable';
  if (row.status === 'available' && !row.current_participant_id) return 'available';
  return 'outside';
}

function deviceActionNeeded(row) {
  return Boolean(row.ax3_pending_assignment) || deviceGroup(row) === 'attention';
}

function deviceDates(row) {
  if (deviceGroup(row) === 'outside' || row.status === 'returning') {
    const due = row.expected_return_date, late = due && me?.date_local && due < me.date_local;
    return `<span class="${late ? 'device-overdue' : ''}">${due ? (late ? '逾期 · ' : '应收 ') + esc(due) : '未定回收日'}</span>
      ${row.issued_date ? `<small>发放 ${esc(row.issued_date)}</small>` : ''}`;
  }
  return row.returned_date ? `收回 ${esc(row.returned_date)}` : '—';
}

function deviceRow(x) {
  const actions = {returning:['confirm-returned', '确认收回'], returned:['make-available', '整备完成']};
  const flow = x.ax3_pending_assignment ? ['review-ax3','核对 AX3 取数'] : actions[x.status];
  const id = esc(x.pack_id);
  const pid = x.ax3_pending_participant_id || x.current_participant_id;
  const guidance = deviceUnavailable(x) ? '核实后恢复可用' : x.status === 'available' ? '可发放' : '—';
  const revision = x.revision == null ? '' : `data-revision="${esc(x.revision)}"`;
  return `<tr><td><button type="button" data-edit-device="${id}" aria-label="编辑设备包 ${id}" title="编辑设备包">
      ${id}<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true">
      <path d="m15 5 4 4M4 20l4-1L21 6l-3-3L5 16z"/></svg></button></td>
    <td><span class="device-stage" data-stage="${deviceGroup(x)}">${esc(deviceLabels[x.status] || '待核对')}</span></td>
    <td>${pid ? `<button type="button" data-device-subject="${esc(pid)}" title="打开被试记录">被试 ${esc(pid)}</button>` : '—'}</td>
    <td>${deviceDates(x)}</td>
    <td><div>光谱仪　${esc(x.light_serial || '—')}</div><small>AX3　${esc(x.ax3_serial || '—')}</small></td>
    <td><div class="device-notes" title="${esc(x.notes)}">${esc(x.notes || '—')}</div></td>
    <td>${flow ? `<button class="btn small primary" data-flow="${id}" data-action="${flow[0]}" ${revision}>${flow[1]}</button>`
      : `<span class="muted">${guidance}</span>`}
    </td></tr>`;
}

function drawDeviceRows() {
  const query = $('deviceSearch').value.trim().toLowerCase();
  const matches = deviceCache.filter(row => !query || [row.pack_id, row.current_participant_id, row.light_serial,
    row.ax3_serial, row.ax3_pending_serial, row.ax3_pending_participant_id, row.notes].some(v => v?.toLowerCase().includes(query)));
  const counts = {all:matches.length,attention:0,available:0,outside:0,unavailable:0};
  for (const row of matches) {
    counts[deviceGroup(row)]++;
    // A damaged pack can still need a data backup. Keep that handover visible in both views.
    if (row.ax3_pending_assignment && deviceGroup(row) !== 'attention') counts.attention++;
  }
  $('deviceFilters').querySelectorAll('button').forEach(button => {
    const group = button.dataset.deviceFilter;
    button.setAttribute('aria-pressed',String(deviceFilter === group));
    button.querySelector('b').textContent = counts[group];
  });
  const visible = matches.filter(row => deviceFilter === 'all' ||
    (deviceFilter === 'attention' ? deviceActionNeeded(row) : deviceGroup(row) === deviceFilter));
  visible.sort((a,b) => Number(deviceActionNeeded(b)) - Number(deviceActionNeeded(a)));
  $('deviceRows').innerHTML = visible.map(deviceRow).join('');
  $('deviceFoot').textContent = !deviceCache.length ? '暂无设备'
    : !visible.length ? '暂无匹配设备'
    : visible.length===deviceCache.length ? '' : `显示 ${visible.length} / ${deviceCache.length} 包`;
  $('deviceFoot').hidden = !$('deviceFoot').textContent;
}

function setDeviceView(group, query = '') {
  deviceFilter = group;
  $('deviceSearch').value = query;
  drawDeviceRows();
}

$('deviceSearch').addEventListener('input', drawDeviceRows);
$('deviceFilters').addEventListener('click', event => {
  const button = event.target.closest('[data-device-filter]');
  if (button) setDeviceView(button.dataset.deviceFilter, $('deviceSearch').value);
});

async function renderDevices() {
  const request = ++deviceListRequest;
  const rows = await api('/api/v1/web/devices');
  if (request !== deviceListRequest) return false;
  deviceCache = rows;
  drawDeviceRows();
  return true;
}

$('deviceRows').addEventListener('click', event => {
  const button = event.target.closest('button[data-edit-device],button[data-flow],button[data-device-subject]');
  if (!button) return;
  if (button.dataset.deviceSubject) return openSubjectWorkspace(button.dataset.deviceSubject);
  if (button.dataset.flow) {
    // The second click of a double click must not also mark a just-returned pack available.
    if (event.detail <= 1) void deviceFlow(button);
    return;
  }
  editDevice(button.dataset.editDevice);
});

async function openReplaceDevice(pid) {
  const request = ++replacementRequest;
  const current = subjectCache.find(row => row.participant_id === pid);
  if (!current) return;
  const previousPack = current.pack_id || '', revision = current.revision;
  let packs, history;
  try {
    [packs, history] = await Promise.all([
      api('/api/v1/web/devices'),
      api(`/api/v1/web/device-assignments?participant_id=${encodeURIComponent(pid)}`),
    ]);
  } catch (error) {
    if (request === replacementRequest) toast(error.message, 'error');
    return;
  }
  if (request !== replacementRequest || $('subjectEditDialog').open) return;
  const latest = subjectCache.find(row => row.participant_id === pid);
  if (!latest || (latest.pack_id || '') !== previousPack || latest.revision !== revision) {
    toast('被试或设备已变更，请重新打开换机窗口核对', 'error');
    return;
  }
  const dialog = $('replaceDeviceDialog');
  const available = packs.filter(x => x.status === 'available' && !x.current_participant_id && !x.ax3_pending_assignment && x.pack_id !== previousPack);
  replacement = {pid, previousPack, revision, packs:new Map(available.map(x => [x.pack_id, x.revision]))};
  $('replaceDeviceTitle').textContent = `被试 ${pid} · 更换设备 ${previousPack}`;
  $('replacePack').replaceChildren(
    new Option(available.length ? '请选择实际交接的新设备包' : '暂无可用设备包', ''),
    ...available.map(x => new Option(`${x.pack_id} · Lighting ${x.light_serial || '—'} · AX3 ${x.ax3_serial || '—'}`, x.pack_id)),
  );
  $('replaceDate').value = $('replaceDate').max = me.date_local;
  $('replaceTime').value = $('replaceReason').value = '';
  $('assignmentHistory').innerHTML = '<strong>分配历史</strong><br>' + history.map(x =>
    `${esc(x.effective_from_date)} → ${esc(x.effective_to_date || '当前')} · ${esc(x.pack_id)}
     · Lighting ${esc(x.light_serial || '未知')} · AX3 ${esc(x.ax3_serial || '未知')}${x.reason ? ' · ' + esc(x.reason) : ''}
     ${x.swap_check ? (x.swap_check==='pending'?' · 换机未核验':' · 换机已核验') : ''}
     ${x.ax3_review_status ? ' · ' + esc(({pending:'待核对',backed_up:'原件已备份',exception:'取数例外'})[x.ax3_review_status]) : ''}`
  ).join('<br>');
  $('replaceDeviceSubmit').disabled = true;
  dialog.showModal();
}

$('replacePack').addEventListener('change', () => {
  $('replaceDeviceSubmit').disabled = !replacement?.packs.has($('replacePack').value) || replacement.saving;
});

async function replaceDevice() {
  const dialog = $('replaceDeviceDialog');
  const opened = replacement, pack = $('replacePack').value;
  if (!dialog.open || !opened || opened.saving || !opened.packs.has(pack)) return;
  const body = {previous_pack_id:opened.previousPack, pack_id:pack,
    expected_revision:opened.revision ?? undefined, pack_revision:opened.packs.get(pack) ?? undefined,
    effective_date:$('replaceDate').value, effective_time:$('replaceTime').value, reason:$('replaceReason').value};
  opened.saving = true;
  $('replaceDeviceSubmit').disabled = true;
  try {
    const result = await api(`/api/v1/web/subjects/${encodeURIComponent(opened.pid)}/replace-device`,
      {method:'POST', body:JSON.stringify(body)});
    if (replacement === opened && dialog.open) dialog.close();
    toast(`被试 ${opened.pid} 已更换为 ${pack}，${result.repeat_teaching ? '请重新上传本机光谱短测' : '请到今日待办核对新仪器的记录状态'}`);
    await renderSubjects();
  } catch (error) {
    toast(error.message, 'error');
  } finally {
    opened.saving = false;
    if (replacement === opened) $('replaceDeviceSubmit').disabled = !opened.packs.has($('replacePack').value);
  }
}
