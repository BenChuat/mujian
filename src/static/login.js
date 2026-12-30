'use strict';

const loginTabs = all('.login-tabs [role=tab]');
const passwordLogin = find('#password-login form');
const codeLogin = find('#code-login form');
const codeEmail = codeLogin.elements.email;
const codeField = codeLogin.elements.code;
const sendCode = find('[data-send-code]', codeLogin);
const codeSubmit = find('[type=submit]', codeLogin);
const scope = codeLogin.elements.scope?.value;
const storageKey = 'ppt-login-code-' + (scope || 'user');
const cooldowns = new Map();
let sendingCode = false;
let countdownTimer;
const mailKey = () => codeEmail.value.trim().toLowerCase();

function selectMethod(tab) {
  const identifier = passwordLogin.elements.identifier;
  if (tab.id === 'code-tab' && !codeEmail.value && identifier.value.includes('@'))
    codeEmail.value = identifier.value.trim();
  if (tab.id === 'password-tab' && !identifier.value && codeEmail.value)
    identifier.value = codeEmail.value.trim();
  for (const option of loginTabs) {
    const selected = option === tab;
    option.tabIndex = selected ? 0 : -1;
    option.setAttribute('aria-selected', String(selected));
    document.getElementById(option.getAttribute('aria-controls')).hidden = !selected;
  }
  updateCountdown();
}
for (const tab of loginTabs) {
  tab.addEventListener('click', () => selectMethod(tab));
  tab.addEventListener('keydown', event => {
    let next;
    if (event.key === 'ArrowLeft' || event.key === 'ArrowRight') next = loginTabs.find(other => other !== tab);
    else if (event.key === 'Home') next = loginTabs[0];
    else if (event.key === 'End') next = loginTabs[loginTabs.length - 1];
    if (next) {
      event.preventDefault();
      selectMethod(next);
      next.focus();
    }
  });
}

function rememberCooldown(email, seconds) {
  const until = Date.now() + seconds * 1000;
  cooldowns.set(email, until);
  // Only the last request in this tab survives a refresh. Never store the code.
  try { sessionStorage.setItem(storageKey, JSON.stringify({email, until})); } catch {}
}
function updateCountdown() {
  clearTimeout(countdownTimer);
  const email = mailKey();
  const until = cooldowns.get(email) || 0;
  const seconds = Math.max(0, Math.ceil((until - Date.now()) / 1000));
  sendCode.disabled = sendingCode || seconds > 0;
  sendCode.textContent = sendingCode ? '发送中…' : seconds ? seconds + ' 秒后重发' : until ? '重新获取' : '获取验证码';
  if (seconds && !document.hidden && !find('#code-login').hidden)
    countdownTimer = setTimeout(updateCountdown, Math.min(1000, until - Date.now()));
}
try {
  const saved = JSON.parse(sessionStorage.getItem(storageKey));
  if (saved && typeof saved.email === 'string' && saved.email.length <= 254 && saved.until > Date.now() && saved.until <= Date.now() + 86400000) {
    cooldowns.set(saved.email, saved.until);
    if (!find('.login-tabs').hidden && !passwordLogin.elements.identifier.value && !codeEmail.value) {
      codeEmail.value = saved.email;
      selectMethod(find('#code-tab'));
    }
  } else sessionStorage.removeItem(storageKey);
} catch {}

codeEmail.addEventListener('input', () => {
  codeField.value = '';
  message('', codeLogin);
  updateCountdown();
});
document.addEventListener('visibilitychange', updateCountdown);
window.addEventListener('pageshow', updateCountdown);
sendCode.addEventListener('click', async () => {
  if (sendingCode || codeLogin.dataset.pending || !codeEmail.reportValidity()) return;
  const email = mailKey();
  if ((cooldowns.get(email) || 0) > Date.now()) return updateCountdown();
  sendingCode = true;
  codeSubmit.disabled = true;
  message('', codeLogin);
  updateCountdown();
  try {
    const values = scope ? {email, scope} : {email};
    const result = await request('/api/auth/login-code/request', 'POST', values);
    rememberCooldown(email, Number(result.retry_after) || 60);
    if (mailKey() === email) {
      codeField.value = '';
      message(result.message || '请在邮箱中查看登录验证码。', codeLogin);
      if (!find('#code-login').hidden) codeField.focus();
    }
  } catch (error) {
    if (error.response?.status === 429)
      rememberCooldown(email, Number(error.response.headers.get('Retry-After')) || 60);
    if (mailKey() === email) message(error.message, codeLogin, true);
  } finally {
    sendingCode = false;
    codeSubmit.disabled = false;
    updateCountdown();
  }
});
