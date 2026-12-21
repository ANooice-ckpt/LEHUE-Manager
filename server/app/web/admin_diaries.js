// Keep participant activity out of the dashboard and fetch one person only on request.
const activityNames = {
  home:'在家', work:'室内工作或学习', indoor:'其他室内活动', vehicle:'乘车',
  walk:'户外步行或骑行', outdoor:'其他户外活动', unknown:'记不清', unreported:'未填',
};

function activityTime(minutes) {
  const pad = n => String(n).padStart(2, '0');
  return (minutes >= 1440 ? '次日 ' : '') + pad(Math.floor(minutes / 60) % 24) + ':' + pad(minutes % 60);
}

function renderActivityDiary(entry) {
  const source = entry.template_date ? '沿用并核对 ' + entry.template_date : '直接填写';
  const mode = entry.mode === 'morning' ? '次晨补填' : '睡前填写';
  const day = entry.is_workday ? '工作日' : '非工作日';
  const submitted = new Date(entry.submitted_at_utc).toLocaleString('zh-CN', {
    timeZone:entry.study_timezone, hour12:false,
  });
  const segments = entry.segments.map(s =>
    `<tr><td>${activityTime(s.start)} – ${activityTime(s.end)}</td><td>${esc(activityNames[s.activity])}</td></tr>`
  ).join('');
  const extra = entry.short_outings.map(s =>
    activityTime(s.hour * 60) + ' 起的一小时内约 ' + s.minutes + ' 分钟'
  ).join('、') || ({none:'没有',unknown:'记不清',unreported:'未填'}[entry.outings_status] || '未填');
  const status = {none:'全天没有',reported:'有时段记录',unknown:'记不清',unreported:'未报告'};
  const describe = key => status[entry[key]] || '未报告';
  const noOutdoor = entry.outdoor_status === 'none';
  const rows = entry.hours.map(h => {
    const parts = Object.entries(activityNames).filter(([k]) => h[k] > 0)
      .map(([k,label]) => label + ' ' + h[k] + ' 分钟');
    if (h.short_outdoor) parts.push('其中短时户外 ' + h.short_outdoor + ' 分钟');
    return `<tr><td>${activityTime(h.hour * 60)}</td><td>${esc(parts.join(' · '))}</td></tr>`;
  }).join('');
  $('activityDiaryBody').innerHTML = `
    <div><strong>${mode} · ${day}</strong> · ${esc(source)}
      <div class="muted">提交于 ${esc(submitted)}（${esc(entry.study_timezone)}） · ${esc(entry.version)}</div>
    </div>
    <div>户外 · ${describe('outdoor_status')}　乘车 · ${describe('vehicle_status')}</div>
    ${segments ? `<div class="table-wrap"><table><thead><tr><th>原始时段</th><th>活动</th></tr></thead>
       <tbody>${segments}</tbody></table></div>` : '<div class="muted">未填写连续时段</div>'}
    <div>${noOutdoor ? '当天确认没有户外活动' : '额外短时户外 · ' + esc(extra)}</div>
    <details><summary>查看逐小时结果</summary>
      <p class="muted">每行从所示整点开始。短时户外已计入该小时的户外活动。空白时段保留为未填。</p>
      <div class="table-wrap"><table><thead><tr><th>起始时间</th><th>活动时长</th></tr></thead>
        <tbody>${rows}</tbody></table></div>
    </details>`;
}

let activityRequest = 0;
async function openActivityDiaries(pid, day = "") {
  const request = ++activityRequest;
  const dialog = $('activityDiaryDialog'), select = $('activityDiaryDate'), body = $('activityDiaryBody');
  $('activityDiaryTitle').textContent = `被试 ${pid} · 活动日记`;
  $('activityDiarySelector').classList.add('hidden');
  body.textContent = '正在读取活动日记…';
  if (!dialog.open) dialog.showModal();
  try {
    const records = await api('/api/v1/web/subjects/' + encodeURIComponent(pid) + '/activity-diaries');
    if (request !== activityRequest) return;
    if (!records.length) {
      body.textContent = '暂无已提交的活动日记。';
      return;
    }
    select.replaceChildren(...records.map((d,i) => new Option(d.date_local + ' · Day ' + d.study_day, String(i))));
    select.onchange = () => renderActivityDiary(records[Number(select.value)]);
    $('activityDiarySelector').classList.remove('hidden');
    select.selectedIndex = Math.max(0,records.findIndex(x=>x.date_local===day));
    renderActivityDiary(records[select.selectedIndex]);
  } catch (error) {
    if (request === activityRequest) body.textContent = '读取失败，请重试。' + error.message;
  }
}

$('activityDiaryDialog').addEventListener('close', () => {
  if ($('activityDiaryDialog').open) return;
  ++activityRequest;
  $('activityDiaryDate').onchange = null;
  $('activityDiaryDate').replaceChildren();
  $('activityDiaryBody').replaceChildren();
});
