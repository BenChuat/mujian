(() => {
  const form = document.getElementById('record-import-form');
  if (!form) return;
  const submit = form.querySelector('.primary');
  const feedback = form.querySelector('.feedback');
  form.elements.record.addEventListener('change', () => {
    feedback.textContent = '';
    feedback.classList.remove('error');
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const file = form.elements.record.files[0];
    if (!file || submit.disabled) return;
    submit.disabled = true;
    submit.setAttribute('aria-busy', 'true');
    feedback.textContent = '正在读取放映记录…';
    feedback.classList.remove('error');
    try {
      if (file.size > 32 * 1024 * 1024) throw Error('记录文件超过 32 MB。');
      const response = await fetch('/api/offline-records/import', {
        method:'POST', credentials:'same-origin', headers:{'Content-Type':'application/json'}, body:file,
      });
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw Error(result.detail || '未能导入记录，请稍后重试。');
      if (typeof result.redirect !== 'string' || !/^\/archive\/offline_[a-f0-9]+\?view=timing$/.test(result.redirect))
        throw Error('请到课件的放映记录中查看导入结果。');
      location.assign(result.redirect);
    } catch (error) {
      feedback.textContent = error instanceof TypeError ? '网络连接中断，重新导入同一文件即可。' : error.message;
      feedback.classList.add('error');
    } finally {
      submit.disabled = false;
      submit.removeAttribute('aria-busy');
    }
  });
})();
