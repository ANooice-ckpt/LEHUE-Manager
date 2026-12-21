let csrf = '', me = null, activeTab = 'overview', selectedCandidate = '', selectedCredentialSubject = '', selectedTrackSubject = '', onboardingData = null;

let candidateCache = [], subjectCache = [], selectedEditCandidate = '', selectedEditSubject = '';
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
function badge(v){const map={ready:['Ready','ok'],outbound:['配送中','info'],in_use:['使用中','warn'],returning:['待回收','warn'],returned:['已回收','info'],running:['运行中','ok'],scheduled:['已预约','info'],completed:['完成',''],withdrawn:['已退出','warn'],cancelled:['取消',''],canceled:['取消',''],available:['可用','ok'],repair:['维修','warn'],disabled:['停用','danger'],open:['待处理','danger'],connected:['已接入','ok'],manual:['人工链路','warn'],offline:['离线导入',''],pi:['PI','info'],ra:['RA',''],active:['启用','ok'],inactive:['禁用','danger'],ok:['完整','ok'],missing:['缺失','danger'],pending:['待完成','warn'],valid:['有效','ok'],needs_review:['待核对','warn'],insufficient:['样本不足','warn'],gps_insufficient:['覆盖不足','warn'],unreadable:['无法解析','danger']};const x=map[v]||[v||'—',''];return `<span class="badge ${x[1]}">${esc(x[0])}</span>`}
function fmtTime(s){if(!s)return '—';try{return new Date(s).toLocaleString('zh-CN',{hour12:false})}catch{return s}}
function addLocalDays(value,days){const [y,m,d]=value.split('-').map(Number),next=new Date(Date.UTC(y,m-1,d+days));return next.toISOString().slice(0,10)}
function gpsBadge(v){const map={live:['在线','ok'],backfilling:['补传中','info'],stale:['延迟','warn'],offline:['离线','danger'],never:['无数据',''],unknown:['未知','warn']};const x=map[v]||map.unknown;return `<span class="badge ${x[1]}">${x[0]}</span>`}

function showAuth(which){$('setupView').classList.toggle('hidden',which!=='setup');$('loginView').classList.toggle('hidden',which!=='login');$('appView').classList.add('hidden')}
function showTab(name){if(name==='system'&&me?.role!=='pi')return;activeTab=name;document.querySelectorAll('.tab').forEach(x=>x.classList.toggle('active',x.dataset.tab===name));document.querySelectorAll('.tabpage').forEach(x=>x.classList.add('hidden'));$('tab-'+name).classList.remove('hidden');loadTab(name)}
async function initialize(){try{const x=await api('/api/v1/web/me');csrf=x.csrf_token;me=x;return enterApp()}catch{}try{const s=await api('/api/v1/web/setup-status');if(!s.initialized){showAuth('setup');if(s.setup_cli_required)$('setupError').textContent='服务器尚未初始化，请在 ECS 上运行 scripts/server_setup.sh。'}else showAuth('login')}catch(e){showAuth('login');$('loginError').textContent=e.message}}
async function firstSetup(){const p=$('setupPassword').value,p2=$('setupPassword2').value;$('setupError').textContent='';if(p!==p2){$('setupError').textContent='两次密码不一致';return}try{const data=await api('/api/v1/web/setup',{method:'POST',body:JSON.stringify({display_name:$('setupDisplay').value,username:$('setupUser').value,password:p})});csrf=data.csrf_token;me=data.user;enterApp()}catch(e){$('setupError').textContent=e.message}}
async function login(){try{const data=await api('/api/v1/web/login',{method:'POST',body:JSON.stringify({username:$('loginUser').value,password:$('loginPassword').value})});csrf=data.csrf_token;me=data.user;enterApp()}catch(e){$('loginError').textContent=e.message}}
async function enterApp(){if(!me?.date_local){try{const x=await api('/api/v1/web/me');csrf=x.csrf_token;me=x}catch{return initialize()}}$('setupView').classList.add('hidden');$('loginView').classList.add('hidden');$('appView').classList.remove('hidden');$('who').textContent=`${me.display_name||me.username} · ${me.role.toUpperCase()}`;$('systemTab').classList.toggle('hidden',me.role!=='pi');if(!$('iDate').value)$('iDate').value=me.date_local;if(activeTab==='system'&&me.role!=='pi')activeTab='overview';await loadTab(activeTab)}
async function logout(){try{await api('/api/v1/web/logout',{method:'POST',body:'{}'})}catch{}location.reload()}
async function loadTab(name){try{if(name==='overview')await renderDashboard();if(name==='subjects')await renderSubjects();if(name==='candidates')await renderCandidates();if(name==='qc')await renderDailyQc();if(name==='devices')await renderDevices();if(name==='incidents')await renderIncidents();if(name==='system')await renderUsers()}catch(e){toast(e.message)}}

async function renderDashboard(){
  const request=++deskRequest;
  let d;
  try {
    d=await api('/api/v1/web/dashboard');
  } catch(e) {
    if(request===deskRequest) {
      $('deskClock').textContent='刷新失败，旧数据仅供参考，请刷新后再操作。';
      $('deskClock').classList.add('desk-error');
      $('deskDetail').replaceChildren();
      $('deskList').replaceChildren();
      desk=null;
    }
    throw e;
  }
  if(request!==deskRequest)return;
  drawDesk(d.workbench,d.running||[]);
  renderMaintenance(d.maintenance);
  const labels=[['参考调查及候选','candidates'],['已预约','scheduled'],['运行中','running'],['未归档异常','open_incidents'],['可用设备包','available_packs'],['已有GPS被试','gps_subjects'],['就绪','ready']];
  // The legacy API includes Ready in scheduled. The two filter buttons are disjoint.
  const metrics={...d.metrics,scheduled:Math.max(0,(d.metrics.scheduled??0)-(d.metrics.ready??0))};
  $('metrics').innerHTML=labels.map(([l,k])=>`<button class="metric" data-metric="${k}"><span class="label">${l}</span><span class="value">${metrics[k]??0}</span></button>`).join('');
  $('runningList').innerHTML=d.running.length?d.running.map(x=>`<div class="issue"><div class="issue-title"><button class="btn small" data-detail-id="${esc(x.participant_id)}">${esc(x.participant_id)} · 采集矩阵</button>${badge(x.status)}</div><p>${esc(x.pack_id||'未绑定设备')} · GPS ${x.gps_last_received_at_utc?`最近 ${fmtTime(x.gps_last_received_at_utc)}`:'暂无回传'} · 当前任务问卷 ${x.questionnaire_today_completed||0}/${x.questionnaire_today_expected??2}</p></div>`).join(''):'<div class="muted">暂无运行中被试</div>';
  $('attentionList').innerHTML=d.incidents.length?d.incidents.map(x=>`<div class="issue"><div class="issue-title"><strong>${esc(x.participant_id||'—')} · ${esc(x.summary||x.incident_type)}</strong>${incidentBadge(x.status)}</div><p>${esc(x.source)} · ${esc(x.date_local)}</p></div>`).join(''):'<div class="muted">暂无未归档异常</div>';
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
