$('setupBtn').addEventListener('click',firstSetup);
$('loginBtn').addEventListener('click',login);
$('logoutBtn').addEventListener('click',logout);
$('refreshBtn').addEventListener('click',()=>loadTab(activeTab));
$('addCandidateBtn').addEventListener('click',addCandidate);
$('importS0Btn').addEventListener('click',importS0);
$('runQcBtn').addEventListener('click',runDailyQc);
$('saveDeviceBtn').addEventListener('click',saveDevice);
$('dPack').addEventListener('change',()=>editDevice($('dPack').value.trim().toUpperCase()));
$('addIncidentBtn').addEventListener('click',addIncident);
$('promoteSubmit').addEventListener('click',promote);
$('startSubmit').addEventListener('click',startSubject);
$('addUserBtn').addEventListener('click',addUser);
$('backupBtn').addEventListener('click',downloadBackup);
$('credGpsRotate').addEventListener('click',rotateGps);
$('credPortalRotate').addEventListener('click',rotatePortal);document.querySelectorAll('[data-copy-credential]').forEach(b=>b.addEventListener('click',()=>copyCredential(b.dataset.copyCredential)));
$('candidateEditSubmit').addEventListener('click',saveCandidateEdit);
$('subjectEditSubmit').addEventListener('click',saveSubjectEdit);
$('candidateSearch').addEventListener('input',renderCandidateRows);
$('candidateStatus').addEventListener('change',renderCandidateRows);document.querySelectorAll('[data-candidate-filter]').forEach(select=>select.addEventListener('change',renderCandidateRows));
$('subjectSearch').addEventListener('input',()=>renderSubjectRows());
$('subjectStatus').addEventListener('change',()=>renderSubjectRows());
$('copyOnboarding').addEventListener('click',()=>onboardingData&&copyText(onboardingData.contact_text,'已复制全部入组信息'));
$('copyReminder').addEventListener('click',()=>onboardingData&&copyContact(onboardingData.participant_id, reminderText()));
$('copyEnding').addEventListener('click',()=>onboardingData&&copyContact(onboardingData.participant_id, endingText()));
document.querySelectorAll('.tab').forEach(b=>b.addEventListener('click',()=>showTab(b.dataset.tab)));document.querySelectorAll('[data-close]').forEach(b=>b.addEventListener('click',()=>$(b.dataset.close).close()));
document.querySelectorAll('[data-track-hours]').forEach(b=>b.addEventListener('click',()=>loadGpsTrack(b.dataset.trackHours)));
$('loginPassword').addEventListener('keydown',e=>{if(e.key==='Enter')login()});
$('setupPassword2').addEventListener('keydown',e=>{if(e.key==='Enter')firstSetup()});
$('replaceDeviceSubmit').addEventListener('click',replaceDevice);
$('cancelPrepSubmit').addEventListener('click',cancelPreparation);
$('prepareSubmit').addEventListener('click',prepareSubject);
let onboardingPoll=null, cardVersion=0;
function stopCard(){
  ++cardVersion;
  clearInterval(onboardingPoll);
  onboardingPoll=null;
}
$('onboardingDialog').addEventListener('close',()=>{
  if(!$('onboardingDialog').open)stopCard();
});
$('onboardingDialog').addEventListener('credentials-updated',()=>{
  stopCard();
  const pid=onboardingData.participant_id, version=cardVersion;
  let pending=false;
  onboardingPoll=setInterval(async()=>{
    if(pending||version!==cardVersion||!$('onboardingDialog').open)return;
    pending=true;
    try{
      await renderSubjects();
      if(version!==cardVersion||!$('onboardingDialog').open)return;
      const subject=subjectCache.find(x=>x.participant_id===pid);
      if(!subject)return;
      let label='配置卡';
      if(subject.status==='scheduled'){
        const gps=subject.gps_test_received?'已回传':'待回传';
        label=subject.phone_only?'手机预检 · GPS '+gps:'GPS '+gps+' · 光谱 '+(subject.lighting_test_uploaded?'已通过':'待核对');
      }else if(subject.status==='ready')label=subject.preparation_override_reason?'人工确认就绪':'技术就绪 ✓';
      $('onboardingTitle').textContent=`被试 ${pid} · ${label}`;
    }finally{pending=false}
  },5000);
});
async function openOnboarding(pid){
  const version=++cardVersion;
  const card=await api('/api/v1/web/subjects/'+encodeURIComponent(pid)+'/onboarding');
  if(version===cardVersion&&card.participant_id===pid)showOnboarding(card);
}

$('candidateRows').addEventListener('click', e => {
  const button = e.target.closest('[data-contact]');
  if (button) recordCandidateContact(button.dataset.contact);
});
$('candidateStatus').insertBefore(new Option('需要行动','needs_action'),$('candidateStatus').firstChild);$('candidateStatus').value='needs_action';
$('editReplaceDeviceBtn').addEventListener('click',()=>{const pid=selectedEditSubject;$('subjectEditDialog').close();openReplaceDevice(pid)});
$('editCancelPreparationBtn').addEventListener('click',()=>{const pid=selectedEditSubject;$('subjectEditDialog').close();openCancelPreparation(pid)});
$('endStudyType').addEventListener('change',updateEndStudyForm);
$('endStudySubmit').addEventListener('click',submitEndStudy);
initialize();
