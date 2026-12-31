'use strict';

const find = (selector, root = document) => root.querySelector(selector);
const all = (selector, root = document) => [...root.querySelectorAll(selector)];

// Capture errors for both server-rendered covers and rows that finish converting later.
document.addEventListener('error',event => {
  if (event.target.matches?.('img[data-cover],img[data-avatar-thumb]')) event.target.hidden = true;
},true);
function checkCovers(root = document) {
  for (const cover of all('img[data-cover],img[data-avatar-thumb]',root)) {
    if (cover.complete && !cover.naturalWidth) cover.hidden = true;
  }
}
checkCovers();

function message(text, form, error = false) {
  const region = form && find('.feedback', form);
  if (region) {
    region.textContent = text;
    region.classList.toggle('error', error);
    return;
  }
  const toast = find('#toast');
  toast.hidden = !text;
  toast.textContent = text;
  clearTimeout(message.timer);
  if (text) message.timer = setTimeout(() => { toast.hidden = true; }, 5000);
}

function busy(button, enabled) {
  if (!button) return;
  button.disabled = enabled;
  if (enabled) button.setAttribute('aria-busy', 'true');
  else button.removeAttribute('aria-busy');
}

async function request(url, method, values) {
  const controller = new AbortController();
  const deadline = setTimeout(() => controller.abort(),30000);
  let response, data;
  try {
    response = await fetch(url, {
      method,
      signal:controller.signal,
      credentials: 'same-origin',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(values || {})
    });
    data = await response.json().catch(() => null);
    if (controller.signal.aborted) throw Error();
  } catch {
    throw Error(controller.signal.aborted ? '等待服务器确认超时，请刷新页面确认操作结果。' :
      '网络连接中断，请恢复连接后确认操作结果。');
  } finally {
    clearTimeout(deadline);
  }
  if (!response.ok) {
    const error = Error(typeof data?.detail === 'string' ? data.detail : '操作未完成，请刷新后重试。');
    error.response = response;
    throw error;
  }
  if (!data || typeof data !== 'object' || Array.isArray(data))
    throw Error('服务未返回有效的确认，请刷新页面核对。');
  return data;
}

async function startRoom(deckId, publication) {
  for (let retries = 0; ; retries++) {
    try {
      return publication
        ? await request('/api/gallery/' + publication + '/rooms', 'POST')
        : await request('/api/rooms', 'POST', {deck_id:deckId});
    } catch (error) {
      const response = error.response;
      if (!response && publication) throw Error('连接中断，请检查网络后重新打开公共作品。');
      if (!response) throw Error('连接中断，请先到放映记录确认是否已创建场次。');
      const seconds = response.headers.get('Retry-After');
      // Only the room endpoint can confirm that the create transaction did not commit.
      if (response.status !== 503 || response.headers.get('X-PPT-Retry-Safe') !== '1' ||
          retries >= 2 || !/^[0-5]$/.test(seconds)) throw error;
      message('服务器繁忙，正在等待重试（' + (retries + 1) + '/2）…');
      await new Promise(resolve => setTimeout(resolve, Number(seconds) * 1000 + Math.random() * 300));
    }
  }
}

function complete(data, form) {
  if (data.refresh) return location.reload();
  if (form?.dataset.json === '/api/auth/verify' && data.redirect === '/login' && typeof data.email === 'string') {
    const target = new URL('/login', location.origin);
    target.hash = new URLSearchParams({verified:data.email}).toString();
    location.replace(target);
  } else if (data.redirect) location.assign(data.redirect);
  else message(data.message || '已保存', form);
}

const loginIdentifier = find('[data-json="/api/auth/login"] [name=identifier]');
if (loginIdentifier && location.hash) {
  const fragment = new URLSearchParams(location.hash.slice(1));
  if (fragment.has('verified')) {
    history.replaceState(history.state, '', location.pathname + location.search);
    const email = fragment.get('verified');
    if (email.length <= 254 && email.includes('@')) {
      loginIdentifier.value = email;
      loginIdentifier.form.elements.password.focus();
    }
  }
}

const token = find('[data-token]');
if (token) {
  // A fragment is never sent in an HTTP request. Retain it until redemption
  // so a refresh after a temporary network failure can still complete.
  token.value = new URLSearchParams(location.hash.slice(1)).get('token') || '';
  if (!token.value) {
    message('链接不完整，请从邮箱重新打开。', token.form, true);
    find('button[type=submit],button.primary', token.form).disabled = true;
  }
}

document.addEventListener('submit', async event => {
  const form = event.target;
  if (!form.matches('[data-json]')) return;
  event.preventDefault();
  if (form.dataset.pending) return;
  const button = event.submitter || find('button[type=submit],button:not([type]),input[type=submit]', form);
  const values = Object.fromEntries(new FormData(form));
  if (form.hasAttribute('data-change-password')) {
    delete values.identifier;
    delete values.confirm_password;
  }
  if (button?.name) values[button.name] = button.value;
  all('input[type=checkbox][name]', form).forEach(input => { values[input.name] = input.checked; });
  form.dataset.pending = '1';
  busy(button, true);
  message('', form);
  try {
    const data = await request(form.dataset.json, 'POST', values);
    if (data.redirect && form.closest('.login-layout')) {
      const key = form.closest('.login-layout').querySelector('input[name=scope]')?.value || 'user';
      try { sessionStorage.removeItem('ppt-login-code-' + key); } catch {}
    }
    if (token && form.contains(token)) history.replaceState(null, '', location.pathname + location.search);
    if (form.hasAttribute('data-change-password') || form.hasAttribute('data-change-email')) {
      if (form.hasAttribute('data-change-password')) form.reset();
      else form.elements.current_password.value = '';
      all('[data-password]', form).forEach(toggle => {
        find('input', toggle.parentElement).type = 'password';
        toggle.setAttribute('aria-pressed', 'false');
        toggle.setAttribute('aria-label', '显示密码');
      });
      message(data.message || (form.hasAttribute('data-change-password') ? '密码已更新，其他设备需重新登录。' : '请查收新邮箱中的确认邮件。'), form);
    } else complete(data, form);
  } catch (error) {
    message(error.message, form, true);
  } finally {
    delete form.dataset.pending;
    busy(button, false);
  }
});

const confirmDialog = find('#confirm-action');
const confirmButton = find('[data-confirm-accept]', confirmDialog);
let pendingButton = null;

async function perform(button) {
  if (!button || button.disabled) return;
  busy(button, true);
  try {
    if (button.dataset.publicDownload) {
      const ident = button.dataset.publicDownload;
      const url = '/api/gallery/' + ident + '/public.pptx';
      // Recheck the session even on a tab restored from the back/forward cache.
      const controller = new AbortController();
      const deadline = setTimeout(() => controller.abort(),15000);
      const response = await fetch(url, {method:'HEAD', cache:'no-store', credentials:'same-origin',signal:controller.signal})
        .catch(() => { throw Error('暂时无法确认下载权限，请检查网络后重试。'); })
        .finally(() => clearTimeout(deadline));
      if (response.status === 401) {
        find('#download-login a').href = '/login?next=' + encodeURIComponent('/gallery/' + ident);
        openDialog('download-login');
      } else if (response.ok) location.assign(url);
      else throw Error(response.status === 404 ? '作品已下架。' : '当前无法下载，请稍后重试。');
    } else if (button.dataset.publicRoom || button.hasAttribute('data-room')) {
      message('');
      const data = await startRoom(button.dataset.room, button.dataset.publicRoom);
      if (!data.display_url) throw Error('未收到放映地址，请稍后重试。');
      if (button.hasAttribute('data-room')) markLibraryChanged();
      location.assign(data.display_url);
    } else {
      complete(await request(button.dataset.action, button.dataset.method || 'POST'));
    }
  } catch (error) {
    const currentDialog = button.closest('dialog');
    const region = currentDialog && find('.feedback', currentDialog);
    if (region) {
      region.textContent = error.message;
      region.classList.add('error');
    } else message(error.message);
  } finally {
    busy(button, false);
  }
}

let openingPractice = false;
async function startPractice(button) {
  if (openingPractice || find('#practice')) return;
  openingPractice = true;
  busy(button, true);
  try {
    const number = (find('.workspace-detail [data-page-select]')?.selectedIndex ?? 0) + 1;
    const { openPractice } = await import(find('#practice-view').dataset.src);
    if (button.isConnected) await openPractice(button.dataset.practice, button.dataset.key, {
      number, cancelled:()=>!button.isConnected || !!find('dialog[open]:not(#practice-wait)'),
      close:archive=>{if(archive) message('练习已保存，可在该文件的「放映记录」里回看。')}
    });
  } catch (error) {
    message(error.message || '暂时无法打开练习，请重试。');
  } finally {
    openingPractice = false;
    busy(button, false);
  }
}

function openDialog(id) {
  const dialog = document.getElementById(id);
  if (!dialog || dialog.open) return;
  dialog.showModal();
  all('img[data-src]', dialog).forEach(image => {
    image.src = image.dataset.src;
    image.removeAttribute('data-src');
  });
}

document.addEventListener('click', event => {
  const button = event.target.closest('button');
  for (const menu of all('.more-menu[open]')) {
    if (!menu.contains(event.target) || button) menu.open = false;
  }
  if (!button) return;
  if (button.dataset.practice) return startPractice(button);
  if (button.hasAttribute('data-password')) {
    const input = find('input', button.parentElement);
    const reveal = input.type === 'password';
    input.type = reveal ? 'text' : 'password';
    button.setAttribute('aria-pressed', String(reveal));
    button.setAttribute('aria-label', reveal ? '隐藏密码' : '显示密码');
    return;
  }
  if (button.dataset.open) { openDialog(button.dataset.open); return; }
  if (button.hasAttribute('data-close')) { button.closest('dialog').close(); return; }
  if (button === confirmButton) {
    const target = pendingButton;
    pendingButton = null;
    confirmDialog.close();
    perform(target);
    return;
  }
  if (button.dataset.confirm) {
    pendingButton = button;
    find('[data-confirm-message]', confirmDialog).textContent = button.dataset.confirm;
    confirmButton.textContent = button.textContent.trim();
    openDialog('confirm-action');
  } else if (button.dataset.action || button.dataset.room || button.dataset.publicRoom || button.dataset.publicDownload) perform(button);
});
confirmDialog.addEventListener('close', () => {
  // A quick reopen can happen before the previous close event is delivered.
  if (!confirmDialog.open) pendingButton = null;
});
document.addEventListener('keydown', event => {
  if (event.key === '/' && !event.ctrlKey && !event.metaKey && !event.altKey &&
      !event.target.closest('input,select,textarea,[contenteditable]') && !find('dialog[open]')) {
    const field = find('.workspace .search input[type=search]');
    if (field?.getClientRects().length) {
      event.preventDefault();
      field.focus();
      field.select();
      return;
    }
  }
  if (event.key !== 'Escape') return;
  all('.more-menu[open]').forEach(menu => {
    menu.open = false;
    find('summary', menu).focus();
  });
});

const deckData = find('.deck-layout > section .viewer-data');
const deckSlides = JSON.parse(deckData?.textContent || 'null');
for (const viewer of all('[data-viewer]')) {
  const count = Number(viewer.dataset.count);
  const data = find('.viewer-data',viewer);
  const entries = data === deckData ? deckSlides : JSON.parse(data?.textContent || 'null');
  const prev = find('[data-page-prev]',viewer), next = find('[data-page-next]',viewer);
  const select = find('[data-page-select]',viewer), image = find('img',viewer);
  const position = find('.viewer-progress',viewer);
  const stage = find('.viewer-image',viewer);
  const errorPanel = find('.viewer-retry',viewer);
  const script = find('.script-scroll',viewer);
  const rail = find('[data-page-strip]',viewer);
  const lowData = navigator.connection?.saveData || ['2g','slow-2g'].includes(navigator.connection?.effectiveType);
  const slideUrl = index => viewer.dataset.prefix + (entries?.[index]?.n || index + 1) + viewer.dataset.suffix;
  let current = 0;
  function imageStatus(failed) {
    stage.removeAttribute('aria-busy');
    image.hidden = failed;
    errorPanel.hidden = !failed;
  }
  function loadSlide() {
    errorPanel.hidden = true;
    image.hidden = false;
    stage.setAttribute('aria-busy','true');
    image.src = slideUrl(current);
    image.alt = '第 ' + (current+1) + ' 页预览';
  }
  image.addEventListener('load',() => imageStatus(false));
  image.addEventListener('error',() => imageStatus(true));
  if (image.hasAttribute('src') && image.complete) imageStatus(!image.naturalWidth);
  find('[data-page-retry]',viewer).addEventListener('click',loadSlide);
  if (rail) {
    // Observe within the horizontal strip, not the browser's much larger
    // lazy-loading margin. Older decks and data savers get numbered buttons.
    const previews = !lowData && rail.dataset.thumbnails === '1' && 'IntersectionObserver' in window;
    const watch = previews && new IntersectionObserver(records => {
      for (const entry of records) {
        if (!entry.isIntersecting) continue;
        const item = entry.target;
        watch.unobserve(item);
        const img = new Image();
        img.alt = ''; img.decoding = 'async'; img.fetchPriority = 'low';
        img.addEventListener('error',() => img.remove(),{once:true});
        img.src = slideUrl(Number(item.dataset.index)) + '?thumbnail=1';
        item.prepend(img);
      }
    },{root:rail,rootMargin:'0px 30px'});
    const fragment = document.createDocumentFragment();
    for (let n=0;n<count;n++) {
      const choice = document.createElement('button'), number = document.createElement('span');
      choice.type = 'button'; choice.dataset.index = String(n);
      choice.tabIndex = n === 0 ? 0 : -1;
      if (!n) choice.setAttribute('aria-current','page');
      const label = '第 ' + (n+1) + ' 页' + (entries?.[n]?.hidden ? '（隐藏页）' : '');
      choice.setAttribute('aria-label',label);
      choice.title = label;
      if (entries?.[n]?.hidden) choice.className = 'hidden-slide';
      number.textContent = String(n+1);
      choice.append(number);
      fragment.append(choice);
      if (watch && entries?.[n]?.thumb !== false) watch.observe(choice);
    }
    rail.classList.toggle('numeric',!previews || !!entries?.every(e=>e.thumb===false));
    rail.append(fragment);
    rail.hidden = false;
    rail.addEventListener('click',e => {
      const choice = e.target.closest('button[data-index]');
      if (choice) show(Number(choice.dataset.index));
    });
  }
  function selectThumbnail(before) {
    if (!rail) return;
    const old = rail.children[before], active = rail.children[current];
    old.removeAttribute('aria-current');
    old.tabIndex = -1;
    active.setAttribute('aria-current','page');
    active.tabIndex = 0;
    if (rail.contains(document.activeElement)) active.focus({preventScroll:true});
    const left = active.offsetLeft, right = left + active.offsetWidth;
    if (left < rail.scrollLeft + 5 || right > rail.scrollLeft + rail.clientWidth - 5)
      rail.scrollTo({left:left-(rail.clientWidth-active.offsetWidth)/2,
        behavior:matchMedia('(prefers-reduced-motion:reduce)').matches ? 'instant' : 'smooth'});
  }
  const sizes = all('[data-script-font]',viewer);
  if (sizes.length) {
    let font = 17;
    try { font = Number(localStorage.getItem('mujian-preview-font')) || font; } catch {}
    const resize = () => {
      font = Math.max(15,Math.min(27,font));
      viewer.style.setProperty('--script-size',font+'px');
      sizes[0].disabled = font <= 15;
      sizes[1].disabled = font >= 27;
    };
    resize();
    for (const button of sizes) button.addEventListener('click',() => {
      font += Number(button.dataset.scriptFont)*2;
      resize();
      try { localStorage.setItem('mujian-preview-font',String(font)); } catch {}
    });
  }
  const form = viewer.closest('#public-preview form');
  const share = form?.elements.namedItem('include_notes');
  const shared = find('[data-public-notes]',viewer);
  function updateSharedNotes() {
    if (!shared) return;
    const enabled = !form || Boolean(share?.checked);
    shared.hidden = !enabled;
    const entry = entries[current];
    // A private preview points back to the original slide numbers, skipping hidden pages.
    const note = form ? deckSlides[entry.n - 1].notes : entry.notes;
    const text = find('[data-page-notes]',shared);
    text.textContent = enabled ? (note?.trim() ? note : '本页没有演讲备注。') : '';
    text.scrollTop = 0;
    if (form) find('button[type=submit]',form).textContent = enabled ? '提交正文与备注审核' : '提交正文审核';
  }
  if (share) {
    share.checked = false;
    share.addEventListener('change',updateSharedNotes);
    form.closest('dialog').addEventListener('close',() => {
      share.checked = false;
      updateSharedNotes();
    });
  }
  updateSharedNotes();
  function show(index) {
    if (index < 0 || index >= count || index === current) return;
    const before = current;
    current = index;
    const entry = entries?.[index];
    loadSlide();
    selectThumbnail(before);
    find('[data-page-label]',viewer).textContent = '第 ' + (index+1) + ' 页，共 ' + count + ' 页';
    if (position) position.value = index+1;
    select.selectedIndex = index;
    prev.disabled = index === 0;
    next.disabled = index === count-1;
    const notes = find('[data-notes-panel]',viewer);
    if (notes) {
      find('[data-page-title]',viewer).textContent = entry.title;
      find('[data-page-warnings]',viewer).textContent = entry.warnings.join(' · ');
      find('[data-hidden-note]',viewer).hidden = !entry.hidden;
      find('[data-page-notes]',viewer).textContent = entry.notes?.trim() ? entry.notes : '本页没有演讲备注。';
    }
    updateSharedNotes();
    if (script) {
      script.scrollTop = 0;
      if (matchMedia('(prefers-reduced-motion:no-preference)').matches)
        script.animate?.([{opacity:.6,transform:'translateY(3px)'},{opacity:1,transform:'none'}],{duration:160,easing:'ease-out'});
    }
  }
  prev.addEventListener('click',()=>show(current-1));
  next.addEventListener('click',()=>show(current+1));
  select.addEventListener('change',()=>show(select.selectedIndex));
  // Leave vertical page scrolling and native pinch zoom to the browser.
  let swipe = null;
  stage.addEventListener('pointerdown',event => {
    if (event.pointerType === 'touch')
      swipe = event.isPrimary ? {id:event.pointerId,x:event.clientX,y:event.clientY} : null;
  });
  stage.addEventListener('pointercancel',()=> { swipe = null; });
  stage.addEventListener('pointerup',event => {
    if (!swipe || event.pointerId !== swipe.id) return;
    const dx = event.clientX-swipe.x, dy = event.clientY-swipe.y;
    swipe = null;
    if (Math.abs(dx) >= 42 && Math.abs(dx) > Math.abs(dy)*1.6) show(current+(dx<0 ? 1 : -1));
  });
  viewer.addEventListener('keydown',event => {
    if (event.target.matches('select,input') || event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') {
      event.preventDefault();
      show(current + (event.key==='ArrowLeft' ? -1 : 1));
    } else if (rail?.contains(event.target) && ['Home','End'].includes(event.key)) {
      event.preventDefault();
      show(event.key==='Home' ? 0 : count-1);
    }
  });
}

const upload = find('#upload-form');
let uploadedHere = false;
const libraryRevisionKey = 'ppt-library-upload';
function markLibraryChanged() {
  try { sessionStorage.setItem(libraryRevisionKey,String(Date.now())); } catch {}
}
if (upload) {
  const fileInput = upload.elements.file;
  const zones = all('.dropzone',upload);
  const pairButton = find('[data-pair]',upload), singleButton = find('[data-single]',upload);
  const companion = upload.elements.companion;
  let paired = false, primary = null, pdf = null;
  const progress = find('progress',upload);
  const submit = find('button.primary',upload);
  const dialog = upload.closest('dialog');
  let transfer = null;
  function uploadError(detail, status, action, requestId) {
    const reference = /^[0-9a-f]{12}$/.test(requestId || '') ? '（查询编号 ' + requestId + '）' : '';
    message((status ? 'HTTP ' + status + ' · ' : '') + detail + reference,upload,true);
    if (!action) return;
    const link = document.createElement('a');
    link.target = '_blank';
    link.rel = 'noopener';
    link.href = action === 'login' ? '/login?next=%2Flibrary' : '/library';
    link.textContent = action === 'login' ? '在新标签页登录' : '打开文件库确认';
    find('.feedback',upload).append(' ',link);
  }
  function handleUploadResponse(xhr) {
    const status = xhr.status;
    const requestId = xhr.getResponseHeader('X-Request-ID');
    let data;
    try { data = JSON.parse(xhr.responseText); } catch {}
    const detail = typeof data?.detail === 'string' ? data.detail.trim() : '';
    const destination = xhr.responseURL && new URL(xhr.responseURL,location.href);
    if (status === 401 || (destination?.origin === location.origin && destination.pathname === '/login')) {
      uploadError(detail || '请重新登录，再回到本页提交已选文件。',status,'login',requestId);
      return false;
    }
    if (status >= 200 && status < 300) {
      if (typeof data?.redirect === 'string' && /^\/decks\/[a-zA-Z0-9_-]+$/.test(data.redirect)) {
        uploadedHere = true;
        markLibraryChanged();
        message('上传完成，正在打开文件…',upload);
        location.assign(data.redirect);
        return true;
      }
      uploadError('未收到有效的上传确认，请先查看文件库，确认文件未出现后再重试。',status,'library',requestId);
      return false;
    }
    const reasons = {
      400:'上传请求无效，请检查文件后重新选择。',
      403:'上传请求被拒绝，请检查账号权限，或联系管理员检查上传入口。',
      404:'找不到上传入口或要替换的文件，请重新打开文件库。',
      408:'上传请求超时。', 409:'当前文件状态已变化，请重新打开文件库。',
      413:'文件超过此上传入口允许的大小，请缩小文件或联系管理员调整上限。',
      414:'文件名或请求地址过长，请缩短文件名后再上传。',
      415:'上传入口不接受这种文件类型，请选择 PPTX、PPT 或 PDF。',
      422:'文件内容、格式或名称无效，请检查文件后再上传。',
      429:'上传请求过于频繁，请稍后重试。',
      500:'服务器处理上传时出错。', 502:'网关未收到有效响应。',
      503:'上传服务暂时不可用。', 504:'等待上传服务响应超时。',
      507:'站点可用存储不足，请联系管理员。'
    };
    const uncertain = status === 408 || (status >= 500 && status !== 507) || (status === 400 && detail.includes('中断'));
    const reason = detail || reasons[status] || '上传请求未完成，请向管理员提供此状态码。';
    uploadError(reason + (uncertain ? ' 请先确认文件库中是否已有该文件，再决定是否重试。' : ''),status,
      uncertain || status === 404 || status === 409 ? 'library' : null,requestId);
    return false;
  }
  function waitForRetry(ms, signal) {
    return new Promise(resolve => {
      const timer = setTimeout(done,ms);
      function done() {
        clearTimeout(timer);
        signal.removeEventListener('abort',done);
        resolve();
      }
      signal.addEventListener('abort',done,{once:true});
      if (signal.aborted) done();
    });
  }
  async function readyToUpload(signal) {
    const deadline = performance.now() + 25000;
    let status = 0;
    while (!signal.aborted && performance.now() < deadline) {
      const probe = new AbortController();
      const abort = () => probe.abort();
      const timeout = setTimeout(abort,Math.min(3000,deadline - performance.now()));
      signal.addEventListener('abort',abort,{once:true});
      try {
        const response = await fetch('/healthz',{cache:'no-store',mode:'same-origin',signal:probe.signal,headers:{Accept:'application/json'}});
        status = response.status;
        if (response.ok && (await response.json().catch(() => null))?.status === 'ok') return true;
        if (!response.ok && ![408,429,502,503,504].includes(status)) {
          uploadError('上传服务检查未通过，文件尚未发送。请检查访问权限或联系管理员。',status,status === 401 ? 'login' : null);
          return false;
        }
      } catch {
        status = 0;
      } finally {
        clearTimeout(timeout);
        signal.removeEventListener('abort',abort);
      }
      if (signal.aborted) return false;
      message('正在等待上传服务恢复，文件已保留…',upload);
      await waitForRetry(Math.min(2400,Math.max(0,deadline - performance.now())),signal);
    }
    if (!signal.aborted) uploadError('上传服务暂时无法连接，文件尚未发送。请稍后再次点击上传。',status);
    return false;
  }
  function finishTransfer(accepted = false) {
    transfer = null;
    busy(submit,accepted);
    lockFiles(accepted);
    progress.hidden = true;
  }
  function lockFiles(state) {
    for (const control of [fileInput,companion,pairButton,singleButton]) control.disabled = state;
  }
  function showFiles() {
    pairButton.setAttribute('aria-pressed',String(paired));
    singleButton.setAttribute('aria-pressed',String(!paired));
    find('[data-pair-hint]',upload).hidden = !paired;
    const singleHint = find('[data-single-hint]',upload);
    if (singleHint) singleHint.hidden=paired;
    upload.classList.toggle('dual',paired);
    zones[1].hidden = !paired;
    fileInput.accept = paired ? '.pptx,.pdf' : '.pptx,.ppt,.pdf';
    fileInput.setAttribute('aria-label',paired?'选择 PPTX 讲稿':'选择演示文件');
    zones.forEach((zone,i) => {
      const selected = i ? pdf : primary;
      const label = !paired ? '选择或拖入文件' : i ? 'PDF 画面' : 'PPTX 讲稿';
      find('[data-filename]',zone).textContent = selected?.name || label;
      const detail = find('[data-file-details]',zone);
      zone.classList.toggle('has-file',Boolean(selected));
      detail.hidden = !selected && !paired;
      detail.textContent = selected ? (paired ? label+' · ' : '') +
        (selected.size < 1000000 ? Math.ceil(selected.size/1000) + ' KB' : (selected.size/1000000).toFixed(1) + ' MB') +
        (paired ? '' : ' · 点击更换文件') : '点击选择或拖入';
    });
    message('',upload);
  }
  function selectFiles(list,index) {
    if (transfer || !list.length) return;
    const files = [...list];
    const note = files.find(f=>/\.pptx$/i.test(f.name));
    const image = files.find(f=>/\.pdf$/i.test(f.name));
    if (files.length === 2 && note && image) {
      primary=note; pdf=image; paired=true;
    } else if (files.length !== 1 || (paired && !note && !image)) {
      message('双文件需要一份 PPTX 和一份 PDF。',upload,true); return;
    } else if (paired && image) pdf=image;
    else if (paired && index===1) { message('请在这里选择 PDF 画面。',upload,true); return; }
    else primary=files[0];
    showFiles();
  }
  pairButton.onclick = () => {
    if (paired) return;
    if (/\.pdf$/i.test(primary?.name)) { pdf=primary; primary=null; }
    if (!/\.pptx$/i.test(primary?.name)) primary=null;
    paired=true; showFiles();
  };
  singleButton.onclick = () => {
    if (!primary) primary=pdf;
    pdf=null; paired=false; showFiles();
  };
  zones.forEach((zone,index)=>{
    const input = find('input',zone);
    input.onchange = () => {selectFiles(input.files,index); input.value='';};
    zone.addEventListener('dragover',event => {
      event.preventDefault();
      if (!transfer) zone.classList.add('dragging');
    });
    zone.addEventListener('dragleave',()=>zone.classList.remove('dragging'));
    zone.addEventListener('drop',event => {
      event.preventDefault(); zone.classList.remove('dragging');
      selectFiles(event.dataTransfer.files,index);
    });
  });
  dialog.addEventListener('close',() => {
    if (transfer) transfer.abort();
    finishTransfer();
    upload.reset();
    progress.hidden = true;
    paired=false; primary=pdf=null; showFiles();
  });
  upload.addEventListener('submit',async event => {
    event.preventDefault();
    if (transfer || submit.disabled) return;
    const file = primary;
    if (paired && (!file?.size || !/\.pptx$/i.test(file.name) || !pdf?.size || file.size+pdf.size>250000000)) {
      message('请选择同一份稿件的 PPTX 和 PDF，两份合计不超过 250 MB。',upload,true); return;
    }
    if (!file?.size || file.size > 250000000 || !/\.(pptx?|pdf)$/i.test(file.name)) {
      message('请选择不超过 250 MB 的 PPTX、PPT 或 PDF。',upload,true);
      return;
    }
    const payload = paired ? new Blob([file,pdf],{type:'application/octet-stream'}) : file;
    const query = new URLSearchParams({filename:file.name,size:String(payload.size)});
    if (paired) query.set('pdf_size',String(pdf.size));
    if (upload.dataset.replaces) query.set('replaces',upload.dataset.replaces);
    const attempt = transfer = new AbortController();
    busy(submit,true);
    lockFiles(true);
    message('正在连接上传服务…',upload);
    const ready = await readyToUpload(attempt.signal);
    if (attempt !== transfer || attempt.signal.aborted) return;
    if (!ready) { finishTransfer(); return; }
    const xhr = new XMLHttpRequest();
    let accepted = false;
    xhr.open('POST',(paired?'/api/decks/paired?':'/api/decks?')+query);
    xhr.setRequestHeader('Accept','application/json');
    attempt.signal.addEventListener('abort',() => xhr.abort(),{once:true});
    progress.hidden = false;
    progress.value = 0;
    message('正在上传…',upload);
    // A large file may take minutes on a tethered connection. Bound only
    // time without progress and never resend a possibly committed request.
    let stall, lastPercent = 0;
    function watchTransfer() {
      clearTimeout(stall);
      stall = setTimeout(() => {
        if (transfer !== attempt || xhr.readyState === XMLHttpRequest.DONE) return;
        xhr.abort();
        uploadError('上传长时间没有进展，未收到确认。请先查看文件库，再决定是否重试。',0,'library');
      },90000);
    }
    xhr.upload.onprogress = event => {
      watchTransfer();
      if (event.lengthComputable) {
        progress.value = event.loaded / event.total * 100;
        if (event.loaded === event.total) message('文件已发送，正在等待服务器确认…',upload);
        else if (progress.value >= lastPercent + 5) {
          lastPercent = Math.floor(progress.value);
          message('正在上传 · ' + lastPercent + '%',upload);
        }
      }
    };
    xhr.onload = () => {
      accepted = handleUploadResponse(xhr);
    };
    xhr.onerror = () => uploadError('连接中断，未收到上传确认。请恢复网络后先查看文件库，再决定是否重试。',0,'library');
    xhr.ontimeout = () => uploadError('等待服务器确认超时，请先查看文件库，再决定是否重试。',0,'library');
    xhr.onloadend = () => {
      clearTimeout(stall);
      if (attempt === transfer) finishTransfer(accepted);
    };
    watchTransfer();
    xhr.send(payload);
  });
  window.addEventListener('pageshow',event => {
    if (event.persisted && !transfer && submit.disabled) dialog.close();
  });
}

function updateConversionBadge(container, data) {
  const badge = find('[data-conversion-badge]',container);
  badge.className = 'badge s-' + data.status;
  badge.textContent = data.label;
}

const libraryResults = find('[data-library-results]');
if (libraryResults) {
  const notice = find('[data-library-notice]');
  const listSearch = find('[data-library-search]');
  const filter = find('[data-library-filter]');
  const total = find('[data-library-total]');
  const recent = find('[data-resume-slot]');
  const dismissedKey = 'mujian-hidden-presentation';
  function restoreRecentPreference() {
    const banner = find('[data-recent]',recent);
    if (!banner) return;
    try { banner.hidden = localStorage.getItem(dismissedKey) === banner.dataset.recent; } catch {}
  }
  restoreRecentPreference();
  recent.addEventListener('click',event => {
    if (!event.target.closest('[data-hide-recent]')) return;
    const banner = find('[data-recent]',recent);
    try { localStorage.setItem(dismissedKey,banner.dataset.recent); } catch {}
    banner.hidden = true;
    message('已隐藏快捷入口，仍可在放映记录中继续。');
    find('[data-library-filter]').focus({preventScroll:true});
  });
  filter.addEventListener('change',() => filter.form.requestSubmit());
  function setTotal(value) {
    total.dataset.matched = String(value);
    total.textContent = value + ' 份文件';
  }
  const layoutSwitch = find('.workspace-layout-switch');
  const choices = all('[data-layout-choice]',layoutSwitch);
  const layoutKey = 'mujian-library-view';
  function chooseLayout(layout) {
    libraryResults.dataset.layout = layout;
    choices.forEach(button => {
      button.setAttribute('aria-pressed',String(button.dataset.layoutChoice === layout));
    });
  }
  let rememberedLayout;
  try { rememberedLayout = localStorage.getItem(layoutKey); } catch {}
  chooseLayout(['list','grid'].includes(rememberedLayout) ? rememberedLayout :
    (matchMedia('(max-width:590px)').matches ? 'list' : 'grid'));
  layoutSwitch.hidden = !find('.file-row',libraryResults);
  layoutSwitch.addEventListener('click',event => {
    const button = event.target.closest('[data-layout-choice]');
    if (!button || button.getAttribute('aria-pressed') === 'true') return;
    const layout = button.dataset.layoutChoice;
    chooseLayout(layout);
    try { localStorage.setItem(layoutKey,layout); } catch {}
    if (matchMedia('(prefers-reduced-motion: no-preference)').matches)
      libraryResults.animate?.([{opacity:.55,transform:'translateY(4px)'},{opacity:1,transform:'none'}],
        {duration:180,easing:'ease-out'});
  });
  const inProgress = status => status === 'queued' || status === 'processing';
  const rowsToCheck = () => all('[data-deck-id]',libraryResults).filter(row =>
    inProgress(row.dataset.status) || (checkFailed && row.dataset.status === 'failed'));
  function revision() {
    try { return sessionStorage.getItem(libraryRevisionKey); } catch { return null; }
  }
  let knownRevision = revision(), refreshList = false, checkFailed = false, suspended = false;
  let timer, active = null, delay = 4000;
  function inform(value, login = false) {
    notice.hidden = !value;
    if (notice.textContent === value && !login) return;
    notice.textContent = value;
    if (login) {
      const link = document.createElement('a');
      link.href = '/login?' + new URLSearchParams({next:location.pathname+location.search});
      link.textContent = '重新登录';
      notice.append(' ',link);
    }
  }
  function updateRow(row, data) {
    if (!data) {
      row.remove();
      setTotal(Math.max(0,Number(total.dataset.matched)-1));
      if (filter.value !== 'all') refreshList = true;
      return;
    }
    if (row.dataset.status === data.status && find('[data-conversion-badge]',row).textContent === data.label) return;
    if (filter.value !== 'all' && !(filter.value === 'busy' && inProgress(data.status))) refreshList = true;
    row.dataset.status = data.status;
    updateConversionBadge(row,data);
    if (data.status === 'ready') {
      const template = find('template[data-when-ready]',row);
      if (!template) { refreshList = true; return; }
      const controls = document.importNode(template.content,true);
      find('.cover',row).append(find('img[data-cover]',controls));
      template.replaceWith(controls);
      checkCovers(row);
      row.classList.add('just-ready');
    }
  }
  function stop() {
    clearTimeout(timer);
    active?.abort();
    active = null;
  }
  function schedule(ms) {
    clearTimeout(timer);
    if (!active && !suspended && !document.hidden &&
        (refreshList || rowsToCheck().length)) timer = setTimeout(poll,ms);
  }
  async function poll() {
    const rows = rowsToCheck(), reloadList = refreshList;
    if (active || suspended || document.hidden || (!rows.length && !reloadList)) return;
    const controller = active = new AbortController();
    const timeout = setTimeout(() => controller.abort(),10000);
    let pauseForLogin = false;
    try {
      const url = reloadList ? location.pathname + location.search :
        '/api/decks/status?' + new URLSearchParams({ids:rows.map(row => row.dataset.deckId).join(',')});
      const response = await fetch(url,{cache:'no-store',credentials:'same-origin',signal:controller.signal});
      if (controller !== active) return;
      if (response.status === 401 || response.status === 403 ||
          (response.redirected && new URL(response.url).pathname === '/login')) {
        inform('当前登录无法更新文件状态。',true);
        pauseForLogin = true;
        return;
      }
      if (!response.ok) throw Error();
      if (reloadList) {
        const doc = new DOMParser().parseFromString(await response.text(),'text/html');
        if (controller !== active) return;
        const next = find('[data-library-results]',doc);
        if (!next) throw Error();
        libraryResults.replaceChildren(...Array.from(next.childNodes,node => document.importNode(node,true)));
        checkCovers(libraryResults);
        layoutSwitch.hidden = !find('.file-row',libraryResults);
        const capacity = find('[data-library-capacity]',doc);
        if (capacity) find('[data-library-capacity]').replaceWith(document.importNode(capacity,true));
        const slot = find('[data-resume-slot]',doc);
        if (slot) {
          recent.replaceChildren(...Array.from(slot.childNodes,node => document.importNode(node,true)));
          restoreRecentPreference();
        }
        const matched = find('[data-library-total]',doc);
        if (matched) setTotal(Number(matched.dataset.matched));
        if (!listSearch.contains(document.activeElement) && !find('input[type=search]',listSearch).value)
          listSearch.hidden = find('[data-library-search]',doc).hidden;
        knownRevision = revision();
        uploadedHere = refreshList = checkFailed = false;
      } else {
        const data = await response.json();
        if (controller !== active) return;
        if (!Array.isArray(data?.decks) || !data.decks.every(d => d && typeof d.id === 'string' &&
            typeof d.status === 'string' && typeof d.label === 'string')) throw Error();
        const found = new Map(data.decks.map(d => [d.id,d]));
        rows.forEach(row => updateRow(row,found.get(row.dataset.deckId)));
        checkFailed = false;
        if (!find('[data-deck-id]',libraryResults)) {
          layoutSwitch.hidden = true;
          const empty = document.createElement('p'), link = document.createElement('a');
          empty.className = 'empty'; empty.textContent = '当前页的文件已不可用。';
          link.href = location.pathname + location.search; link.textContent = '重新查看文件库';
          empty.append(' ',link); find('.list-panel',libraryResults)?.replaceWith(empty);
        }
      }
      inform('');
      delay = refreshList ? 0 : 4000;
    } catch {
      if (controller !== active) return;
      inform('暂时无法更新文件状态，稍后将自动重试。');
      delay = Math.min(30000,delay * 2);
    } finally {
      clearTimeout(timeout);
      if (controller === active) {
        active = null;
        if (!pauseForLogin) schedule(delay);
      }
    }
  }
  document.addEventListener('visibilitychange',() => {
    if (document.hidden) stop();
    else { checkFailed = true; schedule(0); }
  });
  // A LAN-only browser can report "offline" while the NAS is reachable.
  // Back off on actual request failures, and promptly recheck a changed link.
  window.addEventListener('offline',() => { stop(); schedule(1500); });
  window.addEventListener('online',() => { stop(); delay = 4000; checkFailed = true; schedule(0); });
  window.addEventListener('pagehide',() => { suspended = true; stop(); });
  window.addEventListener('pageshow',event => {
    if (!event.persisted) return;
    suspended = false;
    stop();
    refreshList = uploadedHere || knownRevision !== revision() || !!find('[data-recent]',recent);
    checkFailed = true;
    schedule(0);
  });
  schedule(1500);
}

const pending = find('[data-poll]');
if (pending) {
  let timer, delay = 2200, active, stopped = false;
  const hint = find('.muted',pending), initial = hint.textContent;
  function stopChecking() {
    clearTimeout(timer);
    active?.abort();
    active = null;
  }
  function schedule(ms) {
    clearTimeout(timer);
    if (!document.hidden && !stopped) timer = setTimeout(status,ms);
  }
  async function status() {
    if (document.hidden || active || stopped) return;
    const controller = active = new AbortController();
    const limit = setTimeout(() => controller.abort(),10000);
    try {
      const response = await fetch(pending.dataset.poll,{cache:'no-store',credentials:'same-origin',signal:controller.signal});
      if (controller !== active) return;
      if ([401,403,404].includes(response.status)) { stopped = true; location.reload(); return; }
      if (!response.ok) throw Error();
      const data = await response.json();
      if (controller !== active) return;
      if (data.status === 'ready' || data.status === 'failed') { stopped = true; location.reload(); return; }
      if (!['queued','processing'].includes(data.status)) throw Error();
      find('[data-poll-label]',pending).textContent = data.label;
      updateConversionBadge(find('.detail-trail'),data);
      hint.textContent = initial;
      delay = 3000;
    } catch {
      if (controller !== active) return;
      hint.textContent = '暂时无法连接服务器。会自动重试，无需再次上传。';
      delay = Math.min(30000,delay*2);
    } finally {
      clearTimeout(limit);
      if (controller === active) {
        active = null;
        schedule(delay);
      }
    }
  }
  function resumeChecking() { stopChecking(); delay = 2200; schedule(0); }
  document.addEventListener('visibilitychange',() => document.hidden ? stopChecking() : resumeChecking());
  window.addEventListener('pagehide',stopChecking);
  window.addEventListener('pageshow',event => { if (event.persisted) resumeChecking(); });
  window.addEventListener('online',resumeChecking);
  schedule(delay);
}
