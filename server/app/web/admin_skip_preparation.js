async function skipPreparationTest(participantId) {
  const subject = subjectCache.find(row => row.participant_id === participantId);
  if (!subject || subject.status !== 'scheduled' || !subject.preparation_started_at_utc) {
    toast('该被试当前不在准备测试中', 'error');
    return;
  }
  const confirmed = confirm(
    `跳过被试 ${participantId} 的准备测试？\n\n` +
    '系统会直接标记为 Ready，不会伪造 GPS 或 Lighting 测试数据。随后即可“正式开始”。'
  );
  if (!confirmed) return;
  try {
    await api(`/api/v1/web/subjects/${encodeURIComponent(participantId)}/skip-preparation-test`, {
      method: 'POST',
      body: JSON.stringify({expected_revision:subject.revision}),
    });
    toast(`被试 ${participantId} 已跳过测试并标记 Ready`);
    await renderSubjects();
  } catch (error) {
    toast(`跳过测试失败：${error.message}`, 'error');
  }
}
