(() => {
  'use strict';
  const q = selector => document.querySelector(selector);
  const launch = q('[data-redeem]');
  if (launch) {
    const ticket = location.hash.slice(1);
    history.replaceState(null, '', location.pathname);
    request('/connect/redeem','POST',{ticket}).then(data => location.replace(data.path)).catch(error => {
      launch.querySelector('h1').textContent = '暂时无法打开';
      launch.querySelector('p').textContent = error.message;
      launch.querySelector('a').hidden = false;
      launch.querySelector('.mj-mark').remove();
    });
  }
  const key = q('#mj-key');
  const submit = async (control,url,data) => {
    busy(control,true);
    try {
      const result = await request(url,'POST',data);
      if (result.secret) {
        q('#mj-id').value = result.id;
        q('#mj-secret').value = result.secret;
        key.showModal();
      } else if (result.url) location.assign(result.url);
      else location.reload();
    } catch (error) { message(error.message,null,true); }
    finally { busy(control,false); }
  };
  for (const button of document.querySelectorAll('[data-consent]')) {
    button.onclick = () => submit(button,'/connect/authorize',{nonce:button.dataset.consent,allow:button.value==='allow'});
  }
  for (const button of document.querySelectorAll('[data-mj-post]')) {
    button.onclick = () => {
      if (button.dataset.confirm && !confirm(button.dataset.confirm)) return;
      submit(button,button.dataset.mjPost,button.dataset.uid ? {uid:Number(button.dataset.uid)} : {});
    };
  }
  if (!key) return;
  q('[data-mj-new]').onclick = () => {
    const form=q('[data-mj-form]');
    form.hidden=!form.hidden;
    if (!form.hidden) form.elements.name.focus();
  };
  key.onclose = () => { q('#mj-secret').value=''; location.reload(); };
  q('[data-mj-done]').onclick = () => key.close();
  q('[data-mj-copy]').onclick = async event => {
    try {
      await navigator.clipboard.writeText(q('#mj-secret').value);
      event.target.textContent = '已复制';
    } catch { q('#mj-secret').select(); }
  };
  for (const form of document.querySelectorAll('[data-mj-form]')) {
    form.onsubmit = event => {
      event.preventDefault();
      const data = Object.fromEntries(new FormData(form));
      for (const k of ['quota_mb','max_rooms','max_jobs']) data[k]=Number(data[k]);
      for (const k of ['notes','saving']) data[k]=form.elements[k].checked;
      submit(form.querySelector('button'),form.dataset.mjForm,data);
    };
  }
})();
