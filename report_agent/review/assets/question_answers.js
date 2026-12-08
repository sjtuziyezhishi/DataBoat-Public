/* Each question has its own durable answer history; no automatic submissions. */
(() => {
  async function readJson(response) {
    if (response.status === 401 || (response.redirected && new URL(response.url).pathname === '/login')) {
      const error = Error('登录已过期，请在新窗口重新登录，再回本页提交。答复尚未提交。');
      error.sessionExpired = true;
      throw error;
    }
    if (!response.ok) throw Error('服务器未确认本次请求，请保留答复后重试；不要把此提示当成保存成功。');
    if (!(response.headers.get('content-type') || '').includes('application/json'))
      throw Error('服务返回了异常页面，请保留答复并联系项目组。');
    try { return await response.json(); }
    catch (_) { throw Error('服务返回内容不完整，请保留答复后重试。'); }
  }
  if (typeof module !== 'undefined' && module.exports) module.exports = {readJson};
  if (typeof document === 'undefined') return;
  const root = document.querySelector('[data-candidate-key]');
  const role = document.getElementById('answer-role');
  const reviewer = document.getElementById('answer-reviewer');
  const forms = [...document.querySelectorAll('form.question-answer')];
  if (!root || !role || !reviewer) return;
  const candidateKey = root.dataset.candidateKey;
  const candidateSha = root.dataset.candidateSha;
  const requested = new URLSearchParams(location.search).get('audience');
  if (['finance', 'it'].includes(requested)) role.value = requested;
  let activeRole = role.value;
  const draftKey = (form, audience) => 'm1-review-draft:' + JSON.stringify([
    candidateSha, form.dataset.questionId, form.dataset.questionRevision, audience]);
  function saveDraft(form, audience = role.value) {
    try {
      sessionStorage.setItem(draftKey(form, audience), JSON.stringify({answer: form.elements.answer.value, reviewer: reviewer.value}));
      return true;
    } catch (_) { return false; }
  }
  function restoreDraft(form) {
    try {
      const saved = JSON.parse(sessionStorage.getItem(draftKey(form, role.value)) || 'null');
      form.elements.answer.value = saved?.answer || '';
      if (saved?.reviewer && !reviewer.value) reviewer.value = saved.reviewer;
      if (saved?.answer) form.querySelector('.answer-message').textContent = '已恢复本页草稿，尚未提交到服务器。';
    } catch (_) { /* The visible textarea remains usable without browser storage. */ }
  }
  function showError(target, error) {
    target.textContent = error instanceof TypeError ? '网络连接中断，请保留答复后重试。' : error.message;
    if (error.sessionExpired) {
      const link = document.createElement('a');
      link.href = '/login?audience=' + encodeURIComponent(role.value);
      link.target = '_blank'; link.rel = 'noopener';
      link.textContent = ' 在新窗口登录（本页不要关闭）';
      target.append(link);
    }
  }

  async function readSaved(form) {
    const audience = role.value;
    const query = new URLSearchParams({audience, candidate_key: candidateKey,
      cpt_sha256: candidateSha, question_id: form.dataset.questionId});
    const response = await fetch('/stage-reviews?' + query);
    const data = await readJson(response);
    if (!Array.isArray(data.reviews)) throw Error('无法读取保存记录，请保留答复并联系项目组。');
    if (role.value !== audience) return [];
    const history = form.querySelector('.answer-history');
    history.replaceChildren();
    for (const record of data.reviews) {
      const item = document.createElement('p');
      item.textContent = '记录 #' + record.id + ' · ' + record.created_at + ' · ' +
        record.human_review.reviewer + '：' + record.human_review.notes;
      history.append(item);
    }
    if (!data.reviews.length) history.textContent = '当前角色尚未提交这个问题的答复。';
    return data.reviews;
  }

  for (const form of forms) {
    restoreDraft(form);
    form.elements.answer.addEventListener('input', () => {
      const saved = saveDraft(form);
      form.querySelector('.answer-message').textContent = saved
        ? '本页草稿已保留，尚未提交到服务器。'
        : '浏览器无法保留草稿，请复制答复后再刷新或关闭页面。';
    });
    let busy = false;
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (busy) return;
      const message = form.querySelector('.answer-message');
      const answer = form.elements.answer.value.trim();
      if (!reviewer.value.trim()) {
        message.textContent = '请先在上方填写姓名，再提交这一题。';
        reviewer.focus(); return;
      }
      if (!answer) { message.textContent = '请填写这一个问题的答复。'; return; }
      busy = true;
      const button = form.querySelector('button[type="submit"]');
      button.disabled = true;
      const audience = role.value;
      const submittedText = form.elements.answer.value;
      saveDraft(form, audience);
      let receipt = null;
      message.textContent = '正在提交这一个问题，请稍候……';
      try {
        const tokenResponse = await fetch('/csrf');
        const token = (await readJson(tokenResponse)).csrf;
        if (typeof token !== 'string' || !token) throw Error('登录校验返回异常，请保留答复并重新登录。');
        const response = await fetch('/stage-review', {method: 'POST',
          headers: {'Content-Type': 'application/json', 'X-CSRF-Token': token},
          body: JSON.stringify({candidate_key: candidateKey, cpt_sha256: candidateSha,
            displayed_cpt_sha256: candidateSha,
            human_review: {audience, reviewer: reviewer.value.trim(), overall: '待确认',
              notes: answer, question_id: form.dataset.questionId,
              question_revision: form.dataset.questionRevision, supplemental_answers: {}}})});
        receipt = await readJson(response);
        if (receipt.persisted !== true || receipt.submission_kind !== 'question_answer' || !receipt.id)
          throw Error('服务端未提供有效保存回执，请保留答复并联系项目组。');
        if (role.value === audience) {
          const records = await readSaved(form);
          if (!records.some(record => record.id === receipt.id))
            throw Error('回执已收到，但暂时未能回看，请保留记录编号。');
        }
        message.textContent = '已保存到服务器，记录 #' + receipt.id + '。仅提交本题，不代表批准其他问题或整份报表。';
        if (form.elements.answer.value === submittedText && role.value === audience) {
          try { sessionStorage.removeItem(draftKey(form, audience)); } catch (_) { /* Receipt is still valid. */ }
        }
      } catch (error) {
        if (receipt?.persisted) {
          message.textContent = '服务器已保存，记录 #' + receipt.id + '；回看暂不可用，请勿重复提交。';
        } else showError(message, error);
      } finally { busy = false; button.disabled = false; }
    });
  }
  function reload() {
    document.getElementById('answer-role-status').textContent = '当前答复身份：' +
      (role.value === 'it' ? 'IT／数据人员' : '财务') + '。每个问题单独提交，修改后再提交会保留历史记录。';
    forms.forEach(form => readSaved(form).catch(error => {
      showError(form.querySelector('.answer-history'), error);
    }));
  }
  reviewer.addEventListener('input', () => forms.forEach(form => saveDraft(form)));
  role.addEventListener('change', () => {
    forms.forEach(form => saveDraft(form, activeRole));
    activeRole = role.value;
    forms.forEach(form => { form.querySelector('.answer-message').textContent = ''; restoreDraft(form); });
    reload();
  });
  reload();
})();
