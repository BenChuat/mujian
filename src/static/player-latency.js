// Each socket times its own request with a monotonic clock. The opposite browser
// echoes immediately; this measures message delivery, not a rendered frame.
const INTERVAL = 4000;
const TIMEOUT = 10000;
const HIGH = 250;
// Open the secondary path before a red warning is warranted. A second
// handshake takes several round trips, particularly on a mobile connection.
const ASSIST = 200;
const RECOVERED = 180;

function middle(values) {
  if (!values.length) return null;
  const sorted = [...values].sort((a, b) => a - b);
  const i = Math.floor(sorted.length / 2);
  return Math.round((sorted[i] + sorted[(sorted.length - 1) >> 1]) / 2);
}
const ms = value => value == null ? '—' : value + ' ms';
function remember(list, value) {
  list.push(Math.round(value));
  if (list.length > 30) list.shift();
}
function p95(values) {
  if (!values.length) return null;
  return [...values].sort((a,b)=>a-b)[Math.ceil(.95*values.length)-1];
}

export function linkMeter({display, remote, label, portable, send, id, onQuality, onStall}) {
  const value = label?.querySelector('[data-latency-value]');
  const unit = label?.querySelector('[data-latency-unit]');
  const host = label?.querySelector('[data-latency-host]');
  const fullscreenMode = window.matchMedia('(display-mode: fullscreen)');
  const touchPrimary = window.matchMedia('(pointer: coarse)');
  let online = false, supported = false, suspended = false, stopped = false;
  let pending, timer, staleTimer, offlineTimer;
  let disconnectedAt = null;
  let lastSent = -Infinity, scope = 'none', sample = null;
  let alarm = false, timedOut = false, low = 0;
  // One tab, one monotonic clock. Never transmit or persist the report.
  const recent = [], controls = [], views = [], rendering = [], issued = new Map();
  let report = null, run = null, paired = null, dropouts = 0, timeouts = 0;
  let assist = false, runTimer;

  function fields() {
    const data = run?.values || recent;
    const n = data.length;
    const tail = p95(data);
    const stats = {
      phase: run ? (run.active ? '测量中 ' : run.reason + ' ') + n + '/10' : '最近 ' + n + ' 次',
      rtt: middle(data) ?? '—',
      tail: 'P95 ' + ms(tail),
      slow: '超过 500 ms · ' + data.filter(v=>v>500).length + ' 次',
      pair: ms(paired),
      command: ms(middle(controls)),
      view: ms(middle(views)),
      details: '翻页确认 ' + controls.length + ' 次，放映回执 ' + views.length + ' 次。' +
        (rendering.length ? '电脑准备画面用时 ' + ms(middle(rendering)) + '。' : '') +
        '以上为最近 30 次内的中位数。',
      connection: '断连 ' + dropouts + ' 次 · 探测超时 ' + timeouts + ' 次' +
        (assist ? ' · 备用连接已启用' : ''),
    };
    const tip = !active() || scope !== 'peer' ? '请保持手机和放映电脑的页面都在前台。'
      : run?.active ? '正在测试两端的连接，不会翻页。'
      : !views.length ? '测试不会翻页。关掉面板，手动翻几页后再来看回执。'
      : tail > 500 ? '延迟波动较大。可以换个信号更好的位置，再测一次。'
      : '仅在本页统计，刷新后清空。';
    return {stats, tip, data};
  }
  function updateReport() {
    if (!report) return;
    const {stats,tip,data} = fields();
    for (const [key,text] of Object.entries({...stats,tip})) {
      if (report[key].textContent !== text) report[key].textContent = text;
    }
    const chart = data.slice(-10), scale = Math.max(250, ...chart);
    Array.from(report.bars.children).forEach((bar,index) => {
      const v = chart[index];
      bar.className = v == null ? '' : v > 500 ? 'late' : 'measured';
      bar.style.height = v == null ? '' : Math.max(7,100*v/scale) + '%';
    });
    report.start.textContent = run?.active ? '停止测量' : run ? '再测 10 次' : '测 10 次';
    report.start.disabled = !run?.active && (!active() || scope !== 'peer');
    report.copy.disabled = !!run?.active || !data.length && paired == null && !controls.length;
  }
  function finishRun(reason) {
    clearTimeout(runTimer);
    if (run?.active) { run.active = false; run.reason = reason; }
    updateReport();
  }
  function openReport(root) {
    const template = document.getElementById('networkReport');
    if (!template) return;
    root.replaceChildren(template.content.cloneNode(true));
    const nodes = Object.fromEntries(Array.from(root.querySelectorAll('[data-field]'), n=>[n.dataset.field,n]));
    report = nodes;
    for (let i=0; i<10; i++) nodes.bars.append(document.createElement('i'));
    nodes.start.onclick = () => {
      if (run?.active) return finishRun('已停止');
      run = {values:[],active:true};
      nodes.summary.hidden = true;
      runTimer = setTimeout(()=>finishRun('已超时'),45000);
      if (!pending) {
        clearTimeout(timer);
        timer = setTimeout(probe, Math.max(0,1150-(performance.now()-lastSent)));
      }
      updateReport();
    };
    nodes.copy.onclick = async () => {
      const {stats,data} = fields();
      const text = ['幕间 · 网络实测', '双端往返 ' + stats.phase + '，中位 ' + ms(middle(data)) +
        '，' + stats.tail + '，' + stats.slow, '配对就绪 ' + stats.pair,
        '翻页确认（' + controls.length + ' 次）中位 ' + stats.command + '，P95 ' + ms(p95(controls)),
        '放映回执（' + views.length + ' 次，含回程）中位 ' + stats.view + '，P95 ' + ms(p95(views)),
        '电脑准备画面（' + rendering.length + ' 次）中位 ' + ms(middle(rendering)) + '，P95 ' + ms(p95(rendering)),
        stats.connection,
        '往返样本（ms） ' + (data.join(' / ') || '—')].join('\n');
      try {
        await navigator.clipboard.writeText(text);
        nodes.copy.textContent = '已复制';
        setTimeout(()=>{nodes.copy.textContent = '复制结果';},1600);
      } catch {
        nodes.summary.value = text;
        nodes.summary.hidden = false;
        nodes.summary.select();
      }
    };
    updateReport();
  }

  function active() { return online && supported && !document.hidden && !suspended && !stopped; }
  function draw() {
    if (!value || !unit || !host) return;
    const fullscreen = document.fullscreenElement || document.webkitFullscreenElement || fullscreenMode.matches;
    const phone = navigator.userAgentData?.mobile || /Mobi|iPhone|iPod/i.test(navigator.userAgent) ||
      (touchPrimary.matches && Math.min(screen.width, screen.height) <= 600);
    label.hidden = !!(display && !phone && fullscreen && !alarm && !timedOut);
    const level = timedOut ? 'timeout' : alarm ? 'high' : sample === null ? 'unknown' : 'normal';
    const server = portable() ? '本机助手' : 'NAS';
    const opposite = display ? '控制端' : '放映端';
    const path = scope === 'server' ? '当前只测量到' + server + '的往返，等待可测量的' + opposite
      : scope === 'peer' ? '经' + server + '到' + opposite + '并收到回执的往返' : '等待连接或对端回执';
    const status = timedOut ? (online ? '超过 10 秒未收到回执' : '连接已中断超过 10 秒')
      : sample === null ? (online && !supported ? '等待支持测量的服务' : '等待测量') : sample + ' 毫秒';
    label.dataset.level = level;
    label.dataset.scope = scope;
    value.textContent = timedOut ? (online ? '超时' : '断开') : sample ?? '—';
    unit.hidden = timedOut;
    host.hidden = scope !== 'server';
    host.textContent = portable() ? '本机' : 'NAS';
    label.title = (remote ? '查看网络实测。' : '') + path + '。' + status + '。';
    label.setAttribute('aria-label', label.title);
    updateReport();
  }
  function clear() {
    clearTimeout(timer);
    clearTimeout(staleTimer);
    pending = null;
    scope = 'none';
    sample = null;
    alarm = timedOut = false;
    low = 0;
    draw();
  }
  function timeout() {
    clearTimeout(staleTimer);
    pending = null;
    sample = null;
    low = 0;
    alarm = timedOut = true;
    timeouts++;
    finishRun('未收到回执');
    onQuality?.(true);
    onStall?.();
    draw();
    timer = setTimeout(probe, INTERVAL);
  }
  function probe() {
    if (!active()) return;
    lastSent = performance.now();
    pending = {key:id(), at:lastSent, run:run?.active ? run : null};
    send({type:'latency_probe', id:pending.key});
    // Drop old numbers if this fresh probe stalls, including when the send queue is full.
    staleTimer = setTimeout(() => { sample = null; draw(); }, 2000);
    timer = setTimeout(timeout, TIMEOUT);
  }
  function restart() {
    clear();
    if (active()) timer = setTimeout(probe, Math.max(100, 1100 - (performance.now() - lastSent)));
  }
  function checkDisconnection() {
    clearTimeout(offlineTimer);
    if (disconnectedAt === null || suspended || document.hidden || stopped) return;
    const remaining = TIMEOUT - (performance.now() - disconnectedAt);
    if (remaining <= 0) { timedOut = true; draw(); }
    else offlineTimer = setTimeout(checkDisconnection, remaining);
  }
  function visibility() {
    if (document.hidden || suspended) finishRun('已暂停');
    if (online && supported) send({type:'latency_visibility', active:!document.hidden && !suspended && !stopped});
    restart();
    checkDisconnection();
  }
  function receive(m) {
    if (!active()) return;
    if (m.type === 'latency_view') {
      const entry = issued.get(m.id);
      if (entry && entry.rev === m.rev) {
        remember(views, performance.now()-entry.at);
        if (Number.isInteger(m.render_ms) && m.render_ms >= 0 && m.render_ms <= 15000)
          remember(rendering, m.render_ms);
        issued.delete(m.id);
        updateReport();
      }
      return;
    }
    if (m.type === 'latency_change') { restart(); return; }
    if (m.type === 'latency_probe') {
      send({type:'latency_echo', id:m.id, to:m.from});
      return;
    }
    if (m.type !== 'latency_echo' || !pending || m.id !== pending.key || !['server','peer'].includes(m.scope)) return;
    const elapsed = performance.now() - pending.at;
    const trial = pending.run;
    clearTimeout(timer);
    clearTimeout(staleTimer);
    if (elapsed >= TIMEOUT) { timeout(); return; }
    pending = null;
    if (scope !== m.scope) { low = 0; alarm = false; }
    scope = m.scope;
    sample = Math.round(elapsed);
    if (scope === 'peer') {
      remember(recent, elapsed);
      if (trial && trial === run && trial.active) {
        trial.values.push(sample);
        if (trial.values.length >= 10) finishRun('已完成');
      }
    } else finishRun('对端不可用');
    timedOut = false;
    low = sample < RECOVERED ? low + 1 : 0;
    if (sample >= HIGH) alarm = true;
    if (low >= 2) alarm = false;
    onQuality?.(scope === 'peer' && (sample >= ASSIST || alarm || (assist && low < 2)));
    draw();
    // The server accepts one probe per second. On a mobile link the next
    // uplink can be much faster, so leave a full second after each receipt.
    timer = setTimeout(probe, run?.active ? Math.max(1020, 1200 - elapsed) : INTERVAL);
  }

  document.addEventListener('visibilitychange', visibility);
  document.addEventListener('fullscreenchange', draw);
  document.addEventListener('webkitfullscreenchange', draw);
  if (fullscreenMode.addEventListener) fullscreenMode.addEventListener('change', draw);
  else fullscreenMode.addListener(draw);
  window.addEventListener('pagehide', () => { suspended = true; visibility(); });
  window.addEventListener('pageshow', () => { suspended = false; visibility(); });
  draw();
  return {
    receive, peersChanged:restart,
    openReport,
    closeReport() {
      report = null;
      finishRun('已停止');
      // Keep the completed sample set while the speaker closes the panel
      // to turn pages and collect real acknowledgements.
      if (!run?.values.length) run = null;
    },
    setAssist(connected) { assist=connected; updateReport(); },
    paired(elapsed) { paired=Math.round(elapsed); },
    sent(key, at = performance.now()) {
      if (issued.size >= 16) issued.delete(issued.keys().next().value);
      issued.set(key, {at});
    },
    confirmed(frame) {
      const item = issued.get(frame.ack);
      if (!item || item.rev !== undefined) return;
      remember(controls, performance.now()-item.at);
      if (frame.view_receipt) item.rev=frame.state.rev;
      else issued.delete(frame.ack);
      updateReport();
    },
    negotiate() {
      if (!supported) { supported = true; visibility(); }
    },
    update(connected, ended) {
      if (online === connected && stopped === ended) return;
      if (connected || ended) disconnectedAt = null;
      else if (online) {
        disconnectedAt = performance.now();
        dropouts++;
      }
      online = connected;
      stopped = ended;
      if (!connected || ended) {
        issued.clear();
        finishRun('已中断');
        supported = false;
      }
      restart();
      checkDisconnection();
    },
  };
}
