async function skipPreparationTest(participantId) {
  const subject = subjectCache.find(row => row.participant_id === participantId);
  if (!subject || subject.status !== 'scheduled' || !subject.preparation_started_at_utc) {
    toast('该被试当前不在准备测试中', 'error');
    return;
  }
  const reason = prompt(`跳过被试 ${participantId} 的准备测试并手工标记 Ready。请填写原因，系统会保留操作记录，不生成测试数据。`)?.trim();
  if (!reason) return;
  try {
    await api(`/api/v1/web/subjects/${encodeURIComponent(participantId)}/skip-preparation-test`, {
      method: 'POST',
      body: JSON.stringify({expected_revision:subject.revision,reason}),
    });
    toast(`被试 ${participantId} 已跳过测试并标记 Ready`);
    await renderSubjects();
  } catch (error) {
    toast(`跳过测试失败：${error.message}`, 'error');
  }
}
