'use strict';
const form = document.querySelector('#setup'), fields = form.elements;
const sections = Array.from(form.querySelectorAll('section')), steps = document.querySelectorAll('li');
const el = id => document.getElementById(id);
let current = 0, existing = false, busy = false;

function report(message = '') {
  el('error').hidden = !message;
  el('error').textContent = message;
}
function paint(focus = true) {
  sections.forEach((section, i) => { section.hidden = current !== i; });
  steps.forEach((item, i) => {
    item.classList.toggle('past', current > i);
    if (i === current) item.setAttribute('aria-current','step');
    else item.removeAttribute('aria-current');
  });
  report();
  el('count').textContent = current === 3 ? '已完成' : '0' + (current + 1) + ' / 03';
  form.querySelector('progress').value = Math.min(3,current + 1);
  el('back').hidden = !current || current === 3;
  el('next').hidden = current === 3;
  el('next').textContent = current === 2 ? '启用站点 →' : '下一步 →';
  if (focus) sections[current].querySelector('h2').focus();
}
function updateMail() {
  const disabled = !fields.mail.checked;
  el('mail-options').disabled = el('mail-options').hidden = fields.signup.disabled = disabled;
  if (disabled) fields.signup.checked = false;
  el('signup-note').textContent = disabled ? '需先开启邮件服务。关闭时由管理员创建账号。' : '注册后需验证邮箱。请确保发信设置正确。';
}
function review() {
  const list = el('review');
  list.replaceChildren();
  for (const [label, value] of [
    ['站点名称', fields.name.value], ['访问地址', fields.url.value],
    ['管理员', existing ? '保留原账号' : fields.email.value],
    ['公共作品', fields.gallery.checked ? '开启，先审核' : '关闭'],
    ['新账号', fields.signup.checked ? '邮箱验证注册' : '管理员创建'],
    ['邮件服务', fields.mail.checked ? fields.smtpHost.value : '未启用'],
    ['总容量', fields.siteGB.value + ' GB'], ['个人默认', fields.userGB.value + ' GB']
  ]) {
    const k = document.createElement('dt'), v = document.createElement('dd');
    k.textContent = label;
    v.textContent = value;
    list.append(k, v);
  }
}
async function ready(target) {
  el('open').href = target + '/login';
  if (new URL(target).origin !== location.origin) {
    el('ready').textContent = '请确认已配置好 HTTPS 和反向代理，再打开 ' + target;
    el('open').hidden = false;
    return;
  }
  for (let i = 0; i < 45; i++) {
    if (i === 10) el('ready').textContent = '设置已保存。服务正在启动，首次加载可能需要一点时间。';
    await new Promise(resolve => setTimeout(resolve, Math.min(2100, 500 + i*105)));
    try {
      const reply = await fetch('/healthz', {cache:'no-store'});
      if (reply.ok && (await reply.json()).status === 'ok') {
        el('ready').textContent = '已启用。登录后即可上传文稿。';
        el('open').hidden = false;
        el('open').focus();
        return;
      }
    } catch (_) { /* the installer hands over the port to the application */ }
  }
  report('设置已保存。若登录页还未打开，请稍后重试，或检查容器日志。');
  el('open').hidden = false;
}
el('copy').addEventListener('click', async () => {
  const text = document.querySelector('code');
  try {
    await navigator.clipboard.writeText(text.textContent);
    el('copy').textContent = '已复制';
  } catch (_) {
    const range = document.createRange();
    range.selectNodeContents(text);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
    el('copy').textContent = '请复制';
  }
});
fields.mail.addEventListener('change', updateMail);
fields.smtpSecurity.addEventListener('change', () => { fields.smtpPort.value = fields.smtpSecurity.value === 'ssl' ? 465 : 587; });
fields.url.value = location.origin;
function urlHint() {
  el('url-note').textContent = /^http:\/\/(127\.0\.0\.1|localhost)(:|\/|$)/i.test(fields.url.value)
    ? '本机体验地址，无法连接手机。跨设备请填写反向代理提供的 HTTPS 地址。'
    : '使用两台设备都能访问的 HTTPS 地址，可包含端口。';
}
fields.url.addEventListener('input', urlHint);
urlHint();
el('back').onclick = () => { if (!busy && current) { current--; paint(); } };
form.addEventListener('submit', async event => {
  event.preventDefault();
  if (busy || current >= 3) return;
  fields.confirm.setCustomValidity(fields.password.value === fields.confirm.value ? '' : '两次密码不一致');
  fields.userGB.max = fields.siteGB.value;
  fields.url.setCustomValidity('');
  try {
    const url = new URL(fields.url.value);
    if (url.pathname !== '/' || url.search || url.hash || url.username || url.password ||
        !(url.protocol === 'https:' || url.protocol === 'http:' && ['localhost','127.0.0.1'].includes(url.hostname))) throw Error();
    fields.url.value = url.origin;
  } catch (_) { fields.url.setCustomValidity('请填写 HTTPS 地址或本机回环地址，不含路径。'); }
  for (const input of sections[current].querySelectorAll('input,select')) {
    if (!input.reportValidity()) return;
  }
  if (current < 2) {
    if (++current === 2) review();
    paint();
    return;
  }
  const data = Object.fromEntries(new FormData(form));
  delete data.confirm;
  for (const key of ['siteGB','userGB','smtpPort']) if (key in data) data[key] = Number(data[key]);
  for (const key of ['signup','gallery','mail']) data[key] = fields[key].checked;
  el('back').disabled = el('next').disabled = busy = true;
  el('next').textContent = '正在启用…';
  try {
    const response = await fetch('/setup', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)});
    const result = await response.json();
    if (!response.ok) {
      current = /SMTP|邮件|容量|端口/.test(result.detail) ? 1 : 0;
      paint();
      report(result.detail || '请核对设置。');
      return;
    }
    form.reset();
    current = 3;
    paint();
    await ready(result.url);
  } catch (_) {
    report('无法确认站点是否已启用。请刷新检查，不要重复提交。');
  } finally {
    el('back').disabled = el('next').disabled = busy = false;
    el('next').textContent = current === 2 ? '启用站点 →' : '下一步 →';
  }
});
paint(false);
fetch('/setup/status', {cache:'no-store'}).then(res => res.json()).then(data => {
  existing = data.existing;
  el('new-admin').disabled = el('new-admin').hidden = existing;
  el('keep').hidden = !existing;
}).catch(() => report('无法读取初始化状态，请检查安装服务并刷新。'));
