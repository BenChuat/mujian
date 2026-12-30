'use strict';

// The account directory is server-paginated. Only the two open dialogs need client state.
(() => {
  const entries = all('.user-entry');
  const review = find('#avatar-review');
  const reset = find('[data-reset]',review);
  const editor = find('#user-editor');
  const form = find('form',editor);
  const email = form.elements.email;
  const disabled = form.elements.namedItem('disabled');
  let current = 0;
  let editing = null;

  function picture(dialog, entry) {
    const source = find('.portrait',entry);
    const frame = find('[data-picture]',dialog);
    frame.classList.remove('photo-error');
    frame.style.setProperty('--avatar-color',source.style.getPropertyValue('--avatar-color'));
    if (!source.dataset.photo) {
      frame.textContent = find('span',source).textContent;
      return;
    }
    const photo = new Image();
    photo.alt = entry.dataset.name + ' 的头像';
    frame.replaceChildren(photo);
    photo.onload = () => {
      if (dialog === review && frame.contains(photo)) reset.disabled = false;
    };
    photo.onerror = () => {
      if (!frame.contains(photo)) return;
      frame.textContent = '加载失败';
      frame.classList.add('photo-error');
      message('头像已更换或暂时无法加载，请刷新列表后重试。', dialog, true);
    };
    photo.src = source.dataset.photo;
  }

  function showPortrait(index) {
    if (!entries[index] || reset.hasAttribute('aria-busy')) return;
    current = index;
    const entry = entries[index];
    const data = entry.dataset;
    const photo = find('.portrait',entry).dataset.photo;
    message('',review);
    find('[data-position]',review).textContent = (index+1) + ' / ' + entries.length;
    find('[data-name]',review).textContent = data.name;
    find('[data-email]',review).textContent = data.email;
    find('[data-source]',review).textContent = photo ? '用户上传' : '系统默认头像';
    for (const step of all('[data-step]',review)) step.disabled = !entries[index+Number(step.dataset.step)];
    reset.hidden = !photo;
    reset.disabled = true;
    reset.dataset.action = photo || '';
    reset.dataset.confirm = '将「' + data.name + '」的头像恢复为默认头像？当前上传的图片会被移除，用户可以重新上传。';
    picture(review,entry);
    openDialog(review.id);
  }

  function sessionWarning() {
    find('[data-session-warning]',editor).hidden = !disabled.checked && email.value.trim().toLowerCase()===editing.dataset.email.toLowerCase();
  }
  function showAccount(entry) {
    if (form.dataset.pending) return;
    editing = entry;
    const data = entry.dataset;
    const admin = data.admin === '1';
    const remove = find('[data-remove]',editor);
    form.dataset.json = '/api/admin/users/' + data.uid;
    message('',editor);
    find('[data-name]',editor).textContent = data.name;
    const state = {enabled:'已启用',pending:'待验证',disabled:'已停用'}[data.state];
    find('[data-identity]',editor).textContent = (admin ? '管理员' : '用户') + ' #' + data.uid + ' · ' + state;
    for (const field of ['created','profile','files']) find('[data-'+field+']',editor).textContent = data[field];
    find('[data-login]',editor).textContent = [data.login,data.region].filter(Boolean).join('\n');
    find('.editor-audit',editor).href = data.audit;
    email.value = data.email;
    form.elements.quota_gb.value = data.quota;
    disabled.checked = data.state==='disabled';
    disabled.closest('label').hidden = remove.hidden = admin;
    disabled.disabled = admin;
    remove.dataset.action = form.dataset.json;
    remove.dataset.confirm = '永久删除「' + data.name + '」及其全部文件和作品？此操作无法撤销。';
    sessionWarning();
    picture(editor,entry);
    openDialog(editor.id);
    editor.scrollTop = 0;
  }

  entries.forEach((entry,index) => {
    const portrait = find('.portrait',entry);
    const thumbnail = find('img',portrait);
    if (thumbnail) {
      const failed = () => {
        thumbnail.hidden = true;
        find('.image-error',portrait).hidden = false;
      };
      thumbnail.addEventListener('error',failed);
      if (thumbnail.complete && !thumbnail.naturalWidth) failed();
    }
    portrait.addEventListener('click',() => showPortrait(index));
    find('.manage-user',entry).addEventListener('click',() => showAccount(entry));
  });
  email.addEventListener('input',sessionWarning);
  disabled.addEventListener('change',sessionWarning);
  find('[data-picture]',editor).addEventListener('click',() => showPortrait(entries.indexOf(editing)));
  for (const step of all('[data-step]',review)) {
    step.addEventListener('click',() => showPortrait(current+Number(step.dataset.step)));
  }
  review.addEventListener('keydown',event => {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key==='ArrowLeft' || event.key==='ArrowRight') {
      event.preventDefault();
      showPortrait(current+(event.key==='ArrowRight' ? 1 : -1));
    }
  });
  const stage = find('.review-photo',review);
  let swipe;
  stage.addEventListener('pointerdown',event => {
    swipe = event.pointerType==='touch' && event.isPrimary
      ? {id:event.pointerId, x:event.clientX, y:event.clientY} : null;
  });
  stage.addEventListener('pointercancel',() => { swipe=null; });
  stage.addEventListener('pointerup',event => {
    if (!swipe || swipe.id!==event.pointerId) return;
    const dx=event.clientX-swipe.x, dy=event.clientY-swipe.y;
    swipe=null;
    if (Math.abs(dx)>Math.max(40,Math.abs(dy)*1.5)) showPortrait(current+(dx<0 ? 1 : -1));
  });
  for (const dialog of [review,editor]) {
    dialog.addEventListener('close',() => {
      if (!dialog.open) find('[data-picture]',dialog).replaceChildren();
    });
  }
})();
