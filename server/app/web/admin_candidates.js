const contactLabels = {uncontacted:'未联系', no_answer:'未接', follow_up:'待回访', declined:'拒绝', scheduled:'已预约', reconfirmed:'本人已重新同意'};
const candidatePageSize = 50;
let candidatePage = 0, candidateRequest = 0, contactTarget = null, recruitmentRequest = 0;

function resetCandidateScope() {
  candidatePage = 0;
  $('candidateSearch').value = '';
  $('candidateStatus').value = 'needs_action';
  document.querySelectorAll('[data-candidate-filter]').forEach(el=>el.value='');
  $('candidateFilters').hidden = true;
  $('toggleCandidateFilters').setAttribute('aria-expanded','false');
}

function initCandidatePanel() {
  if ($('recruitment')) return;
  $('tab-candidates').insertAdjacentHTML('afterbegin', `
    <details class="card" id="recruitment">
      <summary><strong>当前招募进度</strong><span id="recruitBrief"></span><span class="muted">样本覆盖与报告</span></summary>
      <div class="row" style="margin:12px 0">
        <select aria-label="统计来源" id="recruitSource" style="max-width:100%"><option value="">全部来源</option></select>
        <button class="btn small" id="recruitReload">刷新统计</button>
      </div>
      <div id="recruitResults" aria-live="polite"></div>
      <details class="field-notes">
        <summary>统计口径</summary>
        <dl>
          <dt>人数</dt>
          <dd>S0 按各来源最新累计表去重。明确拒绝和未满 18 岁的未赋号者仅作参考。累计赋号包含历史关联，实际启动包含启动后退出者。</dd>
          <dt>样本覆盖</dt>
          <dd>按正式启动月份分季，退出者不计入配额。身份占比以本列总人数为分母，含待归类者。筛选只影响人数，目标对应全研究。联合分层为实际人数，未校准的 S0 分布不用于判定达标。</dd>
          <dt>个人报告</dt>
          <dd>报告意向取自 S2，人工更正优先。交付率按已结题且希望获取报告的人数计算。登记交付不会发送报告。</dd>
        </dl>
      </details>
    </details>`);
  $('recruitment').addEventListener('toggle', () => {
    if ($('recruitment').open) loadRecruitment();
    else recruitmentRequest++;
  });
  $('recruitSource').addEventListener('change', loadRecruitment);
  $('recruitReload').addEventListener('click', loadRecruitment);
  $('openS0Import').onclick = () => $('s0Dialog').showModal();
  $('openCandidateCreate').onclick = () => {
    $('candidateCreateError').textContent = '';
    $('candidateCreateDialog').showModal();
  };
  $('toggleCandidateFilters').onclick = () => {
    $('candidateFilters').hidden = !$('candidateFilters').hidden;
    $('toggleCandidateFilters').setAttribute('aria-expanded',String(!$('candidateFilters').hidden));
  };
  $('resetCandidateFilters').onclick = () => {
    resetCandidateScope();
    renderCandidateRows();
  };
  $('candidateRows').closest('.table-wrap').insertAdjacentHTML('beforebegin', `
    <div class="row" id="candidatePagination" style="display:none;margin:8px 0">
      <button class="btn small" id="candidatePrevious">上一页</button>
      <span class="muted" id="candidatePageLabel"></span>
      <button class="btn small" id="candidateNext">下一页</button>
    </div>`);
  $('candidatePrevious').onclick = () => { candidatePage--; renderCandidateRows(true); };
  $('candidateNext').onclick = () => { candidatePage++; renderCandidateRows(true); };
  $('candidateRows').addEventListener('click', e => {
    const button = e.target.closest('button');
    if (button?.dataset.promote) openPromote(button.dataset.promote);
    if (button?.dataset.profile) openCandidateProfile(button.dataset.profile);
    if (button?.dataset.candidateSubject) openSubjectWorkspace(button.dataset.candidateSubject);
    if (button?.dataset.reconfirm) reconfirmCandidate(button);
  });
  $('candidateFacts').addEventListener('click', e => {
    const button = e.target.closest('button');
    if (!button) return;
    const action = button.dataset;
    $('candidateProfile').close();
    if (action.promote) openPromote(action.promote);
    if (action.editCandidate) openCandidateEdit(action.editCandidate);
    if (action.contact) recordCandidateContact(action.contact);
  });
  $('candidateProfile').addEventListener('close', () => {
    if (!$('candidateProfile').open) $('candidateFacts').replaceChildren();
  });
  document.body.insertAdjacentHTML('beforeend', `
    <dialog id="candidateContactDialog" aria-labelledby="candidateContactTitle">
      <div class="dialog-body">
        <h2 id="candidateContactTitle">记录联系</h2>
        <p id="previousContact" class="muted"></p>
        <div class="dialog-grid">
          <label class="full">联系结果<select id="candidateOutcome">
            ${Object.entries(contactLabels).filter(([k])=>k!=='reconfirmed').map(([k,v])=>`<option value="${k}">${v}</option>`).join('')}
          </select></label>
          <label class="full">下次跟进（可选）<input id="candidateFollowup" placeholder="例如下周二下午回访"></label>
        </div>
        <p id="candidateContactError" role="alert"></p>
        <div class="form-actions">
          <button class="btn" id="candidateContactCancel">取消</button>
          <button class="btn primary" id="candidateContactSave">保存联系记录</button>
        </div>
      </div>
    </dialog>`);
  $('candidateContactCancel').onclick = () => $('candidateContactDialog').close();
  $('candidateContactSave').onclick = saveCandidateContact;
}

function populateCandidateFilters() {
  document.querySelectorAll('[data-candidate-filter]').forEach(select => {
    const field = select.dataset.candidateFilter, current = select.value;
    select.setAttribute('aria-label', select.dataset.label);
    const distinct = new Set(candidateCache.map(x => x[field] || ''));
    const values = [...distinct].filter(Boolean).sort();
    select.replaceChildren(new Option(select.dataset.label, ''), ...values.map(v => new Option(v,v)));
    select.value = values.includes(current) ? current : '';
    select.hidden = !select.value && distinct.size < 2;
  });
  const panel = $('candidateFilters');
  for (const group of panel.querySelectorAll('fieldset'))
    group.hidden = !group.querySelector('select:not([hidden])');
  const toggle = $('toggleCandidateFilters');
  toggle.hidden = !panel.querySelector('fieldset:not([hidden])');
  if (toggle.hidden) {
    panel.hidden = true;
    toggle.setAttribute('aria-expanded','false');
  }
}

// These are mutually exclusive views of the current list. They do not change enrollment status.
function candidateGroup(x) {
  if (!x.in_latest_snapshot) return 'history';
  if (x.linked_participant_id) return 'linked';
  if (x.reference_only || x.underage || x.contact_outcome==='declined') return 'reference';
  if (['reconfirmed','scheduled'].includes(x.contact_outcome)) return 'ready';
  return ['follow_up','no_answer'].includes(x.contact_outcome) ? 'follow' : 'uncontacted';
}

function candidateRestricted(x) {
  return x.reference_only || (!x.linked_participant_id && (x.underage || x.contact_outcome==='declined'));
}

function candidateRow(x) {
  const uid = esc(x.candidate_uid), state = candidateGroup(x);
  const restricted = candidateRestricted(x);
  const title = esc(candidateTitle(x));
  const contact = x.contact_outcome || 'uncontacted';
  const progress = restricted ? '仅参考调查' : x.linked_participant_id ? '被试 ' + x.linked_participant_id :
    contactLabels[contact] || '待核对';
  const note = restricted ? (x.underage?'未满 18 岁':'已明确拒绝') : x.contact_next_action ||
    (x.last_contacted_at_utc ? fmtTime(x.last_contacted_at_utc) : '');
  const review = !restricted && !x.linked_participant_id && x.review_items?.length;
  const info = [x.sex,x.age_group,x.identity_type].filter(Boolean).join(' · ');
  const phone = !restricted && (x.phone || (x.wechat && '微信 ' + x.wechat));
  let action = '';
  if (restricted) {
    action = x.can_reconfirm ? `<button class="btn small" data-reconfirm="${uid}">登记本人重新同意</button>` : '<span class="muted">请勿联系</span>';
  } else if (x.linked_participant_id) {
    action = `<button class="btn small" data-candidate-subject="${esc(x.linked_participant_id)}">查看被试</button>`;
  } else if (state==='ready') {
    action = `<button class="btn small" data-promote="${uid}">赋号预约</button>`;
  } else if (state!=='history') {
    action = `<button class="btn small" data-contact="${uid}">记录联系</button>`;
  }
  return `<tr>
    <td><button class="intake-name" data-profile="${uid}" aria-label="查看 ${title} 的候选资料">${title}<span aria-hidden="true">›</span></button>
      <small>${esc(phone || x.source || '来源未填')}</small></td>
    <td><span>${esc(info || '资料待补充')}</span><small>${esc(x.exposure_mechanism || '受光分层待核对')}</small></td>
    <td><span>${esc(restricted?'不参与招募':x.willingness||'意愿待核对')}</span>
      ${review ? `<small class="intake-warn">核对${esc(x.review_items.join('、'))}</small>` :
        `<small>${esc([x.availability,x.phone_os].filter(Boolean).join(' · '))}</small>`}</td>
    <td><span class="intake-step" data-step="${state}">${state==='history'?'历史 · ':''}${esc(progress)}</span>
      <small>${esc(note)}</small></td><td>${action}</td>
  </tr>`;
}

function openCandidateProfile(uid) {
  const x = candidateCache.find(row=>row.candidate_uid===uid);
  if (!x) return;
  const restricted = candidateRestricted(x);
  const group = (title, fields) => {
    const visible = fields.filter(([,value])=>value);
    if (!visible.length) return '';
    return `<h3>${title}</h3><dl>${visible.map(([label,value])=>
      `<div><dt>${label}</dt><dd>${esc(value)}</dd></div>`).join('')}</dl>`;
  };
  const key = esc(uid);
  $('candidateProfileTitle').textContent = candidateTitle(x);
  $('candidateFacts').innerHTML = `
    ${restricted ? '<p class="intake-warn">仅参考调查，请勿联系或赋号。</p>' :
      `<div class="row">
        <button class="btn small" data-edit-candidate="${key}">编辑资料</button>
        <button class="btn small" data-contact="${key}">记录联系</button>
        ${x.in_latest_snapshot&&!x.linked_participant_id?`<button class="btn small primary" data-promote="${key}">赋号预约</button>`:''}
      </div>`}
    ${!restricted && !x.linked_participant_id && x.review_items?.length ?
      `<p class="intake-warn">赋号前请核对${esc(x.review_items.join('、'))}。</p>`:''}
    ${restricted?'':group('联系与安排',[
      ['手机',x.phone],['微信',x.wechat],['联系结果',contactLabels[x.contact_outcome]],
      ['最近联系',x.last_contacted_at_utc&&fmtTime(x.last_contacted_at_utc)],['下次跟进',x.contact_next_action],
      ['可参与时间',x.availability],['手机系统',x.phone_os],['设备领取',x.pickup_method],
      ['参与意愿',x.willingness],['备注',x.notes]
    ])}
    ${group('招募记录',[
      ['来源',x.imported ? `S0 / ${x.s0_source_id}` : x.source],['原表序号',x.source_seq],
      ['候选编号',uid],['已关联被试',x.linked_participant_id],['名单',x.in_latest_snapshot?'当前':'历史']
    ])}
    ${group('个人情况',[
      ['性别',x.sex],['年龄',x.age_group],['学历',x.education],['身份',x.identity_type],
      ['常住北京',x.beijing_based],['自评健康',x.health_rating],['作息',x.work_schedule],
      ['偏好作息',x.chronotype],['活动方式',x.activity_mode]
    ])}
    ${group('受光与通勤',[
      ['受光分层',x.exposure_mechanism],['固定位置比例',x.fixed_position_ratio],
      ['室内日光',x.indoor_daylight],['照明依赖',x.artificial_light_reliance],
      ['户外时间',x.outdoor_time],['屏幕时间',x.screen_time_ratio],
      ['工作或学习区',x.work_district],['居住区',x.home_district],
      ['通勤方式',x.commute_mode],['通勤时长',x.commute_duration]
    ])}`;
  $('candidateProfile').showModal();
}

function renderCandidateRows(preservePage = false) {
  const q = $('candidateSearch').value.trim().toLowerCase(), status = $('candidateStatus').value;
  const filters = [...document.querySelectorAll('[data-candidate-filter]')].filter(el=>el.value);
  const rows = candidateCache.filter(x => {
    const state = candidateGroup(x);
    if (status === 'needs_action') {
      if (!['uncontacted','follow','ready'].includes(state)) return false;
    } else if (status !== 'all' && status !== state) return false;
    if (q && !Object.values(x).join(' ').toLowerCase().includes(q)) return false;
    return filters.every(select => x[select.dataset.candidateFilter] === select.value);
  });
  const pages = Math.max(1,Math.ceil(rows.length / candidatePageSize));
  candidatePage = preservePage === true ? Math.max(0,Math.min(candidatePage,pages-1)) : 0;
  $('candidateCount').textContent = `匹配 ${rows.length} / 共 ${candidateCache.length} 人`;
  $('toggleCandidateFilters').textContent = filters.length ? `更多筛选 · ${filters.length}` : '更多筛选';
  $('resetCandidateFilters').hidden = !(q || filters.length || status!=='needs_action');
  $('candidateEmpty').hidden = rows.length>0;
  $('candidateEmpty').textContent = !candidateCache.length?'暂无候选人':
    !q && !filters.length && status==='needs_action'?'暂无待跟进的候选人':'暂无匹配候选人';
  $('candidatePagination').style.display = pages > 1 ? 'flex' : 'none';
  $('candidatePrevious').disabled = candidatePage === 0;
  $('candidateNext').disabled = candidatePage === pages - 1;
  $('candidatePageLabel').textContent = `第 ${candidatePage+1} / ${pages} 页`;
  const first = candidatePage * candidatePageSize;
  $('candidateRows').innerHTML = rows.slice(first,first+candidatePageSize).map(candidateRow).join('');
}

function updateCandidateCounts(rows) {
  const counts={all:rows.length};
  for (const row of rows) {
    const group = candidateGroup(row);
    counts[group] = (counts[group]||0)+1;
  }
  counts.needs_action = (counts.uncontacted||0)+(counts.follow||0)+(counts.ready||0);
  for (const option of $('candidateStatus').options) {
    option.dataset.label ||= option.text;
    option.text = `${option.dataset.label} (${counts[option.value]||0})`;
  }
  $('recruitBrief').innerHTML = `未联系 <b>${counts.uncontacted||0}</b>待回访及未接 <b>${counts.follow||0}</b>待赋号 <b>${counts.ready||0}</b>已赋号 <b>${counts.linked||0}</b>`;
}

async function renderCandidates() {
  initCandidatePanel();
  const id = ++candidateRequest;
  const rows = await api('/api/v1/web/candidates');
  if (id !== candidateRequest) return;
  candidateCache = rows;
  updateCandidateCounts(rows);
  const sources = [...new Set(rows.filter(x=>x.imported).map(x=>x.s0_source_id).filter(Boolean))];
  $('s0Sources').innerHTML = sources.map(x=>`<option value="${esc(x)}"></option>`).join('');
  populateCandidateFilters();
  renderCandidateRows(true);
  if ($('recruitment').open) await loadRecruitment();
}

function candidateTitle(item) {
  return (!candidateRestricted(item) && item.name) || item.linked_participant_id ||
    (item.source_seq ? `${item.s0_source_id || 'S0'} #${item.source_seq}` : item.candidate_uid);
}

async function reconfirmCandidate(button) {
  const item = candidateCache.find(x=>x.candidate_uid===button.dataset.reconfirm);
  if (!item?.can_reconfirm || button.disabled) return;
  if (!confirm(`候选人 ${candidateTitle(item)} 曾拒绝参加。请确认已核对身份，且本人主动重新同意参加设备实验。登记后将恢复联系方式和赋号操作。`)) return;
  button.disabled = true;
  try {
    await api(`/api/v1/web/candidates/${encodeURIComponent(item.candidate_uid)}/contact`, {
      method:'POST', body:JSON.stringify({outcome:'reconfirmed', contact_revision:item.contact_revision})
    });
    toast('已登记本人重新同意，请在需要行动列表核对后赋号');
    await renderCandidates();
  } finally { button.disabled = false; }
}

function recordCandidateContact(uid) {
  const item = candidateCache.find(row => row.candidate_uid===uid);
  if (!item || candidateRestricted(item)) return;
  contactTarget = item;
  $('candidateContactTitle').textContent = `记录联系 · ${candidateTitle(item)}`;
  $('candidateOutcome').value = 'follow_up';
  $('candidateFollowup').value = '';
  $('previousContact').textContent = [contactLabels[item.contact_outcome],item.contact_next_action,fmtTime(item.last_contacted_at_utc)].filter(Boolean).join(' · ');
  $('candidateContactError').textContent = '';
  $('candidateContactDialog').showModal();
}

async function saveCandidateContact() {
  const target = contactTarget, dialog = $('candidateContactDialog');
  if (!target || $('candidateContactSave').disabled) return;
  const body = {outcome:$('candidateOutcome').value, next_action:$('candidateFollowup').value.trim(), contact_revision:target.contact_revision};
  $('candidateContactSave').disabled = true;
  try {
    await api(`/api/v1/web/candidates/${encodeURIComponent(target.candidate_uid)}/contact`,{method:'POST',body:JSON.stringify(body)});
    if (target===contactTarget) dialog.close();
    toast('已记录联系结果');
    await renderCandidates();
  } catch (e) {
    if (target===contactTarget && dialog.open) $('candidateContactError').textContent = e.message;
    else toast(e.message,'error');
  } finally { $('candidateContactSave').disabled = false; }
}

function openPromote(uid) {
  const item = candidateCache.find(x=>x.candidate_uid===uid);
  if (!item || candidateRestricted(item) || !item.in_latest_snapshot || item.linked_participant_id) return;
  selectedCandidate = uid;
  $('promoteDialogError').textContent = '';
  $('promoteDialog').recordTime = item.updated_at_utc;
  $('promoteDialog').contactRevision = item.contact_revision;
  $('pId').value = '';
  setReservationDates('p',me.date_local);
  $('pRa').placeholder = me.username||'';
  $('pRa').value = me.username||'';
  const hint = item.review_items?.length ? ' · 请先核对' + item.review_items.join('、') : '';
  $('promoteReview').textContent = `${candidateTitle(item)}${hint}`;
  $('promoteDialog').showModal();
}

async function promote() {
  const uid = selectedCandidate;
  if ($('promoteSubmit').disabled) return;
  const id = $('pId').value.trim();
  if (id && !/^\d{3}$/.test(id)) {
    $('promoteDialogError').textContent = '请填写三位数字的被试编号，例如 006。';
    $('pId').focus();
    return;
  }
  $('promoteDialogError').textContent = '';
  const body = {
    ...(id ? {participant_id:id} : {auto_id:true}),
    expected_updated_at_utc:$('promoteDialog').recordTime, contact_revision:$('promoteDialog').contactRevision,
    expected_start:$('pStart').value,expected_end:$('pEnd').value,assigned_ra:$('pRa').value.trim() || me.username
  };
  $('promoteSubmit').disabled = true;
  try {
    const result = await api(`/api/v1/web/candidates/${encodeURIComponent(uid)}/promote`,{method:'POST',body:JSON.stringify(body)});
    if (selectedCandidate===uid) $('promoteDialog').close();
    toast(`被试 ${result.participant_id || id} · 已创建预约`);
    await renderCandidates();
  } catch (e) {
    if (selectedCandidate===uid && $('promoteDialog').open) $('promoteDialogError').textContent = e.message;
    else toast(e.message,'error');
  } finally { $('promoteSubmit').disabled = false; }
}


function bytesToBase64(buffer) {
  const bytes = new Uint8Array(buffer);
  let binary = '';
  for (let i=0;i<bytes.length;i+=0x8000) binary += String.fromCharCode(...bytes.subarray(i,i+0x8000));
  return btoa(binary);
}

async function importS0() {
  const file = $('s0File').files[0];
  if (!file) { $('s0Result').textContent = '请选择问卷星 CSV 或 XLSX 文件。'; return; }
  $('s0Result').textContent = '正在导入，请稍候…';
  $('importS0Btn').disabled = true;
  try {
    const body = {source_id:$('s0SourceId').value.trim(),filename:file.name,content_b64:bytesToBase64(await file.arrayBuffer())};
    const result = await api('/api/v1/web/candidates/import-s0',{method:'POST',body:JSON.stringify(body)});
    $('s0Result').textContent = `原始 ${result.total} 行 · 已处理 ${result.imported} 行 · 去重人数见招募进度${result.duplicate?' · 已导入过':''}`;
    toast(result.duplicate?'该文件已导入过，未重复写入':'S0 候选池导入完成');
    await renderCandidates();
  } catch (e) {
    $('s0Result').textContent = e.message;
    if (!$('s0Dialog').open) toast(e.message,'error');
  } finally { $('importS0Btn').disabled = false; }
}

const candidateFields = {
  name:'Name',phone:'Phone',wechat:'Wechat',source:'Source',sex:'Sex',age_group:'Age',
  identity_type:'Identity',phone_os:'Os',notes:'Notes'
};
const candidateEditFields = {...candidateFields,work_district:'Work',home_district:'Home',availability:'Avail'};
function readCandidateFields(prefix, fields) {
  return Object.fromEntries(Object.entries(fields).map(([key,ending])=>[key,$(prefix+ending).value]));
}

async function addCandidate() {
  const body = readCandidateFields('c',candidateFields);
  if (![body.name,body.phone,body.wechat].some(v=>v.trim())) {
    $('candidateCreateError').textContent = '请至少填写姓名、手机号或微信中的一项。';
    return;
  }
  $('candidateCreateError').textContent = '';
  $('addCandidateBtn').disabled = true;
  try {
    await api('/api/v1/web/candidates',{method:'POST',body:JSON.stringify(body)});
    for (const [key,suffix] of Object.entries(candidateFields)) {
      const field = $('c'+suffix);
      if (field.value===body[key]) field.value='';
    }
    $('candidateCreateDialog').querySelector('details').open = false;
    $('candidateCreateDialog').close();
    toast('已加入候选池');
    candidatePage = 0;
    await renderCandidates();
  } catch (e) {
    if ($('candidateCreateDialog').open) $('candidateCreateError').textContent = e.message;
    else toast(e.message,'error');
  } finally { $('addCandidateBtn').disabled = false; }
}

function openCandidateEdit(uid) {
  const item = candidateCache.find(row=>row.candidate_uid===uid);
  if (!item || candidateRestricted(item)) return;
  selectedEditCandidate = uid;
  $('candidateEditDialogError').textContent = '';
  $('candidateEditDialog').querySelector('details').open = false;
  for (const [key,suffix] of Object.entries(candidateEditFields)) {
    const id = 'e'+suffix;
    if ($(id).tagName==='SELECT') selectValue(id,item[key]);
    else $(id).value=item[key]||'';
  }
  $('eSource').parentElement.hidden = $('eSource').disabled = !!item.imported;
  $('candidateEditDialog').recordTime = item.updated_at_utc;
  $('candidateEditDialog').showModal();
}

async function saveCandidateEdit() {
  const uid = selectedEditCandidate;
  const body = readCandidateFields('e',candidateEditFields);
  if ($('eSource').disabled) delete body.source;
  body.expected_updated_at_utc = $('candidateEditDialog').recordTime;
  $('candidateEditSubmit').disabled=true;
  try {
    await api(`/api/v1/web/candidates/${encodeURIComponent(uid)}`,{method:'PUT',body:JSON.stringify(body)});
    if (selectedEditCandidate===uid) $('candidateEditDialog').close();
    toast('候选信息已更新');
    await renderCandidates();
  } catch (e) {
    if (selectedEditCandidate===uid && $('candidateEditDialog').open) $('candidateEditDialogError').textContent = e.message;
    else toast(e.message,'error');
  } finally { $('candidateEditSubmit').disabled=false; }
}

function recruitmentCoverage(data) {
  const a = data.enrolled, b = data.completed;
  const count = (row,key) => row[key] || 0;
  const cell = (row,key,percent) => {
    const n = count(row,key);
    return n + (percent && row.total ? ` · ${(100*n/row.total).toFixed(1)}%` : '');
  };
  const quotas = [
    ['total','总人数','300'],['spring','春 · 3–5 月','65–85'],['summer','夏 · 6–8 月','65–85'],
    ['autumn','秋 · 9–11 月','65–85'],['winter','冬 · 12–2 月','65–85'],['season_unknown','启动月份未知','—'],
    ['age35','≥35 岁','≥90'],['age35_unknown','无法判断是否 ≥35 岁','—'],
    ['age45','≥45 岁','≥30'],['age45_unknown','无法判断是否 ≥45 岁','—'],
    ['office','一般室内工作者','≥65%',true],['research','高校或科研','≤25%',true],
    ['student','本科生及课程型学生','≤15%',true],['identity_unknown','身份待归类','—',true],
    ['fixed_access','固定位置 × 日光可达'],['fixed_limited','固定位置 × 日光受限'],
    ['mobile_access','非固定位置 × 日光可达'],['mobile_limited','非固定位置 × 日光受限'],
    ['joint_unknown','无固定位置或联合分层未知']
  ];
  return `<details style="margin-top:10px"><summary style="cursor:pointer">样本覆盖 · 运行及结题 ${a.total||0} 人，已结题 ${b.total||0} 人</summary>
    <div class="table-wrap"><table style="min-width:470px"><thead><tr><th>项目</th><th>运行及结题</th><th>其中已结题</th><th>全研究目标</th></tr></thead>
      <tbody>${quotas.map(([key,label,target='—',percent=false])=>`<tr><td>${label}</td><td>${cell(a,key,percent)}</td><td>${cell(b,key,percent)}</td><td>${target}</td></tr>`).join('')}</tbody>
    </table></div>
  </details>`;
}

function reportTracker(reports, selected) {
  if (!reports.length) return;
  const active = reports.find(r=>r.id===selected);
  const labels = {unknown:'未登记',requested:'希望获取',declined:'无需报告',delivered:'已交付'};
  $('reportSelect').replaceChildren(new Option('选择被试',''), ...reports.map(r=>new Option(`${r.id} · ${labels[r.status]}${r.from_s2?'（S2）':''}`,r.id)));
  if (active) $('reportSelect').value = active.id;
  function setOptions() {
    const item = reports.find(r=>r.id===$('reportSelect').value);
    $('reportChoice').replaceChildren(...Object.entries(labels).map(([key,title])=>new Option(title,key)));
    $('reportChoice').value = item?.status || 'unknown';
    $('reportChoice').disabled = !item;
    $('reportChoice').querySelector('[value=delivered]').disabled = !item?.completed;
    $('reportSave').disabled = true;
    $('reportChoice').onchange = () => { $('reportSave').disabled = !item || item.status===$('reportChoice').value; };
  }
  $('reportSelect').onchange = setOptions;
  setOptions();
  $('reportSave').onclick = async () => {
    const item = reports.find(r=>r.id===$('reportSelect').value);
    if (!item) return;
    const status = $('reportChoice').value;
    const controls = ['reportSelect','reportChoice','reportSave'].map($);
    controls.forEach(el=>el.disabled=true);
    try {
      await api(`/api/v1/web/recruitment/reports/${encodeURIComponent(item.id)}`, {
        method:'POST', body:JSON.stringify({revision:item.revision,expected_status:item.status,status})
      });
      toast(`${item.id} 报告状态已登记`);
      await loadRecruitment();
    } catch(e) {
      toast(e.message,'error');
      if (e.status === 409) await loadRecruitment();
      else controls.forEach(el=>el.disabled=false);
    }
  };
}

async function loadRecruitment() {
  const token = ++recruitmentRequest;
  const select = $('recruitSource'), source = select.value;
  const results = $('recruitResults');
  const selected = $('reportSelect')?.value, wasOpen = results.querySelector('details')?.open;
  results.textContent = '统计中…';
  try {
    const data = await api('/api/v1/web/recruitment?'+new URLSearchParams({source}));
    if (token!==recruitmentRequest) return;
    select.replaceChildren(new Option('全部来源',''),...data.sources.map(v=>new Option(v,v)));
    if (source && !data.sources.includes(source)) select.add(new Option(source+'（暂无记录）',source));
    select.value = source;
    select.hidden = !source && data.sources.length < 2;
    const n = data.totals;
    const rate = (value,total) => total ? `${value||0} / ${total}（${((value||0)*100/total).toFixed(1)}%）` : '—';
    const metrics = [
      ['snapshot','当前 S0 去重'],['reference','仅参考调查'],['contactable','未赋号有联系方式'],['willing','明确愿意'],
      ['assigned','累计赋号'],['waiting','预约待启动'],['checked','已确认手机预检'],['started','实际启动'],
      ['withdrawn','已退出'],['completed','已结题'],['returned','设备已归还']
    ];
    results.innerHTML = `<div class="intake-totals">${metrics.map(([k,v])=>`<span>${v}<b>${n[k]||0}</b></span>`).join('')}</div>
      <div class="row">
        <strong>赋号后启动 ${rate(n.started,n.assigned)}</strong>
        <span>启动后结题 ${rate(n.completed,n.started)}</span>
        <span>结题报告交付率 ${rate(n.delivered,n.requested)}</span>
      </div>
      ${data.conflicts?`<p role="alert">全库有 ${data.conflicts} 个候选关联冲突，暂不计入，需核对原始记录。</p>`:''}
      ${data.reports.length?`<div class="row">
        <strong>个人报告</strong>
        <select id="reportSelect" aria-label="选择报告被试"></select>
        <select id="reportChoice" aria-label="报告意向或交付状态"></select>
        <button id="reportSave" class="btn small">登记状态</button>
      </div>`:''}
      ${recruitmentCoverage(data)}`;
    reportTracker(data.reports,selected);
    if (wasOpen) results.querySelector('details').open = true;
  } catch(e) {
    if (token===recruitmentRequest) results.textContent = `统计读取失败，请刷新。${e.message}`;
  }
}
