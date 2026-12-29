let csrf = '', me = null, activeTab = 'overview', selectedCandidate = '', selectedCredentialSubject = '', selectedTrackSubject = '', onboardingData = null;

let candidateCache = [], subjectCache = [], selectedEditCandidate = '';
const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

function toast(msg,kind='info'){const t=$('toast');t.textContent=msg;t.classList.toggle('error',kind==='error');t.classList.add('show');setTimeout(()=>t.classList.remove('show'),kind==='error'?7000:2400)}
window.addEventListener('unhandledrejection',event=>{event.preventDefault();const message=event.reason?.message||String(event.reason||'未知错误');toast(`操作失败：${message}`,'error')});
async function api(url, opts={}) {
  const headers = {...opts.headers};
  if (opts.body && !headers['Content-Type']) headers['Content-Type'] = 'application/json';
  if (opts.method && opts.method !== 'GET' && csrf) headers['X-CSRF-Token'] = csrf;
  const response = await fetch(url, {...opts,headers});
  let data = null;
  try { data = await response.json(); } catch {}
  if (!response.ok) {
    const detail = data?.detail;
    const message = typeof detail === 'string' ? detail : detail?.message || `HTTP ${response.status}`;
    throw Object.assign(new Error(message), {code:detail?.code, status:response.status});
  }
  return data;
}
function badge(v){const map={ready:['Ready','ok'],outbound:['配送中','info'],in_use:['使用中','warn'],returning:['待回收','warn'],returned:['已回收','info'],running:['运行中','ok'],scheduled:['已预约','info'],completed:['完成',''],withdrawn:['已退出','warn'],cancelled:['取消',''],canceled:['取消',''],available:['可用','ok'],repair:['暂不可用','warn'],disabled:['暂不可用','warn'],open:['待处理','danger'],connected:['已接入','ok'],manual:['人工链路','warn'],offline:['离线导入',''],pi:['PI','info'],ra:['RA',''],active:['启用','ok'],inactive:['禁用','danger'],ok:['完整','ok'],missing:['缺失','danger'],pending:['待完成','warn'],valid:['有效','ok'],needs_review:['待核对','warn'],insufficient:['样本不足','warn'],gps_insufficient:['覆盖不足','warn'],unreadable:['无法解析','danger']};const x=map[v]||[v||'—',''];return `<span class="badge ${x[1]}">${esc(x[0])}</span>`}
function fmtTime(s){if(!s)return '—';try{return new Date(s).toLocaleString('zh-CN',{hour12:false})}catch{return s}}
function addLocalDays(value,days){const [y,m,d]=value.split('-').map(Number),next=new Date(Date.UTC(y,m-1,d+days));return next.toISOString().slice(0,10)}
function planDays(start, end) {
  const days = (Date.parse(end) - Date.parse(start)) / 86400000 + 1;
  return Number.isInteger(days) && days > 0 ? days : 14;
}

// Moving an appointment keeps its inclusive length, even after a manual adjustment.
function setReservationDates(prefix, start, end) {
  const first = $(prefix + 'Start'), last = $(prefix + 'End');
  let duration = planDays(start, end);
  first.value = start || '';
  last.value = end || (start ? addLocalDays(start, duration - 1) : '');
  first.onchange = () => {
    if (!first.disabled) last.value = first.value ? addLocalDays(first.value, duration - 1) : '';
  };
  last.onchange = () => { duration = planDays(first.value, last.value); };
}

function gpsBadge(v){const map={live:['在线','ok'],backfilling:['补传中','info'],stale:['延迟','warn'],offline:['离线','danger'],never:['无数据',''],unknown:['未知','warn']};const x=map[v]||map.unknown;return `<span class="badge ${x[1]}">${x[0]}</span>`}

function showAuth(which){$('setupView').classList.toggle('hidden',which!=='setup');$('loginView').classList.toggle('hidden',which!=='login');$('appView').classList.add('hidden')}
function showTab(name){
  if(!me || (name==='system' && me.role!=='pi') || !$('tab-'+name))return;
  const review=['qc','incidents','uploads'].includes(name);
  activeTab=name;
  document.querySelectorAll('#tabs .tab').forEach(el=>{
    const selected=el.dataset.tab===(review?'qc':name);
    el.classList.toggle('active',selected);
    if(selected)el.setAttribute('aria-current','page');
    else el.removeAttribute('aria-current');
  });
  $('reviewNav').classList.toggle('hidden',!review);
  document.querySelectorAll('[data-review]').forEach(el=>el.setAttribute('aria-pressed',String(el.dataset.review===name)));
  document.querySelectorAll('.tabpage').forEach(el=>el.classList.toggle('hidden',el.id!=='tab-'+name));
  const label=document.querySelector(review?'[data-review="'+name+'"]':'#tabs [data-tab="'+name+'"]');
  document.title=(label?.textContent.trim()||'主试端')+' · LEHUE';
  window.scrollTo?.(0,0);
  return loadTab(name);
}
async function initialize(){try{const x=await api('/api/v1/web/me');csrf=x.csrf_token;me=x;return enterApp()}catch{}try{const s=await api('/api/v1/web/setup-status');if(!s.initialized){showAuth('setup');if(s.setup_cli_required)$('setupError').textContent='服务器尚未初始化，请在 ECS 上运行 scripts/server_setup.sh。'}else showAuth('login')}catch(e){showAuth('login');$('loginError').textContent=e.message}}
async function firstSetup(){const p=$('setupPassword').value,p2=$('setupPassword2').value;$('setupError').textContent='';if(p!==p2){$('setupError').textContent='两次密码不一致';return}try{const data=await api('/api/v1/web/setup',{method:'POST',body:JSON.stringify({display_name:$('setupDisplay').value,username:$('setupUser').value,password:p})});csrf=data.csrf_token;me=data.user;enterApp()}catch(e){$('setupError').textContent=e.message}}
async function login(){try{const data=await api('/api/v1/web/login',{method:'POST',body:JSON.stringify({username:$('loginUser').value,password:$('loginPassword').value})});csrf=data.csrf_token;me=data.user;enterApp()}catch(e){$('loginError').textContent=e.message}}
async function enterApp(){if(!me?.date_local){try{const x=await api('/api/v1/web/me');csrf=x.csrf_token;me=x}catch{return initialize()}}$('setupView').classList.add('hidden');$('loginView').classList.add('hidden');$('appView').classList.remove('hidden');$('demoFlag').hidden=!me.local_demo;$('who').textContent=`${me.display_name||me.username} · ${me.role.toUpperCase()}`;$('systemTab').classList.toggle('hidden',me.role!=='pi');if(activeTab==='system'&&me.role!=='pi')activeTab='overview';await showTab(activeTab)}
async function logout(){try{await api('/api/v1/web/logout',{method:'POST',body:'{}'})}catch{}location.reload()}
async function loadTab(name) {
  const render={overview:renderDashboard,subjects:renderSubjects,candidates:renderCandidates,qc:renderDailyQc,
                devices:renderDevices,incidents:renderIncidents,uploads:renderUploads,system:renderUsers};
  try { await render[name](); } catch(e){toast(e.message,'error')}
}

async function renderDashboard(){
  const request=++deskRequest;
  try {
    const data=await api('/api/v1/web/dashboard');
    if(request!==deskRequest)return;
    drawDesk(data);
    renderMaintenance(data.maintenance);
    $('maintenancePanel').hidden=!data.maintenance;
    const warn=$('maintenanceStatus').querySelector('.badge.warn');
    $('maintenanceTitle').textContent=warn?'采集服务 · 有项目需核对':'采集服务与后台任务';
    $('maintenanceTitle').classList.toggle('desk-error',!!warn);
  } catch(e) {
    if(request!==deskRequest)return;
    desk=null;
    $('deskLegend').hidden=true;
    for(const id of ['deskStats','deskDetail','deskList','deskPager','deskCount','deskReturns','metrics'])$(id).replaceChildren();
    $('maintenancePanel').hidden=true;
    $('deskClock').textContent='刷新失败，请重新加载后再操作。';
    $('deskClock').classList.add('desk-error');
    throw e;
  }
}

function selectValue(id,value){const el=$(id);if(value&&![...el.options].some(o=>o.value===value))el.add(new Option(value,value));el.value=value||''}

async function rotateGps(){if(!confirm(`为 ${selectedCredentialSubject} 重新生成 GPS 密码？已有密码会立即失效。`))return;try{await api(`/api/v1/web/subjects/${selectedCredentialSubject}/gps-credential`,{method:'POST',body:'{}'});showOnboarding(await api(`/api/v1/web/subjects/${selectedCredentialSubject}/onboarding`));toast('GPS 密码已生成')}catch(e){$('credGpsHint').textContent=`生成失败：${e.message}`;toast(`GPS 密码生成失败：${e.message}`,'error')}}
async function rotatePortal(){if(!confirm(`为 ${selectedCredentialSubject} 重新生成被试入口？已有链接会立即失效。`))return;try{await api(`/api/v1/web/subjects/${selectedCredentialSubject}/portal`,{method:'POST',body:'{}'});showOnboarding(await api(`/api/v1/web/subjects/${selectedCredentialSubject}/onboarding`));await renderSubjects();toast('被试入口已生成')}catch(e){$('credPortalHint').textContent=`生成失败：${e.message}`;toast(`被试入口生成失败：${e.message}`,'error')}}
async function copyCredential(id){const value=$(id).value;if(!value){toast('请先生成或重置该凭据');return}try{await navigator.clipboard.writeText(value);toast('已复制')}catch{window.prompt('请复制：',value)}}

function showOnboarding(x){onboardingData=x;selectedCredentialSubject=x.participant_id;$('onboardingTitle').textContent=`被试 ${x.participant_id} · 配置卡`;$('credGpsUrl').value=x.gps_url||`${location.origin}/api/v1/gps/owntracks`;$('credGpsUser').value=x.participant_id;$('credGpsPassword').value=x.gps_password||'';$('credPortal').value=x.portal_url||'';$('credGpsHint').textContent=x.gps_password?'可复制；重新生成后旧密码立即失效。':'尚未生成或旧密码无法恢复。';$('credPortalHint').textContent=x.portal_url?'可复制；重新生成后旧入口立即失效。':'尚未生成或旧入口无法恢复。';$('credGpsRotate').textContent=x.gps_password?'重新生成 GPS 密码':'生成 GPS 密码';$('credPortalRotate').textContent=x.portal_url?'重新生成被试入口':'生成被试入口';$('onboardingText').value=x.contact_text;const ready=Boolean(x.gps_password);$('owntracksIosDownload').href=ready?`/api/v1/web/subjects/${encodeURIComponent(x.participant_id)}/owntracks/ios`:'#';$('owntracksAndroidDownload').href=ready?`/api/v1/web/subjects/${encodeURIComponent(x.participant_id)}/owntracks/android`:'#';$('owntracksIosDownload').setAttribute('aria-disabled',String(!ready));$('owntracksAndroidDownload').setAttribute('aria-disabled',String(!ready));$('onboardingDialog').dispatchEvent(new Event('credentials-updated'));if(!$('onboardingDialog').open)$('onboardingDialog').showModal()}
async function loadOnboardingCard(pid){showOnboarding(await api(`/api/v1/web/subjects/${pid}/onboarding`))}
async function copyText(value,message='已复制'){try{await navigator.clipboard.writeText(value);toast(message)}catch{window.prompt('请复制：',value)}}
function reminderText(){const x=onboardingData;return `LEHUE 提醒｜被试 ${x.participant_id}\n我们注意到近期有一项采集需要确认。请打开被试入口查看 GPS、问卷或 Lighting 提示；如已处理可忽略。`}
function endingText(){const x=onboardingData;return `LEHUE 实验结束提醒｜被试 ${x.participant_id}\n本轮实验计划于 ${x.end_date} 结束。最后采集日的次晨请保存并上传最后一份 Lighting 原件，无需再开新记录。请完成最终晨间问卷，按主试通知完成 S2，并按约定归还设备包 ${x.pack_id||''}。`}

function yesNo(value){return value?badge('ok'):badge('missing')}

async function renderUsers(){const a=await api('/api/v1/web/users');$('userRows').innerHTML=a.map(x=>`<tr><td><strong>${esc(x.username)}</strong></td><td>${esc(x.display_name||'—')}</td><td>${badge(x.role)}</td><td>${badge(x.is_active?'active':'inactive')}</td><td>${fmtTime(x.created_at_utc)}</td><td><div class="user-actions"><button class="btn small" data-reset="${esc(x.username)}">重置密码</button>${x.username!==me.username?`<button class="btn small ${x.is_active?'danger':''}" data-active="${esc(x.username)}" data-value="${x.is_active?'0':'1'}">${x.is_active?'禁用':'启用'}</button>`:''}</div></td></tr>`).join('');document.querySelectorAll('[data-reset]').forEach(b=>b.addEventListener('click',()=>resetUser(b.dataset.reset)));document.querySelectorAll('[data-active]').forEach(b=>b.addEventListener('click',()=>setUserActive(b.dataset.active,b.dataset.value==='1')))}
async function addUser(){const body={username:$('uUsername').value,display_name:$('uDisplay').value,role:$('uRole').value,password:$('uPassword').value};const x=await api('/api/v1/web/users',{method:'POST',body:JSON.stringify(body)});alert(`账号已创建\n用户名: ${x.username}\n密码: ${x.password}\n\n请立即交给对应协作者。`);$('uPassword').value='';await renderUsers()}
async function setUserActive(username,isActive){if(!confirm(`${isActive?'启用':'禁用'}账号 ${username}？`))return;await api(`/api/v1/web/users/${encodeURIComponent(username)}/active`,{method:'POST',body:JSON.stringify({is_active:isActive})});await renderUsers()}
async function resetUser(username){const p=prompt(`重置 ${username} 的密码。可留空自动生成强密码：`,'');if(p===null)return;const x=await api(`/api/v1/web/users/${encodeURIComponent(username)}/reset-password`,{method:'POST',body:JSON.stringify({password:p})});alert(`密码已重置\n用户名: ${x.username}\n新密码: ${x.password}\n\n该账号现有登录会话已失效。`)}

function downloadBackup(){location.href='/api/v1/web/backup'}
