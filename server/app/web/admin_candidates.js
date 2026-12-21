const contactLabels = {uncontacted:'未联系', no_answer:'未接', follow_up:'待回访', declined:'拒绝', scheduled:'已预约'};
const candidatePageSize = 50;
let candidatePage = 0, candidateRequest = 0, contactTarget = null, recruitmentRequest = 0;

function initCandidatePanel() {
  if ($('recruitment')) return;
  $('tab-candidates').insertAdjacentHTML('afterbegin', `
    <details class="card" id="recruitment">
      <summary style="cursor:pointer"><strong>招募进度与样本覆盖</strong>　<span class="muted">按来源、批次核对转化及个人报告交付</span></summary>
      <div class="row" style="margin:12px 0">
        <select aria-label="统计来源" id="recruitSource" style="max-width:100%"><option value="">全部来源</option></select>
        <select aria-label="统计批次" id="recruitBatch" style="max-width:100%"><option value="">全部批次</option></select>
        <button class="btn small" id="recruitReload">刷新统计</button>
      </div>
      <div id="recruitResults" aria-live="polite"></div>
    </details>`);
  $('recruitment').addEventListener('toggle', () => {
    if ($('recruitment').open) loadRecruitment();
    else recruitmentRequest++;
  });
  for (const id of ['recruitSource','recruitBatch']) $(id).addEventListener('change', loadRecruitment);
  $('recruitReload').addEventListener('click', loadRecruitment);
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
    if (button?.dataset.editCandidate) openCandidateEdit(button.dataset.editCandidate);
  });
  $('pStart').addEventListener('change', () => {
    if ($('pStart').value) $('pEnd').value = addLocalDays($('pStart').value, 13);
  });
  $('promoteDialog').querySelector('h2').insertAdjacentHTML('afterend','<p id="promoteReview" class="muted"></p>');
  document.body.insertAdjacentHTML('beforeend', `
    <dialog id="candidateContactDialog">
      <div class="dialog-body">
        <h2 id="candidateContactTitle">记录联系</h2>
        <p id="previousContact" class="muted"></p>
        <div class="dialog-grid">
          <label class="full">联系结果<select id="candidateOutcome">
            ${Object.entries(contactLabels).map(([k,v])=>`<option value="${k}">${v}</option>`).join('')}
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
    const values = [...new Set(candidateCache.map(x => x[field]).filter(Boolean))].sort();
    select.replaceChildren(new Option(select.dataset.label, ''), ...values.map(v => new Option(v,v)));
    select.value = values.includes(current) ? current : '';
  });
}

function candidateRow(x) {
  const uid = esc(x.candidate_uid);
  const note = x.underage ? '未满 18 岁' : x.review_items?.length ? '待核对 · ' + x.review_items.join('、') : '';
  return `<tr>
    <td><div class="candidate-cell">
      <strong>${esc(x.name||'—')}</strong><span>${esc(x.phone)}</span>
      <span class="muted">${esc(x.wechat)} · ${esc(x.source)}${x.source_seq?` #${esc(x.source_seq)} · 来源 ${esc(x.s0_source_id||'default')}`:''}</span>
    </div></td>
    <td><div class="candidate-cell">
      <span>${esc([x.sex,x.age_group,x.education].filter(Boolean).join(' · ')||'—')}</span>
      <span class="muted">${esc([x.beijing_based,x.identity_type,x.health_rating].filter(Boolean).join(' · '))}</span>
    </div></td>
    <td><div class="candidate-cell">
      <span>${esc(x.work_schedule||'—')}</span>
      <span class="muted">${esc([x.chronotype,x.activity_mode].filter(Boolean).join(' · '))}</span>
    </div></td>
    <td><div class="candidate-cell">
      <strong>${esc(x.exposure_mechanism||(x.fixed_position_ratio?'联合分层未定／不适用':'待派生'))}</strong>
      <span class="muted">固定 ${esc(x.fixed_position_ratio||'—')} · 日光 ${esc(x.indoor_daylight||'—')}</span>
      <span class="muted">户外 ${esc(x.outdoor_time||'—')} · 屏幕 ${esc(x.screen_time_ratio||'—')}</span>
    </div></td>
    <td><div class="candidate-cell">
      <span>${esc(x.work_district||'—')} / ${esc(x.home_district||'—')}</span>
      <span class="muted">${esc([x.commute_mode,x.commute_duration].filter(Boolean).join(' · '))}</span>
    </div></td>
    <td><div class="candidate-cell">
      <span>${esc(x.willingness||'—')} · ${esc(x.phone_os||'—')}</span>
      <span class="muted">${esc(x.availability||'')}</span>
      <span class="muted">${esc(x.pickup_method||'')}</span>
      ${note?`<span class="warning">${esc(note)}</span>`:''}
    </div></td>
    <td>${esc(x.linked_participant_id||'—')}${!x.in_latest_snapshot?'<br><span class="muted">历史</span>':''}</td>
    <td>${x.reference_only?'<span class="muted">仅参考调查 · 不联系</span>':`
      <div class="subject-actions">
        <div class="muted">${esc(contactLabels[x.contact_outcome]||'未联系')} ${esc(x.contact_next_action||'')}</div>
        <button class="btn small" data-edit-candidate="${uid}">编辑</button>
        ${!x.linked_participant_id && x.in_latest_snapshot && !x.underage?`<button class="btn small" data-promote="${uid}">赋 ID</button>`:''}
        <button class="btn small" data-contact="${uid}">记录联系</button>
      </div>`}</td>
  </tr>`;
}

function renderCandidateRows(preservePage = false) {
  const q = $('candidateSearch').value.trim().toLowerCase(), status = $('candidateStatus').value;
  const filters = [...document.querySelectorAll('[data-candidate-filter]')].filter(el=>el.value);
  const rows = candidateCache.filter(x => {
    const state = !x.in_latest_snapshot ? 'history' : x.linked_participant_id ? 'linked' : x.reference_only ? 'reference' : 'available';
    if (status === 'needs_action') {
      if (state !== 'available' || x.contact_outcome === 'declined') return false;
    } else if (status !== 'all' && status !== state) return false;
    if (q && !Object.values(x).join(' ').toLowerCase().includes(q)) return false;
    return filters.every(select => x[select.dataset.candidateFilter] === select.value);
  });
  const pages = Math.max(1,Math.ceil(rows.length / candidatePageSize));
  candidatePage = preservePage === true ? Math.max(0,Math.min(candidatePage,pages-1)) : 0;
  $('candidateCount').textContent = `匹配 ${rows.length} / 共 ${candidateCache.length} 人`;
  $('candidatePagination').style.display = pages > 1 ? 'flex' : 'none';
  $('candidatePrevious').disabled = candidatePage === 0;
  $('candidateNext').disabled = candidatePage === pages - 1;
  $('candidatePageLabel').textContent = `第 ${candidatePage+1} / ${pages} 页`;
  const first = candidatePage * candidatePageSize;
  $('candidateRows').innerHTML = rows.slice(first,first+candidatePageSize).map(candidateRow).join('');
}

async function renderCandidates() {
  initCandidatePanel();
  const id = ++candidateRequest;
  const rows = await api('/api/v1/web/candidates');
  if (id !== candidateRequest) return;
  candidateCache = rows;
  const sources = [...new Set(rows.map(x=>x.s0_source_id).filter(Boolean))];
  $('s0Sources').innerHTML = sources.map(x=>`<option value="${esc(x)}"></option>`).join('');
  populateCandidateFilters();
  renderCandidateRows(true);
  if ($('recruitment').open) await loadRecruitment();
}

function candidateTitle(item) {
  return item.name || item.linked_participant_id || (item.source_seq ? `${item.s0_source_id} #${item.source_seq}` : item.candidate_uid);
}

function recordCandidateContact(uid) {
  const item = candidateCache.find(row => row.candidate_uid===uid);
  if (!item || item.reference_only) return;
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
  if (!item || item.reference_only || !item.in_latest_snapshot || item.linked_participant_id) return;
  selectedCandidate = uid;
  $('promoteDialog').recordTime = item.updated_at_utc;
  $('pId').value = '';
  $('pStart').value = me.date_local;
  $('pEnd').value = addLocalDays(me.date_local,13);
  $('pRa').value = me.username||'';
  const hint = item.review_items?.length ? '请先核对' + item.review_items.join('、') : '设备包在准备发放时选择';
  $('promoteReview').textContent = `${candidateTitle(item)} · ${hint}`;
  $('promoteDialog').showModal();
}

async function promote() {
  const uid = selectedCandidate;
  if ($('promoteSubmit').disabled) return;
  const body = {participant_id:$('pId').value,batch_id:$('pBatch').value,expected_updated_at_utc:$('promoteDialog').recordTime,expected_start:$('pStart').value,
                expected_end:$('pEnd').value,assigned_ra:$('pRa').value};
  $('promoteSubmit').disabled = true;
  try {
    await api(`/api/v1/web/candidates/${encodeURIComponent(uid)}/promote`,{method:'POST',body:JSON.stringify(body)});
    if (selectedCandidate===uid) $('promoteDialog').close();
    toast('已创建预约');
    await renderCandidates();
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
  if (!file) return toast('请选择问卷星 CSV/XLSX');
  $('importS0Btn').disabled = true;
  try {
    const body = {source_id:$('s0SourceId').value.trim(),filename:file.name,content_b64:bytesToBase64(await file.arrayBuffer())};
    const result = await api('/api/v1/web/candidates/import-s0',{method:'POST',body:JSON.stringify(body)});
    $('s0Result').textContent = `原始 ${result.total} 行 · 已处理 ${result.imported} 行 · 去重人数见招募进度${result.duplicate?' · 已导入过':''}`;
    toast(result.duplicate?'该文件已导入过，未重复写入':'S0 候选池导入完成');
    await renderCandidates();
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
  if (![body.name,body.phone,body.wechat].some(v=>v.trim())) return toast('至少填写姓名或一种联系方式');
  $('addCandidateBtn').disabled = true;
  try {
    await api('/api/v1/web/candidates',{method:'POST',body:JSON.stringify(body)});
    for (const suffix of ['Name','Phone','Wechat','Notes']) {
      const field = $('c'+suffix);
      if (field.value===body[suffix.toLowerCase()]) field.value='';
    }
    toast('已加入候选池');
    candidatePage = 0;
    await renderCandidates();
  } finally { $('addCandidateBtn').disabled = false; }
}

function openCandidateEdit(uid) {
  const item = candidateCache.find(row=>row.candidate_uid===uid);
  if (!item || item.reference_only) return;
  selectedEditCandidate = uid;
  for (const [key,suffix] of Object.entries(candidateEditFields)) {
    const id = 'e'+suffix;
    if ($(id).tagName==='SELECT') selectValue(id,item[key]);
    else $(id).value=item[key]||'';
  }
  $('candidateEditDialog').recordTime = item.updated_at_utc;
  $('candidateEditDialog').showModal();
}

async function saveCandidateEdit() {
  const uid = selectedEditCandidate;
  const body = readCandidateFields('e',candidateEditFields);
  body.expected_updated_at_utc = $('candidateEditDialog').recordTime;
  $('candidateEditSubmit').disabled=true;
  try {
    await api(`/api/v1/web/candidates/${encodeURIComponent(uid)}`,{method:'PUT',body:JSON.stringify(body)});
    if (selectedEditCandidate===uid) $('candidateEditDialog').close();
    toast('候选信息已更新');
    await renderCandidates();
  } finally { $('candidateEditSubmit').disabled=false; }
}

function recruitmentCoverage(data, filterActive) {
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
    <p class="muted">${filterActive?'所选范围显示人数，目标仍对应全研究。':''}按正式启动月份分季。身份占比以本列总人数为分母，含待归类。仅明确的办公、科研和课程型身份计入对应组，其他保留待核对。已退出者不计入配额。</p>
    <div class="table-wrap"><table style="min-width:470px"><thead><tr><th>项目</th><th>运行及结题</th><th>其中已结题</th><th>全研究目标</th></tr></thead>
      <tbody>${quotas.map(([key,label,target='—',percent=false])=>`<tr><td>${label}</td><td>${cell(a,key,percent)}</td><td>${cell(b,key,percent)}</td><td>${target}</td></tr>`).join('')}</tbody>
    </table></div>
    <p class="muted">联合分层显示实际人数，未校准 S0 分布不用于判定达标。研究有效性需另行核对。</p>
  </details>`;
}

function reportTracker(reports, selected) {
  if (!reports.length) return;
  const active = reports.find(r=>r.id===selected);
  const labels = {unknown:'未登记',requested:'希望获取',declined:'无需报告',delivered:'已交付'};
  $('reportSelect').replaceChildren(new Option('选择被试',''), ...reports.map(r=>new Option(`${r.id} · ${labels[r.status]}`,r.id)));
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
        method:'POST', body:JSON.stringify({revision:item.revision,status})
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
  const source = $('recruitSource').value, batch = $('recruitBatch').value;
  const results = $('recruitResults');
  const selected = $('reportSelect')?.value, wasOpen = results.querySelector('details')?.open;
  results.textContent = '统计中…';
  try {
    const data = await api('/api/v1/web/recruitment?'+new URLSearchParams({source,batch}));
    if (token!==recruitmentRequest) return;
    for (const [id,values,label,current] of [['recruitSource',data.sources,'全部来源',source],['recruitBatch',data.batches,'全部批次',batch]]) {
      const select = $(id);
      select.replaceChildren(new Option(label,''),...values.map(v=>new Option(v,v)));
      if (current && !values.includes(current)) select.add(new Option(current+'（暂无记录）',current));
      select.value = current;
    }
    const n = data.totals;
    const rate = (value,total) => total ? `${value||0} / ${total}（${((value||0)*100/total).toFixed(1)}%）` : '—';
    const metrics = [
      ...(!batch ? [['snapshot','当前 S0 去重'],['reference','仅参考调查'],['contactable','未赋号有联系方式'],['willing','明确愿意']] : []),
      ['assigned','累计赋号'],['waiting','预约待启动'],['checked','已确认手机预检'],['started','实际启动'],
      ['withdrawn','已退出'],['completed','已结题'],['returned','设备已归还']
    ];
    results.innerHTML = `<div class="grid metrics">${metrics.map(([k,v])=>`<div class="metric"><div class="label">${v}</div><div class="value">${n[k]||0}</div></div>`).join('')}</div>
      <div class="row">
        <strong>赋号后启动 ${rate(n.started,n.assigned)}</strong>
        <span>启动后结题 ${rate(n.completed,n.started)}</span>
        <span>已结题且希望获取报告者中已交付 ${rate(n.delivered,n.requested)}</span>
      </div>
      <p class="muted">${batch?'所选批次仅包含已赋号人员。':'S0 按各来源最新累计表的候选记录去重。明确拒绝和未满 18 岁的未赋号者仅作参考。有联系方式仍须核对资格。'}累计赋号保留历史关联，实际启动包含启动后退出。各项独立统计。</p>
      ${data.conflicts?`<p role="alert">全库有 ${data.conflicts} 个候选关联冲突，暂不计入，需核对原始记录。</p>`:''}
      ${data.reports.length?`<div class="row">
        <strong>个人报告</strong>
        <select id="reportSelect" aria-label="选择报告被试"></select>
        <select id="reportChoice" aria-label="报告意向或交付状态"></select>
        <button id="reportSave" class="btn small">登记</button>
        <span class="muted">仅作记录，不发送报告。结题后可登记交付。</span>
      </div>`:''}
      ${recruitmentCoverage(data, Boolean(source||batch))}`;
    reportTracker(data.reports,selected);
    if (wasOpen) results.querySelector('details').open = true;
  } catch(e) {
    if (token===recruitmentRequest) results.textContent = `统计读取失败，请刷新。${e.message}`;
  }
}
