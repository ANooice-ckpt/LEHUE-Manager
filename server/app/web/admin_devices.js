let deviceCache = [], editingDevice = null;
let deviceListRequest = 0, replacementRequest = 0, replacement = null;
const deviceWrites = new Set();

function editDevice(pack) {
  $('dStatus').replaceChildren(new Option('可用', 'available'), new Option('维修', 'repair'), new Option('停用', 'disabled'));
  const current = deviceCache.find(x => x.pack_id === pack);
  // A background list refresh must not silently advance the open form's revision.
  editingDevice = current ? {pack, revision:current.revision} : null;
  if (current) $('dPack').value = current.pack_id;
  selectValue('dStatus', current?.status || 'available');
  $('dLight').value = current?.light_serial || '';
  $('dAx3').value = current?.ax3_serial || '';
  $('dNotes').value = current?.notes || '';
}

async function writeDevice(pack, url, body, success) {
  if (deviceWrites.has(pack)) return false;
  deviceWrites.add(pack);
  let saved = false;
  try {
    await api(url, {method:'POST', body:JSON.stringify(body)});
    saved = true;
    toast(success);
    return await renderDevices();
  } catch (error) {
    toast(saved ? '设备已更新，列表刷新失败，请手动刷新核对' : error.message, 'error');
    return false;
  } finally {
    deviceWrites.delete(pack);
  }
}

async function saveDevice() {
  const pack = $('dPack').value.trim().toUpperCase();
  const editor = editingDevice;
  if ($('saveDeviceBtn').disabled || deviceWrites.has(pack)) return;
  if (editor ? editor.pack !== pack : deviceCache.some(x => x.pack_id === pack)) {
    editDevice(pack);
    toast('设备编号已切换，请核对修改后保存');
    return;
  }
  const body = {pack_id:pack, status:$('dStatus').value, light_serial:$('dLight').value,
    ax3_serial:$('dAx3').value, notes:$('dNotes').value};
  if (editor) body.expected_revision = editor.revision ?? undefined;
  else body.create_only = true;
  $('saveDeviceBtn').disabled = true;
  try {
    const refreshed = await writeDevice(pack, '/api/v1/web/devices', body, '设备包已保存');
    if (refreshed && editingDevice === editor && $('dPack').value.trim().toUpperCase() === pack &&
        $('dStatus').value === body.status && $('dLight').value === body.light_serial &&
        $('dAx3').value === body.ax3_serial && $('dNotes').value === body.notes) {
      editDevice(pack);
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
      <input id="ax3Note" class="full" hidden maxlength="500" placeholder="请说明未取数或未使用的原因">
    </div>
    <p class="muted">仅登记核对结果。请在本地保存原件。核对后仍需检查、清洁和充电，再恢复可用。</p>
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
    if (!result || (result === 'exception' && !note)) {
      (result ? $('ax3Note') : $('ax3Result')).focus();
      return toast('请核对结果，未取数时请填原因', 'error');
    }
    buttons.forEach(b => b.disabled = true);
    try {
      const saved = await writeDevice(row.pack_id, `/api/v1/web/devices/${encodeURIComponent(row.pack_id)}/flow`, {
        expected_revision:row.revision, assignment_id:row.ax3_pending_assignment,
        action:button.dataset.reviewAx3, ax3_review_status:result, ax3_review_note:note,
      }, 'AX3 取数核对已登记');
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

function deviceRow(x) {
  const actions = {returning:['confirm-returned', '确认收回'], returned:['make-available', '整备完成/重新可用']};
  const flow = x.ax3_pending_assignment ? ['review-ax3','核对 AX3 取数'] : actions[x.status];
  const id = esc(x.pack_id);
  const revision = x.revision == null ? '' : `data-revision="${esc(x.revision)}"`;
  return `<tr><td><strong>${id}</strong></td><td>${badge(x.status)}</td>
    <td>${esc(x.current_participant_id || '—')}</td><td>${esc(x.light_serial || '—')}</td>
    <td>${esc(x.ax3_serial || '—')}${x.ax3_pending_assignment ? '<br><span class="badge warn">待核对取数</span>' : ''}</td><td>${esc(x.issued_date || '—')}</td>
    <td>${esc(x.expected_return_date || '—')}</td><td>${esc(x.notes || '')}
      <button class="btn small" data-edit-device="${id}">编辑</button>
      ${flow ? `<button class="btn small primary" data-flow="${id}" data-action="${flow[0]}" ${revision}>${flow[1]}</button>` : ''}
    </td></tr>`;
}

async function renderDevices() {
  const request = ++deviceListRequest;
  const rows = await api('/api/v1/web/devices');
  if (request !== deviceListRequest) return false;
  deviceCache = rows;
  $('deviceRows').innerHTML = deviceCache.map(deviceRow).join('');
  return true;
}

$('deviceRows').addEventListener('click', event => {
  const button = event.target.closest('button[data-edit-device],button[data-flow]');
  if (!button) return;
  if (button.dataset.flow) {
    // The second click of a double click must not also mark a just-returned pack available.
    if (event.detail <= 1) void deviceFlow(button);
    return;
  }
  editDevice(button.dataset.editDevice);
  $('dPack').scrollIntoView({block:'center'});
  $('dNotes').focus();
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
  const available = packs.filter(x => x.status === 'available' && !x.current_participant_id && x.pack_id !== previousPack);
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
