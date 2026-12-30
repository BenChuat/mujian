'use strict';

const profileForm = find('[data-profile]');
const username = profileForm.elements.username;
let originalUsername = username.value;
const fileInput = profileForm.elements.avatar_file;
const avatarBox = find('.avatar-preview', profileForm);
const savedImage = find('[data-avatar-saved]', avatarBox);
const canvas = find('[data-avatar-canvas]', avatarBox);
const initial = find('[data-avatar-initial]', avatarBox);
const restore = find('[data-avatar-default]', profileForm);
const saveProfile = find('button[type=submit]', profileForm);
let hasCustom = profileForm.dataset.custom === '1';
const palette = ['#315B67', '#675083', '#35654A', '#915335', '#425B8A', '#865267'];
initial.style.background = palette[Number(avatarBox.dataset.userId) % palette.length];

// undefined retains the saved avatar, null explicitly restores the default.
let avatar, selection = 0, reading = false;
let savedImageFailed = false;
function preview() {
  const name = username.value.trim().normalize('NFKC') || originalUsername;
  initial.textContent = Array.from(name)[0] || '';
  savedImage.hidden = savedImageFailed || avatar !== undefined || (!hasCustom && name !== originalUsername);
  canvas.hidden = !avatar;
  restore.hidden = avatar === null || (!hasCustom && !avatar);
}
savedImage.addEventListener('error', () => { savedImageFailed = true; preview(); });
if (savedImage.complete && !savedImage.naturalWidth) savedImageFailed = true;
preview();

function checkName() {
  const name = username.value.normalize('NFKC').trim();
  const length = Array.from(name).length;
  const valid = length >= 2 && length <= 32 && /[\p{L}\p{N}]/u.test(name) &&
    !/^\p{M}/u.test(name) && /^[\p{L}\p{M}\p{N}._-]+$/u.test(name);
  username.setCustomValidity(valid ? '' : '请输入 2–32 个字符，可使用中英文、数字、点、短横线和下划线。');
  return name;
}
username.addEventListener('input', () => { checkName(); preview(); });

async function cropAvatar(file, attempt) {
  if (!file.size || file.size > 2 * 1024 * 1024) throw Error('请选择 2 MB 以内的头像图片。');
  if (!['image/png', 'image/jpeg', 'image/webp'].includes(file.type))
    throw Error('请选择 JPG、PNG 或 WebP 图片。');
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    if (attempt !== selection) return;
    const side = Math.min(image.naturalWidth, image.naturalHeight);
    const ctx = canvas.getContext('2d', {willReadFrequently:true});
    ctx.clearRect(0, 0, 128, 128);
    ctx.drawImage(image, (image.naturalWidth - side) / 2, (image.naturalHeight - side) / 2,
      side, side, 0, 0, 128, 128);
    const pixels = ctx.getImageData(0, 0, 128, 128).data;
    let binary = '';
    for (let start = 0; start < pixels.length; start += 4096)
      binary += String.fromCharCode(...pixels.subarray(start, start + 4096));
    avatar = {format:'rgba8', width:128, height:128, data:btoa(binary)};
  } catch {
    throw Error('暂时无法读取这张图片，请选择其他 JPG、PNG 或 WebP 图片。');
  } finally {
    URL.revokeObjectURL(url);
  }
}

fileInput.addEventListener('change', async () => {
  const file = fileInput.files[0];
  if (!file) return;
  const attempt = ++selection;
  reading = true;
  busy(saveProfile, true);
  message('正在准备头像…', profileForm);
  try {
    await cropAvatar(file, attempt);
    if (attempt === selection) message('', profileForm);
  } catch (error) {
    if (attempt === selection) message(error.message, profileForm, true);
  } finally {
    if (attempt === selection) {
      reading = false;
      fileInput.value = '';
      busy(saveProfile, false);
      preview();
    }
  }
});
restore.addEventListener('click', () => {
  selection++;
  reading = false;
  avatar = null;
  fileInput.value = '';
  busy(saveProfile, false);
  message('', profileForm);
  preview();
  fileInput.focus();
});

profileForm.addEventListener('submit', async event => {
  event.preventDefault();
  if (reading || profileForm.dataset.pending) return;
  const name = checkName();
  if (!profileForm.reportValidity()) return;
  const values = {username:name, next:profileForm.elements.next.value};
  if (avatar !== undefined) values.avatar = avatar;
  profileForm.dataset.pending = '1';
  busy(saveProfile, true);
  fileInput.disabled = restore.disabled = true;
  username.readOnly = true;
  message('', profileForm);
  try {
    const result = await request('/api/profile', 'POST', values);
    if (location.pathname !== '/profile' || result.redirect !== '/profile') {
      location.replace(result.redirect);
      return;
    }
    originalUsername = username.value = result.username;
    avatar = undefined;
    hasCustom = result.avatar_custom;
    profileForm.dataset.custom = hasCustom ? '1' : '0';
    savedImageFailed = false;
    savedImage.src = result.avatar_url;
    const identity = find('.account-identity');
    const thumbnail = new URL(result.avatar_url, location.origin);
    thumbnail.searchParams.set('size', 'small');
    const thumbnailImage = find('[data-avatar-thumb]', identity);
    thumbnailImage.hidden = false;
    thumbnailImage.src = thumbnail.href;
    find('[data-account-name]', identity).textContent = result.username;
    find('[data-avatar-fallback]', identity).textContent = Array.from(result.username)[0].toUpperCase();
    const loginHint = find('[data-change-password] [name=identifier]');
    loginHint.value = loginHint.defaultValue = result.username;
    preview();
    message('个人资料已保存。', profileForm);
  } catch (error) {
    message(error.message, profileForm, true);
  } finally {
    delete profileForm.dataset.pending;
    busy(saveProfile, false);
    fileInput.disabled = restore.disabled = username.readOnly = false;
  }
});

const passwordForm = find('[data-change-password]');
if (passwordForm) {
  const confirmation = passwordForm.elements.confirm_password;
  const sendCode = find('[data-password-code-send]', passwordForm);
  const submitPassword = find('[type=submit]', passwordForm);
  const codeField = passwordForm.elements.code;
  const storageKey = 'ppt-password-code-until-' + avatarBox.dataset.userId;
  let until = 0, timer, sending = false;
  try { until = Number(sessionStorage.getItem(storageKey)) || 0; } catch {}
  if (until > Date.now() + 86400000) until = 0;
  function countdown() {
    clearTimeout(timer);
    const seconds = Math.max(0, Math.ceil((until - Date.now()) / 1000));
    sendCode.disabled = sending || seconds > 0;
    sendCode.textContent = sending ? '发送中…' : seconds ? seconds + ' 秒后重发' : until ? '重新获取' : '获取验证码';
    if (seconds && !document.hidden) timer = setTimeout(countdown, Math.min(1000, until - Date.now()));
  }
  function startCooldown(seconds) {
    until = Date.now() + 1000 * Math.max(1, Math.min(86400, Number(seconds) || 60));
    try { sessionStorage.setItem(storageKey, String(until)); } catch {}
  }
  sendCode.addEventListener('click', async () => {
    if (sending || passwordForm.dataset.pending || until > Date.now()) return;
    sending = true;
    submitPassword.disabled = true;
    message('', passwordForm);
    countdown();
    try {
      const result = await request('/api/profile/password/code', 'POST', {});
      startCooldown(result.retry_after);
      codeField.value = '';
      message(result.message || '验证码已发送至绑定邮箱。', passwordForm);
      codeField.focus();
    } catch (error) {
      if (error.response?.status === 429) startCooldown(error.response.headers.get('Retry-After'));
      message(error.message, passwordForm, true);
    } finally {
      sending = false;
      submitPassword.disabled = false;
      countdown();
    }
  });
  countdown();
  document.addEventListener('visibilitychange', countdown);
  window.addEventListener('pageshow', countdown);
  function checkConfirmation() {
    confirmation.setCustomValidity(confirmation.value && confirmation.value !== passwordForm.elements.new_password.value
      ? '两次输入的新密码不同，请重新确认。' : '');
  }
  passwordForm.addEventListener('input', checkConfirmation);
  passwordForm.addEventListener('submit', event => {
    checkConfirmation();
    if (sending || !passwordForm.reportValidity()) {
      event.preventDefault();
      event.stopPropagation();
    }
  });
}
