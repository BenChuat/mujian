const root = document.querySelector('[data-platform-dashboard]');
const one = selector => root.querySelector(selector);
const text = (selector, value) => { one(selector).textContent = value; };
const number = value => Number.isFinite(value) ? value.toLocaleString('zh-CN') : '—';
const unitSize = bytes => {
  if (!Number.isFinite(bytes)) return '—';
  const i = Math.min(4, Math.max(0, Math.floor(Math.log2(Math.max(1, bytes)) / 10)));
  return Number((bytes / 1024 ** i).toFixed(1)) + ' ' + ['B','KiB','MiB','GiB','TiB'][i];
};
const clock = stamp => Number.isFinite(stamp) ? new Date(stamp * 1000).toLocaleTimeString('zh-CN', {timeZone:'Asia/Shanghai', hour12:false}) : '—';
const tag = (type, value) => { const node = document.createElement(type); node.textContent = value; return node; };
const errorBox = one('[data-error]');
const daysField = one('#ov-days');
const seriesField = one('#ov-series');
let snapshot, onlinePage = 1, pending, refreshTimer, mapReady, renderMap;

function renderHost(h) {
  const diskUsed = Number.isFinite(h.disk_free_bytes) && h.disk_total_bytes > 0 ? (1 - h.disk_free_bytes / h.disk_total_bytes) * 100 : null;
  for (const [key, value, detail] of [
    ['cpu', h.cpu_percent, Number.isFinite(h.cpu_count) ? h.cpu_count + ' 核' : ''],
    ['io', h.io_wait_percent, ''],
    ['memory', h.memory_percent, [h.memory_used_bytes,h.memory_total_bytes].every(Number.isFinite) ? unitSize(h.memory_used_bytes) + ' / ' + unitSize(h.memory_total_bytes) : ''],
    ['disk', diskUsed, Number.isFinite(h.disk_free_bytes) ? '可用 ' + unitSize(h.disk_free_bytes) : ''],
  ]) {
    const complete = Number.isFinite(value), bar = one('[data-bar="' + key + '"]');
    bar.hidden = !complete;
    if (complete) bar.value = Math.max(0, Math.min(100, value));
    text('[data-host="' + key + '"]', [complete ? +value.toFixed(1) + '%' : '暂未采得', detail].filter(Boolean).join(' · '));
  }
  text('[data-load]', Array.isArray(h.load) && h.load.length === 3 && h.load.every(Number.isFinite)
    ? '平均负载（1 / 5 / 15 分钟）  ' + h.load.map(v => v.toFixed(2)).join(' / ') : '尚无平均负载数据');
  const totalHours = Math.floor(h.uptime_seconds / 3600);
  text('[data-uptime]', Number.isFinite(h.uptime_seconds) ? '已运行 ' + Math.floor(totalHours / 24) + ' 天 ' + totalHours % 24 + ' 小时' : '');
}

function renderResponses(samples = {}) {
  const panel = one('[data-responses]');
  const nav = samples.navigation;
  const slow = nav?.slow || 0;
  text('[data-response-note]', nav
    ? `${number(nav.count)} 次遥控翻页 · ${slow ? number(slow)+' 次超过 500 ms' : '均在 500 ms 内'}`
    : '暂无遥控翻页');
  panel.dataset.slow = slow ? 'yes' : 'no';
  for (const row of panel.querySelectorAll('[data-response]')) {
    const metric = samples[row.dataset.response];
    row.querySelector('strong').textContent = metric ? number(metric.p95) + ' ms' : '—';
    row.querySelector('small').textContent = metric ? '中位 ' + number(metric.p50) + ' ms · ' + number(metric.count) + ' 次' : '暂无样本';
  }
  if (panel.hidden && Object.keys(samples).length) panel.open = true;
  panel.hidden = false;
}

function renderService({backup, counts, responses}) {
  renderResponses(responses);
  const status = one('[data-backup]');
  const states = {ok:'已完成备份',failed:'备份失败',stale:'备份已超过 30 小时',unknown:'暂无备份信息'};
  status.dataset.state = backup?.state || 'unknown';
  text('[data-backup-label]', states[status.dataset.state] || states.unknown);
  const date = backup?.at && new Date(backup.at * 1000).toLocaleString('zh-CN', {
    timeZone:'Asia/Shanghai',hour12:false,month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'
  });
  text('[data-backup-info]', date
    ? (backup.state === 'failed' ? '上次尝试 ' : '最近快照 ') + date + ' · 每日 03:37 自动备份'
    : '尚未读取到本机备份结果');
  status.hidden = false;
  if (counts) for (const el of document.querySelectorAll('[data-count]')) el.textContent = number(counts[el.dataset.count]);
}

let storagePending = false, storageChecked = 0;
async function refreshStorage() {
  const box = document.querySelector('[data-storage]');
  if (!box || storagePending || Date.now() - storageChecked < 300000) return;
  storagePending = true;
  const controller = new AbortController(), timer = setTimeout(() => controller.abort(), 20000);
  try {
    const response = await fetch('/api/admin/storage', {signal:controller.signal,cache:'no-store'});
    if (!response.ok) throw Error();
    const {used,budget,at} = await response.json();
    const size = n => n >= 1e9 ? (n/1e9).toFixed(2) + ' GB' : (n/1e6).toFixed(1) + ' MB';
    const bar = box.querySelector('progress');
    bar.max = budget; bar.value = used; bar.hidden = false;
    box.querySelector('strong').textContent = size(used) + ' / ' + size(budget);
    box.querySelector('small').textContent = '核算于 ' + clock(at);
    document.querySelector('[data-storage-warning]').hidden = used < .9*budget;
    storageChecked = Date.now();
  } catch {
    if (!storageChecked) box.querySelector('strong').textContent = '暂时无法核算容量';
    box.querySelector('small').textContent = '稍后自动重试';
  } finally {
    storagePending = false;
    clearTimeout(timer);
  }
}

function renderTrend() {
  if (!snapshot) return;
  const rows = snapshot.activity.series, svg = one('[data-trend]'), key = seriesField.value;
  const cap = Math.max(1, ...rows.map(row => Number(row[key]) || 0));
  const width = 480, height = 118, step = width / Math.max(1, rows.length);
  svg.replaceChildren();
  for (const [index, row] of rows.entries()) {
    const rect = document.createElementNS('http://www.w3.org/2000/svg', 'rect');
    const value = Number(row[key]) || 0, plotHeight = height * value / cap;
    Object.entries({x:index * step + step * .13,y:height - plotHeight,width:step * .74,height:plotHeight,rx:2.5}).forEach(([name,n]) => rect.setAttribute(name,n));
    const title = document.createElementNS(svg.namespaceURI, 'title');
    title.textContent = row.label + ' · ' + seriesField.selectedOptions[0].text + ' ' + number(value);
    rect.append(title); svg.append(rect);
  }
  text('[data-axis-high]', number(cap));
  text('[data-first]', rows[0]?.label || ''); text('[data-last]', rows.length > 1 ? rows[rows.length-1].label : '');
  text('[data-trend-period]', '北京时间 · 按' + (snapshot.days === 1 ? '小时' : '日') + '统计');
  const start = snapshot.activity.started_at;
  text('[data-sampling-note]', (Number.isFinite(start)
    ? '活动采样始于 ' + new Date(start * 1000).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',hour12:false}) + '。'
    : '尚无设备活动采样。') + '首尾时段只计入所选范围内的数据。');
  svg.setAttribute('aria-label', seriesField.selectedOptions[0].text + '趋势。详细数值见下方各时段数据。');
  const tbody = one('[data-series-rows]');
  tbody.replaceChildren(...rows.map(row => {
    const tr = document.createElement('tr');
    [row.label,number(row.users),number(row.logins),number(row.samples)].forEach(v => tr.append(tag('td',v)));
    return tr;
  }));
}

function renderOnline(a) {
  const columns = ['用户','IP / 地域','客户端','最近活动'];
  one('[data-online-rows]').replaceChildren(...a.online.map(row => {
    const tr = document.createElement('tr');
    [row.username,[row.ip,row.region].filter(Boolean).join(' · '),row.client,clock(row.at)].forEach((value,index) => {
      const td = tag('td',value || '—'); td.dataset.label = columns[index]; tr.append(td);
    });
    return tr;
  }));
  onlinePage = a.online_page;
  text('[data-online-total]', number(a.online_total) + ' 条记录');
  text('[data-online-empty]', a.online.length ? '' : '近 5 分钟没有在线设备。');
  text('[data-page]', onlinePage + ' / ' + a.online_pages);
  one('[data-prev]').disabled = onlinePage <= 1; one('[data-next]').disabled = onlinePage >= a.online_pages;
  one('[data-online-pager]').hidden = a.online_pages <= 1;
}
function scheduleRefresh() {
  clearTimeout(refreshTimer);
  if (!document.hidden) refreshTimer = setTimeout(refresh, 30000);
}
async function refresh() {
  clearTimeout(refreshTimer);
  pending?.abort();
  const controller = new AbortController();
  pending = controller;
  const deadline = setTimeout(() => controller.abort(), 15000);
  one('[data-refresh]').setAttribute('aria-busy','true');
  try {
    const params = new URLSearchParams({days:daysField.value,online_page:onlinePage});
    const response = await fetch('/api/admin/overview?' + params,{signal:controller.signal,cache:'no-store',credentials:'same-origin'});
    if (!response.ok) throw Error([401,403].includes(response.status) ? '登录已失效，请重新登录管理员账号。' : '暂时无法读取概览，可稍后刷新。');
    const result = await response.json();
    if (pending !== controller) return;
    snapshot = result;
    for (const node of root.querySelectorAll('[data-metric]')) node.textContent = number(snapshot.activity[node.dataset.metric]);
    text('[data-updated]', '更新于 ' + clock(snapshot.updated_at) + '（北京时间）');
    renderHost(snapshot.host); renderService(snapshot); renderTrend(); renderOnline(snapshot.activity);
    refreshStorage();
    if (renderMap) renderMap(snapshot.activity);
    errorBox.hidden = true;
  } catch (error) {
    if (pending !== controller) return;
    errorBox.textContent = controller.signal.aborted ? '读取超时，将自动重试。' :
      error.message === 'Failed to fetch' ? '网络暂时不可用，可稍后刷新。' : error.message;
    errorBox.hidden = false;
  } finally {
    clearTimeout(deadline);
    if (pending === controller) { pending = null; one('[data-refresh]').removeAttribute('aria-busy'); scheduleRefresh(); }
  }
}
async function activateMap() {
  if (mapReady) return;
  mapReady = true;
  try {
    const {createActivityMap} = await import('./admin-overview-map.js');
    renderMap = createActivityMap(one('.ov-geo'));
    if (snapshot) renderMap(snapshot.activity);
  } catch {
    mapReady = false;
    text('[data-map-status]', '地图资源暂时不可用，可点击刷新重试。');
  }
}
if ('IntersectionObserver' in window) {
  const observer = new IntersectionObserver(entries => {
    if (entries.some(entry => entry.isIntersecting)) { activateMap(); observer.disconnect(); }
  }, {rootMargin:'160px'});
  observer.observe(one('.ov-geo'));
} else activateMap();
one('.ov-geo').addEventListener('focusin',activateMap);
one('[data-refresh]').addEventListener('click',() => { if (one('.ov-geo').getBoundingClientRect().top < innerHeight + 160) activateMap(); refresh(); });
daysField.addEventListener('change',() => { onlinePage=1; refresh(); });
seriesField.addEventListener('change', () => {
  renderTrend();
  if (matchMedia('(prefers-reduced-motion: no-preference)').matches)
    one('[data-trend]').animate?.([{opacity:.3}, {opacity:1}], {duration:180, easing:'ease-out'});
});
one('[data-prev]').addEventListener('click',() => { if (onlinePage > 1) { onlinePage--; refresh(); } });
one('[data-next]').addEventListener('click',() => { if (onlinePage < snapshot.activity.online_pages) { onlinePage++; refresh(); } });
document.addEventListener('visibilitychange',() => {
  if (document.hidden) clearTimeout(refreshTimer);
  else refresh();
});
refresh();
