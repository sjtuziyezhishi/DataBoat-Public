/* Whole-CPT decisions are separate from question answers and role-specific. */
(() => {
  const form = document.getElementById('whole-report-form');
  const root = document.querySelector('[data-candidate-key]');
  if (!form || !root) return;
  const role = document.getElementById('whole-role');
  const name = document.getElementById('whole-name');
  const conclusion = document.getElementById('whole-conclusion');
  const notes = document.getElementById('whole-notes');
  const examined = document.getElementById('whole-examined');
  const message = document.getElementById('whole-message');
  const key = root.dataset.candidateKey, sha = root.dataset.candidateSha;
  const requested = new URLSearchParams(location.search).get('audience');
  if (['finance', 'it'].includes(requested)) role.value = requested;
  let activeRole = role.value, busy = false;
  const draftKey = audience => 'whole-cpt-draft:' + JSON.stringify([key, sha, audience]);
  function save(audience = role.value) {
    try { sessionStorage.setItem(draftKey(audience), JSON.stringify({name:name.value, conclusion:conclusion.value, notes:notes.value, examined:examined.checked})); } catch (_) {}
  }
  function constraints() {
    notes.required = conclusion.value === '仍有问题';
    examined.required = conclusion.value === '确认完全正确';
  }
  function restore() {
    let draft = {};
    try { draft = JSON.parse(sessionStorage.getItem(draftKey(role.value)) || '{}'); } catch (_) {}
    name.value = draft.name || ''; conclusion.value = draft.conclusion || '';
    notes.value = draft.notes || ''; examined.checked = draft.examined === true; constraints();
  }
  async function json(response) {
    if (response.status === 401 || response.redirected && new URL(response.url).pathname === '/login')
      throw Error('登录已过期，请在新窗口登录后回本页重试；结论尚未保存。');
    if (!response.ok || !(response.headers.get('content-type') || '').includes('application/json'))
      throw Error('服务端未确认保存，请保留内容后重试。');
    try { return await response.json(); } catch (_) { throw Error('服务响应不完整，请保留内容后重试。'); }
  }
  async function history(audience) {
    const query = new URLSearchParams({audience, candidate_key:key, cpt_sha256:sha, review_kind:'whole_report'});
    const data = await json(await fetch('/stage-reviews?' + query));
    if (!Array.isArray(data.reviews)) throw Error('无法回读整份审核结论。');
    const box = document.getElementById('whole-history-' + audience);
    // Keep test receipts auditable without presenting them as company decisions.
    const displayed = data.reviews.filter(record => !String(record.human_review.reviewer || '').startsWith('SYSTEM_TEST'));
    box.textContent = displayed.length ? displayed.map(record => {
      const review = record.human_review;
      return '#' + record.id + ' · ' + record.created_at + ' · ' + review.reviewer + '\n' + review.overall + (review.notes ? '\n' + review.notes : '');
    }).join('\n\n') : '本角色尚未提交本轮整份报表结论。';
    return data.reviews;
  }
  async function refresh() {
    for (const audience of ['finance','it']) {
      try { await history(audience); }
      catch (error) { document.getElementById('whole-history-' + audience).textContent = error.message; }
    }
  }
  role.addEventListener('change', () => { save(activeRole); activeRole = role.value; restore(); message.textContent = ''; });
  form.addEventListener('input', event => { if (event.target !== role) { constraints(); save(); } });
  form.addEventListener('change', event => { if (event.target !== role) { constraints(); save(); } });
  form.addEventListener('submit', async event => {
    event.preventDefault(); constraints();
    if (busy || !form.reportValidity()) return;
    if (!name.value.trim() || conclusion.value === '仍有问题' && !notes.value.trim()) {
      message.textContent = '请填写姓名；仍有问题时必须写明具体理由。'; return;
    }
    const audience = role.value;
    const snapshot = {name:name.value, conclusion:conclusion.value, notes:notes.value, examined:examined.checked};
    const button = form.querySelector('button');
    busy = true; button.disabled = true; save(); message.textContent = '正在保存本角色的整份报表结论……';
    let receipt;
    try {
      const token = (await json(await fetch('/csrf'))).csrf;
      receipt = await json(await fetch('/stage-review', {method:'POST',
        headers:{'Content-Type':'application/json','X-CSRF-Token':token},
        body:JSON.stringify({candidate_key:key,cpt_sha256:sha,displayed_cpt_sha256:sha,
          human_review:{audience,reviewer:snapshot.name.trim(),review_kind:'whole_report',
            overall:snapshot.conclusion,notes:snapshot.notes,reviewed_entire_cpt:snapshot.examined}})}));
      if (!receipt.persisted || !receipt.id || receipt.submission_kind !== 'whole_report_review') throw Error('未收到有效的整份审核保存回执。');
      const records = await history(audience);
      if (!records.some(record => record.id === receipt.id)) throw Error('服务端已给回执，但暂未回读到记录，请保留编号。');
      message.textContent = '已保存' + (audience === 'it' ? ' IT ' : '财务') + '整份审核结论，记录 #' + receipt.id + '。另一角色需独立提交。';
      if (role.value === audience && name.value === snapshot.name && notes.value === snapshot.notes && conclusion.value === snapshot.conclusion && examined.checked === snapshot.examined) {
        try { sessionStorage.removeItem(draftKey(audience)); } catch (_) {}
      }
    } catch (error) {
      message.textContent = receipt?.persisted ? '服务器已保存，记录 #' + receipt.id + '；暂不能回看，请勿重复提交。' : error.message;
      if (!receipt?.persisted) {
        const link = document.createElement('a'); link.href = '/login?audience=' + audience;
        link.target = '_blank'; link.rel = 'noopener'; link.textContent = ' 在新窗口登录'; message.append(link);
      }
    } finally { busy = false; button.disabled = false; }
  });
  restore(); refresh();
})();
