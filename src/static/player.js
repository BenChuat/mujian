import { readRoom, saveRoom, removeRoom, prepare } from './player-storage.js';
import { formatDuration, timingAfter } from './rehearsal.js';
import { editInk, hitStroke } from './player-ink.js';
import { laserOverlay } from './player-laser.js';
import { linkMeter } from './player-latency.js';

const $ = (id) => document.getElementById(id);
const [route, entry] = location.pathname.split('/').filter(Boolean);
let room = entry;
const externalRoom = /^ext_[A-Za-z0-9_-]{32}$/.test(room);
const publicRoom = /^pub_[A-Za-z0-9_-]{32}$/.test(room);
const temporaryRoom = publicRoom || externalRoom;
const display = route === 'show',
  remote = route === 'remote' || route === 'join',
  presenter = route === 'present';
const wsRole = display ? 'display' : presenter ? 'presenter' : 'remote';
const owner = display || presenter;
const random = () =>
  crypto.randomUUID?.() ||
  Array.from(crypto.getRandomValues(new Uint8Array(16)), (x) => x.toString(16).padStart(2, '0')).join(
    '',
  );
const clone = (obj) => JSON.parse(JSON.stringify(obj));
const clamp = (n, a, b) => Math.min(b, Math.max(a, n));
const base = { page: 0, step: 0, zoom: 1, cx: 0.5, cy: 0.5, media: {}, ink: {}, rev: 0, ended: false };
let config,
  portableUI,
  record,
  state = clone(base),
  serverState = clone(base),
  visible = [],
  manifest,
  channel,
  socket,
  engine;
let socketUp = false,
  displayConnected = false,
  remoteConnected = false,
  retryTimer,
  attempt = 0,
  frozen = false;
let offlineDirty = false,
  offlineBase = 0,
  restoring = '',
  writes = Promise.resolve(),
  pending = new Map();
let resyncing = false;
let offlineGeneration = 0;
let restoringGeneration = 0;
let renderEpoch = 0,
  pageKey = '',
  lastPage = -1,
  lastMedia = '',
  mediaTask = null,
  mediaBlocked = false;
let notifyTimer,
  idleTimer,
  modalName = '',
  dialogReturnTarget = null,
  inviteUrl = '',
  inviteCode = '',
  inviteExpires = 0;
let tool = 'hand',
  readMode = true,
  activeStroke = null,
  panPreview = null,
  pointers = new Map(),
  gesture = null;
let clockTimer, serverOffset = 0, timingBase = 0, restoreTimingEvents = [];
let showEntered = false, receivedSnapshot = false, offlineStartAllowed = false, archivedConflict = false;
let reviewOldClock = new URLSearchParams(location.search).get('resume') === '1';
let lastRestoreId = '', restoreAtTail = false, recoveryDiffers = false;
let remoteFinalReceived = false, discardConfirmed = false;
const serverNow = () => Math.round(Date.now() + serverOffset);
function syncTime(ms) {
  if (Number.isFinite(ms)) serverOffset = ms - Date.now();
}
let noteSize = 21,
  prepared = false,
  preparing = false,
  preferences = { keep: false };

function textNode(tag, txt, cls) {
  const e = document.createElement(tag);
  e.textContent = txt;
  if (cls) e.className = cls;
  return e;
}
function button(txt, fn, cls) {
  const b = textNode('button', txt, cls);
  b.type = 'button';
  b.addEventListener('click', fn);
  return b;
}
function notify(txt) {
  $('toast').textContent = txt;
  $('toast').hidden = false;
  clearTimeout(notifyTimer);
  notifyTimer = setTimeout(() => ($('toast').hidden = true), 3100);
}
function message(err) {
  return err?.message || '操作未能完成，请重试。';
}
async function api(path, body, timeout = 0, started = null) {
  const controller = timeout ? new AbortController() : null;
  const timer = controller && setTimeout(() => controller.abort(), timeout);
  let res, result = {};
  try {
    res = await (started || fetch(path, {
      method: body === undefined ? 'GET' : 'POST',
      credentials: 'same-origin',
      cache: 'no-store',
      headers: body === undefined ? {} : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
      signal: controller?.signal,
    }));
    if (res.status !== 204) result = await res.json();
  } catch (e) {
    // Preserve an explicit HTTP denial even if its error body is missing or stalls.
    if (!res || res.ok) {
      if (controller?.signal.aborted)
        throw new DOMException('连接放映服务超时，请检查网络后重试。', 'TimeoutError');
      if (e instanceof SyntaxError) throw Error('放映服务响应异常，请稍后重试。');
      throw e;
    }
  } finally {
    clearTimeout(timer);
  }
  if (!res.ok) {
    const detail = result?.detail || result?.message;
    const error = new Error(typeof detail === 'string' ? detail : '请求失败（' + res.status + '）');
    error.status = res.status;
    throw error;
  }
  return result;
}
function dialog(name, title) {
  const panel = $('panel');
  if (modalName === 'report') latency.closeReport();
  if (!panel.open) dialogReturnTarget = document.activeElement;
  modalName = name;
  panel.dataset.view = name;
  $('dialogTitle').textContent = title;
  $('dialogBody').replaceChildren();
  $('options').open = false;
  if (!panel.open) panel.showModal();
  document.body.classList.remove('calm');
  return $('dialogBody');
}
function closeDialog() {
  $('panel').close();
}
$('dismiss').onclick = closeDialog;
$('panel').addEventListener('cancel', (event) => {
  if (modalName === 'finished') event.preventDefault();
});
$('panel').addEventListener('close', () => {
  if ($('panel').open) return;
  if (modalName === 'report') latency.closeReport();
  const enteredFromInvite = modalName === 'invite' || modalName === 'network';
  modalName = '';
  if (dialogReturnTarget?.getClientRects().length && dialogReturnTarget !== document.body)
    dialogReturnTarget.focus({ preventScroll: true });
  dialogReturnTarget = null;
  wake();
  if (enteredFromInvite && display) enterShow();
});
function fatal(txt) {
  if (publicRoom) {
    if ($('panel').open) closeDialog();
    $('loadBack').href = '/gallery';
    $('loadBack').textContent = '返回公共作品';
  } else if (externalRoom) {
    if ($('panel').open) closeDialog();
    $('loadBack').href = config?.integration?.back || '/';
    $('loadBack').textContent = config?.integration?.back ? '返回' + config.integration.name : '返回幕间';
  }
  $('loading').hidden = false;
  $('app').hidden = true;
  $('joinView').hidden = true;
  $('loading').querySelector('h1').textContent = '暂时无法打开放映';
  $('loadMessage').textContent = txt;
  $('loadBack').hidden = false;
}
function wake() {
  if (!display) return;
  document.body.classList.remove('calm');
  clearTimeout(idleTimer);
  idleTimer = setTimeout(() => {
    if (!$('panel').open && !state.ended) document.body.classList.add('calm');
  }, 2600);
}
let nextLocalSave = null;
let saving = false;
function persist(values) {
  if (temporaryRoom || !owner || !record || (!display && !values.ready)) return;
  record = { ...record, ...values, serverOffset, timingBase, lastRestoreId, restoreAtTail };
  if (state.discarded) {
    record.state = state;
    record.config = { ...config, state };
  }
  if (config?.portable) return;
  nextLocalSave = record;
  if (saving) return;
  saving = true;
  writes = (async () => {
    try {
      while (nextLocalSave) {
        const snapshot = nextLocalSave;
        nextLocalSave = null;
        await saveRoom(room, snapshot);
      }
    } catch {
      notify('浏览器未能保存本机放映进度。');
    } finally {
      saving = false;
    }
  })();
}
let lastRemoteUnavailable;
const latencyNode = $('linkLatency');
if (display && latencyNode) $('app').append(latencyNode);
if (!remote && latencyNode) {
  latencyNode.tabIndex = -1;
  latencyNode.removeAttribute('aria-haspopup');
  latencyNode.setAttribute('role', 'img');
}
let navigationKey = '', assist = null, assistAfter = 0, mirroredTurn = null;
let pairSubmitted = null;
function canAssist() {
  return navigationKey && socketUp && !state.ended && !offlineDirty && !frozen && !document.hidden &&
    !navigator.connection?.saveData && (remote ? displayConnected : display && remoteConnected);
}
function closeAssist() {
  const previous = assist;
  assist = null;
  if (previous) {
    previous.onmessage = previous.onopen = previous.onclose = null;
    previous.close();
    latency.setAssist(false);
  }
}
function onQuality(slow) {
  if (!slow || !canAssist()) return closeAssist();
  if (assist || performance.now() < assistAfter) return;
  assistAfter = performance.now() + 15000;
  const protocol = location.protocol === 'https:' ? 'wss://' : 'ws://';
  let extra;
  try {
    extra = new WebSocket(protocol + location.host + '/ws/' + room + '/navigation?link=' + navigationKey);
  } catch { return; }
  assist = extra;
  extra.onopen = () => { if (assist === extra) latency.setAssist(true); };
  extra.onclose = () => {
    if (assist === extra) {
      assist = null;
      latency.setAssist(false);
    }
  };
  extra.onmessage = (event) => {
    if (assist !== extra || !canAssist() || !receivedSnapshot || restoring || resyncing) return;
    let m;
    try { m = JSON.parse(event.data); } catch { return; }
    // Only the very next revision is safe. A gap can contain ink or a restore
    // which is never copied. The primary always supplies those in order.
    if (m?.type !== 'state' || m.ink_scope !== 'unchanged' || !m.ack ||
        m.state?.rev !== serverState.rev + 1 || m.state.ended) return;
    handleWire(m);
    mirroredTurn = {rev:serverState.rev, id:m.ack};
  };
}
document.addEventListener('visibilitychange', () => { if (document.hidden) closeAssist(); });
window.addEventListener('pagehide', closeAssist);
const latency = linkMeter({display, remote, label:latencyNode, id:random, portable:() => !!config?.portable,
  onQuality, onStall:checkPrimary,
  send(frame) {
    if (socket?.readyState !== WebSocket.OPEN || socket.bufferedAmount > 16384) return false;
    try { socket.send(JSON.stringify(frame)); return true; } catch { return false; }
  },
});
function status() {
  if (assist && !canAssist()) closeAssist();
  if (pairSubmitted !== null && socketUp && receivedSnapshot && displayConnected) {
    latency.paired(performance.now() - pairSubmitted);
    pairSubmitted = null;
  }
  latency.update(socketUp && !frozen && !state.ended, frozen || state.ended);
  const label = frozen
    ? '已断开'
    : state.ended
      ? '已结束'
      : socketUp
        ? remote
          ? displayConnected
            ? '已连接播放电脑'
            : '等待播放电脑'
          : remoteConnected
            ? '遥控器已连接'
            : config?.portable ? '等待手机连接' : '已联网'
        : remote
          ? '连接中断'
          : offlineDirty
            ? '离线 · 待同步'
            : prepared
              ? '离线就绪'
              : '正在连接';
  if ($('status').textContent !== label) $('status').textContent = label;
  $('status').classList.toggle('warn', !socketUp || (remote && !displayConnected));
  const unavailable = remote && (!socketUp || !displayConnected);
  if (unavailable !== lastRemoteUnavailable && manifest) {
    lastRemoteUnavailable = unavailable;
    $('pageButton').disabled = $('nextPreview').disabled = unavailable;
    updateStepLabel();
  }
}
function normalize(s) {
  return { ...base, ...s, ink: s?.ink || {}, media: s?.media || {} };
}
function discardedState(s) {
  return { ...base, page: s.page, rev: s.rev, ended: true, discarded: true };
}
function apply(s, cmd, time = serverNow()) {
  if (cmd.type === 'end' && cmd.save === false) return discardedState(s);
  if (['set', 'timer', 'end'].includes(cmd.type)) {
    const timing = timingAfter(s.timing, s.page, cmd, time);
    const next = cmd.type === 'set' ? { ...s, ...cmd.patch } :
      cmd.type === 'end' ? { ...s, ended: true, erasures: undefined } : s;
    return timing !== s.timing ? { ...next, timing } : next;
  }
  if (cmd.type === 'restore') return normalize(cmd.state);
  return editInk(s,cmd);
}
function publishLocal(force = false) {
  if (display && socketUp && !offlineDirty && !force) {
    channel?.postMessage({ kind: 'revision', revision: state.rev });
    return;
  }
  if (display) channel?.postMessage({ kind: 'state', state, offline: !socketUp || offlineDirty, remoteConnected, serverOffset, discardConfirmed });
}
function localCommand(cmd) {
  if (externalRoom && cmd.type === 'end') return notify('请等待重新连接后再结束放映。');
  if (!display || (state.ended && cmd.type !== 'restore')) return;
  if (!offlineDirty) {
    offlineBase = serverState.rev || 0;
    timingBase = serverState.timing?.version || 0;
  }
  offlineDirty = true;
  offlineGeneration++;
  restoreAtTail = false;
  const time = serverNow();
  if (restoring && (cmd.type === 'timer' || cmd.type === 'end' ||
      (cmd.type === 'set' && Number.isInteger(cmd.patch.page)))) restoreTimingEvents.push({ cmd, time });
  state = apply(state, cmd, time);
  persist({
    config: { ...config, state: serverState },
    dirty: true,
    state,
    baseRev: offlineBase,
    keep: preferences.keep,
    ready: prepared,
  });
  publishLocal();
  render();
}
// Keep at most one absolute page/step through a short network handover.
// Its original operation ID and base revision protect both arrival orders.
const TURN_GRACE = 4000;
let interruptedTurn = null;
function singleTurn() {
  if (!remote || !displayConnected || pending.size !== 1 || document.hidden ||
      config?.portable || activeStroke || resyncing || frozen || state.ended) return null;
  const entry = pending.values().next().value;
  return entry.turn && entry.cmd.base_rev === serverState.rev &&
    performance.now() - entry.turn.at <= TURN_GRACE ? {cmd:entry.cmd, ...entry.turn} : null;
}
function resumeTurn() {
  const turn = interruptedTurn;
  interruptedTurn = null;
  if (!turn || !displayConnected || document.hidden || state.ended || frozen || pending.size) return;
  if (serverState.rev !== turn.cmd.base_rev || serverState.timing?.version !== turn.timing ||
      performance.now() - turn.at > TURN_GRACE) {
    const target = turn.cmd.patch;
    if (target.step !== serverState.step || ('page' in target && target.page !== serverState.page))
      notify('已同步放映进度，请确认当前页。');
    return;
  }
  send(turn.cmd, turn.at);
}
function send(cmd, firstSent) {
  if (frozen || state.ended) return;
  if (resyncing) return notify('正在核对放映进度，连接恢复后可以继续。');
  if (remote && (!socketUp || !displayConnected)) return notify('播放电脑恢复连接后即可遥控。');
  cmd = { id: random(), ...cmd };
  if (!socketUp || restoring) {
    if (display) { localCommand(cmd); return true; }
    if (presenter && channel) {
      channel.postMessage({ kind: 'cmd', cmd });
      return true;
    }
    return notify('连接中断，请在播放电脑上继续。');
  }
  try {
    if (cmd.type === 'set' && ('page' in cmd.patch || 'step' in cmd.patch) && !pending.size)
      cmd.base_rev = serverState.rev;
    const wire = JSON.stringify(cmd);
    socket.send(wire);
    let turn;
    if (remote && cmd.type === 'set' && ('page' in cmd.patch || 'step' in cmd.patch)) {
      const at = firstSent ?? performance.now();
      latency.sent(cmd.id, at);
      if (firstSent === undefined && Number.isInteger(cmd.base_rev))
        turn = {at, timing:serverState.timing?.version};
      setTimeout(() => {
        if (pending.get(cmd.id)?.cmd === cmd && !document.hidden) {
          onQuality(true);
          checkPrimary();
        }
      }, 1600);
    }
    // Consecutive optimistic changes without a base revision stay on the
    // primary. Both copies of a single turn use one immutable operation ID.
    if (remote && Number.isInteger(cmd.base_rev) && assist?.readyState === WebSocket.OPEN &&
        assist.bufferedAmount < 2048 && wire.length <= 1024) {
      try { assist.send(wire); } catch { closeAssist(); }
    }
    const time = serverNow();
    pending.set(cmd.id, { cmd, time, turn });
    state = apply(state, cmd, time);
    render();
    return true;
  } catch {
    socketUp = false;
    status();
    if (display) { localCommand(cmd); return true; }
  }
}
function takeSnapshot(s) {
  serverState = normalize(s);
  if (offlineDirty) return;
  // A local erase can already be pending when the other user's ink arrives.
  if (inkPreviews.size) {
    for (const stroke of serverState.ink[state.page] || []) dropInkPreview(stroke.id);
  }
  if (serverState.ended) pending.clear();
  state = serverState;
  for (const [id, entry] of pending) {
    if (Number.isInteger(entry.rev) && entry.rev <= serverState.rev) pending.delete(id);
    else state = apply(state, entry.cmd, entry.time);
  }
  render();
  publishLocal(Boolean(serverState.discarded));
  if (display && prepared && !state.ended)
    persist({ state, dirty: false, config: { ...config, state: serverState } });
}
function restoreLocal() {
  if (!display || !offlineDirty || restoring || !socketUp) return;
  restoring = random();
  restoringGeneration = offlineGeneration;
  restoreTimingEvents = [];
  lastRestoreId = restoring;
  restoreAtTail = true;
  persist({ state, dirty: true });
  const request = state.discarded
    ? { type: 'end', id: restoring, save: false }
    : { type: 'restore', id: restoring, base_rev: offlineBase, timing_base: timingBase, state };
  // Commit the operation identity locally before it can commit on the NAS.
  writes.then(() => {
    if (restoring === request.id && socket?.readyState === WebSocket.OPEN)
      socket.send(JSON.stringify(request));
  });
}
function restoreAcknowledged(snapshot, conflict) {
  restoring = '';
  timingBase = snapshot.timing?.version || 0;
  serverState = normalize(snapshot);
  if (conflict) notify('另一个窗口已更新计时，本场以 NAS 上的计时为准。');
  if (restoringGeneration !== offlineGeneration) {
    const latest = restoreTimingEvents.reduce((s, item) => apply(s, item.cmd, item.time), serverState);
    if (!state.discarded) state = { ...state, timing: latest.timing };
    persist({ state, dirty: true, config: { ...config, state: serverState } });
    restoreLocal();
    return;
  }
  offlineDirty = false;
  state = serverState;
  persist({ dirty: false, state, config: { ...config, state } });
  status();
  if (!conflict) notify('离线进度、计时与批注已同步。');
  if (state.ended) finish();
}
function acceptArchive(snapshot) {
  // When the final ACK was lost, a freshly authenticated GET/WS can still
  // prove that every local stroke made it into the committed archive.
  const allMarksSaved = sameInk(state.ink, snapshot.ink);
  archivedConflict = !state.ended || !lastRestoreId || !restoreAtTail ||
    lastRestoreId !== snapshot.restored_op || snapshot.restored_timing_conflict === true ||
    !allMarksSaved;
  if (archivedConflict) {
    const localPages = state.timing?.pages || {}, serverPages = snapshot.timing?.pages || {};
    recoveryDiffers = !allMarksSaved || !sameInk(snapshot.ink, state.ink) ||
      ['page', 'step', 'cx', 'cy', 'zoom'].some(key => state[key] !== snapshot[key]) ||
      state.timing?.since !== snapshot.timing?.since ||
      Object.keys(localPages).length !== Object.keys(serverPages).length ||
      Object.keys(localPages).some(key => localPages[key] !== serverPages[key]);
  }
  serverState = normalize(snapshot);
  state = serverState;
  restoring = '';
  if (archivedConflict) {
    frozen = true;
    // The local host serves an ended snapshot only after the record file is on disk.
    // Keep any divergent browser state in memory for the recovery download.
    if (config?.portable) offlineDirty = false;
  } else {
    offlineDirty = false;
    persist({ state, dirty: false, config: { ...config, state } });
  }
}
function sameInk(local = {}, archived = {}) {
  const byId = new Map(Object.entries(archived).flatMap(([page, strokes]) =>
    strokes.map(stroke => [page + ':' + stroke.id, stroke])));
  return Object.entries(local).every(([page, strokes]) => strokes.every(stroke => {
    const saved = byId.get(page + ':' + stroke.id);
    return saved && saved.color === stroke.color && saved.width === stroke.width &&
      JSON.stringify(saved.points) === JSON.stringify(stroke.points);
  }));
}
function handleWire(m) {
  // Timers have their own version and can legitimately change at the same
  // navigation revision. Suppress only an older revision or the actual copy.
  if (mirroredTurn && m.type === 'state' && m.ink_scope === 'unchanged' && m.ack &&
      (m.state?.rev < mirroredTurn.rev || (m.state?.rev === mirroredTurn.rev && m.ack === mirroredTurn.id))) {
    if (pending.delete(m.ack) && !offlineDirty) takeSnapshot(serverState);
    return;
  }
  if (m.type === 'state' && /^[0-9a-f]{24}$/.test(m.navigation_link)) navigationKey = m.navigation_link;
  if (m.peer_latency === true) latency.negotiate();
  if (m.type?.startsWith('latency_')) { latency.receive(m); return; }
  if (typeof m.remote_connected === 'boolean') remoteConnected = m.remote_connected;
  if (typeof m.display_connected === 'boolean') displayConnected = m.display_connected;
  if (m.type === 'info') {
    latency.peersChanged();
    status();
    return;
  }
  if (m.type === 'state') {
    if (!m.state) return;
    const viewStart = display && m.view_receipt ? performance.now() : null;
    if (remote && m.state.ended) remoteFinalReceived = true;
    syncTime(m.server_ms);
    const resumed = remote && !receivedSnapshot && m.state.ink && !m.ack;
    receivedSnapshot = true;
    if (m.state.ink) resyncing = false;
    if (!m.state.ink) {
      const nextRevision = m.state.rev === serverState.rev + 1;
      const edited = m.ink_edit && nextRevision ? editInk(serverState,m.ink_edit) : serverState;
      const invalidEdit = m.ink_scope === 'edit' && (!m.ink_edit ||
        (edited.ink[m.ink_edit.page]?.length || 0) !== m.ink_count);
      if (
        !offlineDirty &&
        !restoring &&
        (m.state.rev > serverState.rev + 1 || invalidEdit || !['unchanged', 'page', 'edit'].includes(m.ink_scope))
      ) {
        pending.clear();
        resyncing = true;
        socketUp = false;
        status();
        socket?.close(4000, 'resync');
        return;
      }
      const ink = edited.ink || {};
      m.state.erasures = edited.erasures;
      m.state.ink =
        m.ink_scope === 'page' && m.ink_page ? { ...ink, [m.ink_page.page]: m.ink_page.strokes } : ink;
    }
    if (m.capability && !display) drawTransient({ type: 'capability', ...m.capability });
    if (m.ack && pending.has(m.ack)) pending.get(m.ack).rev = m.state.rev;
    if (remote && m.ack) latency.confirmed(m);
    if (m.state.ended && (m.state.discarded || state.discarded)) {
      discardConfirmed = m.state.discarded === true;
      offlineDirty = false;
      archivedConflict = recoveryDiffers = false;
      restoring = '';
    }
    if (offlineDirty && display) {
      if (m.ack && m.ack === restoring && !(m.state.ended && m.timing_conflict))
        restoreAcknowledged(m.state, m.timing_conflict);
      else if (m.state.ended) acceptArchive(m.state);
      else if (lastRestoreId && restoreAtTail && m.state.restored_op === lastRestoreId)
        restoreAcknowledged(m.state, m.state.restored_timing_conflict);
      if (archivedConflict) { render(); return; }
      if (offlineDirty) {
        restoreLocal();
        return;
      }
    }
    takeSnapshot(m.state);
    if (resumed) resumeTurn();
    if (viewStart !== null && m.ack && !m.state.ended) {
      requestedView = {id:m.ack, rev:m.state.rev, page:m.state.page, step:m.state.step, socket, viewStart};
      confirmView();
    }
    maybeStartClock();
  } else if (m.type === 'ack') {
    // Only the state frame carries the accepted timing version for a restore.
    const entry = pending.get(m.id);
    if (entry) {
      entry.rev = m.rev;
      if (m.rev <= serverState.rev) {
        pending.delete(m.id);
        takeSnapshot(serverState);
      }
    }
  } else if (['trail', 'capability', 'laser'].includes(m.type)) return drawTransient(m);
  else if (m.type === 'pair') {
    inviteCode = String(m.code || '');
    if (modalName === 'invite') showInvite();
    else if (display && inviteExpires > Date.now()) notify('设备正在配对。点击「连接设备」查看配对码。');
  } else if (m.type === 'paired') {
    inviteCode = inviteUrl = '';
    inviteExpires = 0;
    if (modalName === 'invite') closeDialog();
    notify('遥控设备已连接。');
  } else if (m.type === 'superseded') {
    if (state.ended) return;
    frozen = true;
    socket?.close();
    fatal('控制权已移交给另一设备。请在播放电脑上重新配对。');
  } else if (m.type === 'error') {
    if (m.id === restoring) {
      restoring = '';
      notify(temporaryRoom ? '临时批注尚未同步，请保持此页打开。' : '离线批注已保存在本机，稍后可重试同步。');
    }
    pending.delete(m.id);
    if (!offlineDirty) takeSnapshot(serverState);
    notify(m.message || '未能应用这项操作。');
  }
  status();
}
function openTransport(bootstrap = false, path = room) {
  const protocol = location.protocol === 'https:' ? 'wss://' : 'ws://';
  return new WebSocket(
    protocol + location.host + '/ws/' + path + '?role=' + wsRole +
      '&sync=compact&rtt=1&pointer=local&ink=edit&assist=1&view=1' + (bootstrap ? '&bootstrap=1' : ''),
  );
}

// The HTTP cookie and the authorized state can arrive in either order.
// Keep subsequent revisions until both are ready and the remote takes over.
function pairTransport(proof = null) {
  let s, signal, frame = null, stopped = false;
  try { s = openTransport(true, proof ? 'join/wait' : room); } catch { return null; }
  const ready = new Promise(resolve => { signal = resolve; });
  const backlog = [];
  function stop() {
    if (stopped) return;
    stopped = true;
    s.onmessage = s.onclose = s.onerror = null;
    s.close();
    signal();
  }
  s.onerror = s.onclose = stop;
  s.onmessage = (event) => {
    let data;
    try { data = JSON.parse(event.data); } catch { return stop(); }
    if (frame) {
      if (backlog.length >= 32) return stop();
      backlog.push(data);
    } else {
      if (data?.type !== 'state' || !data.state || data.config?.role !== 'remote') return stop();
      frame = data;
      signal();
    }
  };
  return {
    stop,
    get proof() { return stopped ? null : proof; },
    async claim() {
      const timeout = setTimeout(stop, 3500);
      await ready;
      clearTimeout(timeout);
      if (stopped || s.readyState !== WebSocket.OPEN || frame?.config.room_id !== room) {
        stop();
        return null;
      }
      return {socket:s, frame, backlog};
    },
  };
}

function connect(initial = null) {
  if (
    frozen ||
    (state.ended && !offlineDirty) ||
    socket?.readyState === WebSocket.OPEN ||
    socket?.readyState === WebSocket.CONNECTING
  )
    return;
  clearTimeout(retryTimer);
  let s;
  try {
    s = initial?.socket || openTransport();
  } catch {
    retryTimer = setTimeout(connect, 2000);
    return;
  }
  closeAssist();
  navigationKey = '';
  mirroredTurn = null;
  socket = s;
  s.onopen = () => {
    if (socket !== s) return;
    socketUp = true;
    if(attempt>0)speakerPace?.load();
    attempt = 0;
    status();
    retryFailedPoster();
    if (display && cap.has(state.page) && awaitingEnginePage !== state.page)
      sendTransient({
        type: 'capability',
        page: state.page,
        steps: cap.get(state.page),
        dynamic: renderedDynamicPage === state.page && !$('engineStage').hidden,
      });
  };
  s.onmessage = (e) => {
    if (socket !== s) return;
    try {
      const frame = JSON.parse(e.data);
      // Unsolicited traffic does not prove the phone can still send commands.
      if (frame.type === 'pong') {
        stopPrimaryCheck();
        return;
      }
      handleWire(frame);
    } catch (err) {
      console.error('放映消息处理失败', err);
    }
  };
  s.onclose = (e) => {
    if (socket !== s) return;
    stopPrimaryCheck();
    interruptedTurn = e.code === 1006 || e.code === 4000 ? singleTurn() : null;
    requestedView = null;
    clearLaser();
    clearInkPreviews();
    deferredErases.length = 0;
    savedInk = null;
    paint();
    if (resyncing && e.code !== 4000) resyncing = false;
    socketUp = false;
    receivedSnapshot = false;
    offlineStartAllowed = true;
    restoring = '';
    displayConnected = false;
    const pendingEnd = [...pending.values()].some(entry => entry.cmd.type === 'end');
    if (display && pending.size && !(externalRoom && pendingEnd)) {
      if (!offlineDirty) timingBase = serverState.timing?.version || 0;
      offlineDirty = true;
      offlineBase = serverState.rev || 0;
      persist({ dirty: true, state, baseRev: offlineBase, config: { ...config, state: serverState } });
    }
    pending.clear();
    if ((presenter || externalRoom) && pendingEnd) takeSnapshot(serverState);
    status();
    if (state.ended && !offlineDirty) return;
    // The last state frame may have been lost after the NAS committed the choice.
    if (owner && (pendingEnd || e.code === 1006 || e.code === 1008)) {
      api('/api/rooms/' + room).then(latest => {
        if (latest.state.ended && !(socketUp && socket !== s))
          handleWire({ type: 'state', state: latest.state, server_ms: latest.server_ms });
      }).catch(error => {
        if (error.status !== 404 || (socketUp && socket !== s)) return;
        clearTimeout(retryTimer);
        if (state.discarded || pendingEnd) {
          handleWire({ type:'state', state:discardedState(state) });
        } else {
          frozen = true;
          fatal(externalRoom ? '本次外部放映已结束或授权过期，请从原网站重新开始。' : publicRoom ? '本场放映已结束、过期或作品已下架。' : '本场放映已移除，可以返回文件库。');
          if (!temporaryRoom) writes.then(() => removeRoom(room)).catch(() => {});
        }
      });
    }
    if ([4001, 4003, 4401, 4403, 4009].includes(e.code)) {
      frozen = true;
      fatal(
        remote
          ? '本场遥控权限已失效。请在播放电脑点击「连接设备」，使用新邀请码重新配对。'
          : externalRoom ? '放映授权已失效，请从原网站重新开始。' : publicRoom ? '本场放映已失效，请返回公共作品重新开始。' : '登录已失效，请返回文件库重新登录。',
      );
      return;
    }
    if (remote && (e.code === 1000 || e.code === 1008)) {
      // A clean close can arrive without the final state. Ask for fresh
      // authorization before the reconnect loop reopens a revoked remote.
      api('/api/rooms/' + room).catch((error) => {
        if (socket !== s || state.ended || ![401, 403, 404].includes(error.status)) return;
        frozen = true;
        clearTimeout(retryTimer);
        fatal('本场遥控已结束。请在播放电脑上重新配对。');
      });
    }
    if (!frozen && (!state.ended || offlineDirty))
      retryTimer = setTimeout(connect, Math.min(10000, 650 * 2 ** Math.min(4, attempt++)));
    maybeStartClock();
  };
  if (initial?.socket) {
    s.onopen();
    handleWire(initial.frame);
    for (const frame of initial.backlog) handleWire(frame);
  }
}
function setupChannel() {
  if (!owner || !('BroadcastChannel' in window)) return;
  channel = new BroadcastChannel('ppt-room-v1-' + room);
  channel.onmessage = (e) => {
    const m = e.data || {};
    if (presenter && m.kind === 'revision' && !socketUp) channel.postMessage({ kind: 'who' });
    if (display && m.kind === 'who') {
      publishLocal(true);
      if (cap.has(state.page))
        channel.postMessage({
          kind: 'transient',
          event: { type: 'capability', page: state.page, steps: cap.get(state.page) },
        });
    }
    if (presenter && m.kind === 'transient' && (m.event?.type !== 'trail' || !socketUp || m.offline))
      drawTransient(m.event);
    if (display && m.kind === 'transmit') {
      drawTransient(m.event);
      sendTransient(m.event);
    }
    if (display && m.kind === 'cmd') send(m.cmd);
    if (display && m.kind === 'sync') publishLocal(true);
    if (display && m.kind === 'localLaser' && m.page === state.page) {
      const event = {type:'laser', page:m.page, x:m.x, y:m.y};
      drawLaser(event);
      sendTransient(event);
    }
    if (presenter && m.kind === 'state' && (!socketUp || m.offline)) {
      if (Number.isFinite(m.serverOffset)) serverOffset = m.serverOffset;
      state = normalize(m.state);
      discardConfirmed = !!m.discardConfirmed;
      remoteConnected = m.remoteConnected;
      render();
    }
    if (presenter && m.kind === 'laser' && m.page === state.page) drawLaser(m);
  };
  channel.postMessage({ kind: 'who' });
}
let heartbeat = null, lastHandover = -Infinity;
function stopPrimaryCheck() {
  const check = heartbeat;
  if (!check) return;
  heartbeat = null;
  clearTimeout(check.deadline);
  clearTimeout(check.start);
  if (check.candidate) {
    check.candidate.onmessage = null;
    check.candidate.close();
  }
}
function checkPrimary() {
  const s = socket;
  if (heartbeat || !socketUp || !s || s.readyState !== WebSocket.OPEN || !receivedSnapshot ||
      document.hidden || frozen || state.ended || restoring || offlineDirty) return;
  // A change of mobile network can leave the old TCP socket OPEN without
  // delivering data. Only abandon it after a separate server probe also fails.
  const check = heartbeat = {};
  try { s.send('{"type":"ping"}'); } catch { /* the deadline below still applies */ }
  function replace(initial = null) {
    if (heartbeat !== check) return;
    if (socket !== s || document.hidden || frozen || state.ended || !s.onclose)
      return stopPrimaryCheck();
    if (initial) check.candidate = null;
    stopPrimaryCheck();
    const disconnected = s.onclose;
    s.onclose = s.onmessage = s.onopen = null;
    s.close(4000, 'network');
    disconnected({code:4000});
    connect(initial);
  }
  check.deadline = setTimeout(replace, 4500);
  // On a network change, let a fresh authenticated snapshot race the old
  // pong. Never send commands on the candidate or replay an in-flight edit.
  if (!remote || config?.portable || navigator.connection?.saveData ||
      performance.now() - lastHandover < 12000) return;
  check.start = setTimeout(() => {
    if (heartbeat !== check || document.hidden || frozen || state.ended || activeStroke ||
        (pending.size && !singleTurn())) return;
    lastHandover = performance.now();
    let fresh;
    try { fresh = check.candidate = openTransport(); } catch { return; }
    fresh.onmessage = event => {
      let frame;
      try { frame = JSON.parse(event.data); } catch { return; }
      if (frame.type !== 'state' || frame.ack || !frame.state?.ink || activeStroke ||
          (pending.size && !singleTurn()) ||
          frame.state.rev < serverState.rev ||
          (frame.state.timing?.version ?? 0) < (serverState.timing?.version ?? 0)) return;
      replace({socket:fresh, frame, backlog:[]});
    };
  }, 1200);
}
function resumeConnection() {
  if (document.hidden) {
    interruptedTurn = null;
    for (const entry of pending.values()) entry.turn = null;
    return stopPrimaryCheck();
  }
  if (!config) return;
  if (socketUp) checkPrimary();
  else connect();
  if(!state.ended)speakerPace?.load();
}
window.addEventListener('online', resumeConnection);
document.addEventListener('visibilitychange', resumeConnection);
navigator.connection?.addEventListener?.('change', resumeConnection);
window.addEventListener('offline', () => {
  if (config?.portable) return;
  resyncing = false;
  if (socket?.readyState === WebSocket.OPEN) socket.close();
});
window.addEventListener('pageshow', resumeConnection);
function assetURL(file) {
  if (typeof file !== 'string') return '';
  const url = new URL(config.asset_base + file, location.origin);
  if (url.origin !== location.origin || !url.pathname.startsWith(config.asset_base)) return '';
  return url.pathname;
}
// Keep decoded nodes in the display window only. The room's private, no-store
// images can then be shown without a second request or a persistent browser cache.
const posters = new Map();
let posterPage = -1;
let requestedView = null, renderedStep = 0;
function confirmView() {
  const view = requestedView;
  if (!view || view.scheduled || document.hidden || view.socket !== socket) return;
  const ready = () => {
    if (view.page !== state.page || view.step !== state.step || state.ended ||
        $('slideBox').classList.contains('awaitingPage')) return false;
    if (!$('engineStage').hidden) return renderedDynamicPage === view.page && renderedStep === view.step;
    return posterPage === view.page && posters.get(view.page)?.ready;
  };
  if (!ready()) return;
  // A compositor opportunity after the decoded poster / dynamic step was
  // installed. This cannot measure the physical projector's scan-out.
  view.scheduled = true;
  requestAnimationFrame(() => requestAnimationFrame(() => {
    if (view !== requestedView) return;
    view.scheduled = false;
    if (view.socket !== socket || document.hidden || !ready()) return;
    requestedView = null;
    if (socket.readyState !== WebSocket.OPEN || socket.bufferedAmount > 16384) return;
    const elapsed = Math.round(performance.now() - view.viewStart);
    if (elapsed > 15000) return;
    try { socket.send(JSON.stringify({type:'latency_view',id:view.id,rev:view.rev,render_ms:elapsed})); } catch {}
  }));
}
let awaitingEnginePage = -1;
let deferredPoster = null;
const posterRetry = button('重新加载此页', retryFailedPoster, 'posterRetry');
posterRetry.hidden = true;
$('slideBox').append(posterRetry);
function showPoster(index, image) {
  // A static export includes the final build of an animated slide. Keep it
  // behind the live player until the engine has chosen the target's first frame.
  if (awaitingEnginePage === index) {
    deferredPoster = image;
    return;
  }
  if (renderedDynamicPage !== index) $('engineStage').hidden = true;
  const previous = $('slideImage');
  if (previous !== image) {
    previous.removeAttribute('id');
    image.id = 'slideImage';
    previous.replaceWith(image);
  }
  posterPage = index;
  $('slideBox').classList.remove('awaitingPage');
  posterRetry.hidden = true;
  if (lastPage === index) fit();
  confirmView();
}
function requestPoster(index, priority, retry = true) {
  if (posters.has(index)) {
    const entry = posters.get(index);
    if (priority === 'high') entry.image.fetchPriority = 'high';
    return entry;
  }
  const image = new Image();
  const entry = { image, ready:false };
  posters.set(index, entry);
  image.draggable = false;
  image.alt = manifest.slides[index].title || '第 ' + (index + 1) + ' 页';
  image.fetchPriority = priority;
  image.onload = async () => {
    try { await image.decode(); } catch { /* A loaded image can still be drawn. */ }
    if (posters.get(index) !== entry) return;
    entry.ready = true;
    if (state.page === index) {
      showPoster(index, image);
      warmNextPoster(index);
    }
  };
  image.onerror = () => {
    if (posters.get(index) !== entry) return;
    if (state.page === index && retry && !state.ended) {
      setTimeout(() => {
        if (posters.get(index) !== entry) return;
        posters.delete(index);
        if (state.page === index && !state.ended) requestPoster(index, 'high', false);
      }, 450);
      return;
    }
    posters.delete(index);
    if (state.page !== index) return;
    image.alt = '第 ' + (visible.indexOf(index) + 1) + ' 页图片加载失败，联网后可重试';
    showPoster(index, image);
    if (renderedDynamicPage !== index || $('engineStage').hidden) {
      $('slideBox').classList.add('awaitingPage');
      posterRetry.hidden = false;
    }
  };
  image.src = assetURL(manifest.slides[index].image);
  return entry;
}
function warmNextPoster(index) {
  if (!display || document.hidden || state.ended || navigator.connection?.saveData) return;
  const next = visible[visible.indexOf(index) + 1];
  if (next !== undefined) requestPoster(next, 'low');
}
function selectPoster(index) {
  const position = visible.indexOf(index);
  posterRetry.hidden = true;
  if (!display) $('slideBox').dataset.waitLabel = '正在加载第 ' + (position + 1) + ' 页…';
  awaitingEnginePage = engine && renderedDynamicPage !== index && !manifest.slides[index].staticOnly ? index : -1;
  deferredPoster = null;
  if (awaitingEnginePage === index) $('slideBox').classList.add('awaitingPage');
  for (const [page, entry] of posters) {
    if (page === index || page === visible[position - 1] || page === visible[position + 1]) continue;
    posters.delete(page);
    if (!entry.ready && !entry.image.isConnected) entry.image.removeAttribute('src');
  }
  const requested = requestPoster(index, 'high');
  if (requested.ready) {
    showPoster(index, requested.image);
    warmNextPoster(index);
  } else if (renderedDynamicPage !== index || $('engineStage').hidden) {
    // On a cold jump retain the previous poster until the target image or
    // dynamic frame is ready. Never draw the new page's marks over the old one.
    $('slideBox').classList.add('awaitingPage');
  }
}
function holdingPoster() {
  return (posterPage >= 0 || renderedDynamicPage >= 0) &&
    $('slideBox').classList.contains('awaitingPage');
}
function retryFailedPoster() {
  if (manifest && !state.ended && !(remote && readMode) && !posterRetry.hidden && !posters.has(state.page))
    selectPoster(state.page);
}
window.addEventListener('online', retryFailedPoster);
function stepCount(index) {
  return Math.max(0, Number(engine?.stepCount(index) ?? manifest?.slides?.[index]?.steps) || 0);
}
function pageTarget(delta, direct = false) {
  if (state.ended) return;
  const step = Math.min(state.step, effectiveSteps(state.page));
  if (!direct && delta > 0 && step < effectiveSteps(state.page)) {
    send({ type: 'set', patch: { step: step + 1 } });
    return;
  }
  if (!direct && delta < 0 && step > 0) {
    send({ type: 'set', patch: { step: step - 1 } });
    return;
  }
  const target = visible[visible.indexOf(state.page) + delta];
  if (target === undefined) return notify(delta > 0 ? '已到最后一页' : '已到第一页');
  gotoPage(target, !direct && delta < 0 ? effectiveSteps(target) : 0);
}
function gotoPage(index, step = 0) {
  if (!visible.includes(index)) return;
  send({ type: 'set', patch: { page: index, step, zoom: 1, cx: 0.5, cy: 0.5, media: {} } });
}
function setView(z, cx = state.cx, cy = state.cy) {
  const zoom = clamp(z, 1, 6),
    edge = 0.5 / zoom;
  return { zoom, cx: clamp(cx, edge, 1 - edge), cy: clamp(cy, edge, 1 - edge) };
}
function fit() {
  if (holdingPoster()) return;
  const wrap = $('stageWrap').getBoundingClientRect();
  if (!wrap.width || !wrap.height || !manifest) return;
  const slide = manifest.slides?.[state.page] || manifest;
  const ratio =
    (Number(slide.width) || Number(manifest.width) || 16) /
    (Number(slide.height) || Number(manifest.height) || 9);
  const w = Math.min(wrap.width, wrap.height * ratio);
  $('slideBox').style.width = w + 'px';
  $('slideBox').style.height = w / ratio + 'px';
  transform();
  paint();
}
function transform() {
  if (holdingPoster()) return;
  const { zoom, cx, cy } = panPreview || state;
  $('viewPlane').style.transform =
    'translate(' + (0.5 - cx * zoom) * 100 + '%,' + (0.5 - cy * zoom) * 100 + '%) scale(' + zoom + ')';
  $('zoomLabel').textContent = Math.round(zoom * 100) + '%';
}
// Saved ink and the moving pen have different lifetimes. Repaint the saved
// layer only when its page changes; pointer events share one frame callback.
const emptyInk = [];
let paintFrame = 0;
let savedInk = null;
let savedPage = -1;
function drawLine(ctx, stroke, width, height) {
  if (!stroke?.points?.length) return;
  ctx.lineWidth = Math.max(0.5, (stroke.width || 0.003) * width);
  ctx.lineCap = ctx.lineJoin = 'round';
  ctx.strokeStyle = ctx.fillStyle = stroke.color || '#ee504a';
  const [x, y] = stroke.points[0];
  ctx.beginPath();
  if (stroke.points.length === 1) {
    ctx.arc(x * width, y * height, ctx.lineWidth / 2, 0, Math.PI * 2);
    ctx.fill();
    return;
  }
  ctx.moveTo(x * width, y * height);
  for (let i = 1; i < stroke.points.length; i++) {
    const [px, py] = stroke.points[i];
    ctx.lineTo(px * width, py * height);
  }
  ctx.stroke();
}
function sizeLayer(canvas, width, height) {
  if (canvas.width === width && canvas.height === height) return false;
  canvas.width = width;
  canvas.height = height;
  return true;
}
let hadPreview = false;
function paint() {
  if (paintFrame) return;
  paintFrame = requestAnimationFrame(() => {
    paintFrame = 0;
    const box = $('slideBox'),
      w = box.clientWidth,
      h = box.clientHeight;
    if (!w || !h) return;
    const ratio = Math.min(2, devicePixelRatio || 1);
    const strokes = state.ink?.[state.page] || emptyInk;
    const saved = $('inkCanvas'),
      preview = $('previewInk');
    const pixelsWide = Math.round(w * ratio), pixelsHigh = Math.round(h * ratio);
    const pageChanged = savedPage !== state.page;
    if (strokes.length) {
      const resized = sizeLayer(saved, pixelsWide, pixelsHigh);
      if (resized || savedInk !== strokes || pageChanged) {
        const ctx = saved.getContext('2d');
        ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
        ctx.clearRect(0, 0, w, h);
        for (const line of strokes) {
          if (!erasing(line.id)) drawLine(ctx,line,w,h);
        }
      }
    } else sizeLayer(saved, 1, 1);
    savedInk = strokes;
    savedPage = state.page;
    if (!inkPreviews.size && !activeStroke) {
      if (pageChanged || tool !== 'pen') sizeLayer(preview, 1, 1);
      else if (hadPreview) preview.getContext('2d').clearRect(0, 0, w, h);
      hadPreview = false;
      return;
    }
    sizeLayer(preview, pixelsWide, pixelsHigh);
    const live = preview.getContext('2d');
    live.setTransform(ratio, 0, 0, ratio, 0, 0);
    if (hadPreview) live.clearRect(0, 0, w, h);
    hadPreview = true;
    for (const {stroke} of inkPreviews.values()) {
      if (stroke.id !== activeStroke?.id && !erasing(stroke.id)) drawLine(live, stroke, w, h);
    }
    if (activeStroke) drawLine(live, activeStroke, w, h);
  });
}
let renderedDynamicPage = -1;
function settlePoster(index) {
  if (awaitingEnginePage !== index) return;
  awaitingEnginePage = -1;
  const image = deferredPoster;
  deferredPoster = null;
  if (image) showPoster(index, image);
}
function fallBackToPoster(index) {
  const waitingForImage = renderedDynamicPage !== index && posterPage !== index;
  renderedDynamicPage = -1;
  settlePoster(index);
  if (!waitingForImage || posterPage === index) $('engineStage').hidden = true;
  if (posterPage !== index || !posters.get(index)?.ready) {
    $('slideBox').classList.add('awaitingPage');
    posterRetry.hidden = posters.has(index);
  }
}
async function renderSlide(index, step) {
  const current = ++renderEpoch;
  if (renderedDynamicPage !== index && !$('slideBox').classList.contains('awaitingPage'))
    $('engineStage').hidden = true;
  if (!engine) return;
  try {
    const dynamic = await engine.show(index, step);
    if (current !== renderEpoch) return;
    if (dynamic) {
      renderedDynamicPage = index;
      renderedStep = step;
      $('engineStage').hidden = false;
      settlePoster(index);
    } else fallBackToPoster(index);
    if (dynamic && $('slideBox').classList.contains('awaitingPage')) {
      $('slideBox').classList.remove('awaitingPage');
      posterRetry.hidden = true;
      fit();
    }
    if (display) {
      reportCapability(index, dynamic ? stepCount(index) : 0, dynamic);
      updateStepLabel();
      confirmView();
    }
    if (display && !dynamic && (manifest.slides[index]?.steps || 0) > 0)
      notify('当前页使用静态备用画面。');
    await updateMedia(true);
  } catch {
    if (current === renderEpoch) {
      fallBackToPoster(index);
      reportCapability(index, 0, false);
      updateStepLabel();
      confirmView();
    }
  }
}
function mediaTime(media, now = Date.now()) {
  const position = Math.max(0, Number(media?.time) || 0);
  if (media?.action !== 'play' || !media.at) return position;
  return position + Math.max(0, (now - media.at) / 1000);
}
async function updateMedia(force = false) {
  if (!engine || (remote && readMode) || renderedDynamicPage !== state.page || $('engineStage').hidden) return;
  const action = state.media?.action;
  const key = JSON.stringify([state.page, state.media]);
  if (!action || (!force && lastMedia === key)) return;
  lastMedia = key;
  try {
    await engine.setMedia({ ...state.media, time: mediaTime(state.media) });
    mediaBlocked = false;
    $('visualPanel').classList.remove('sound-request');
    $('mediaNotice').hidden = true;
  } catch {
    if (!display) return;
    mediaBlocked = true;
    $('visualPanel').classList.add('sound-request');
    $('mediaText').textContent = '请点击幻灯片内的「启用影音」以允许声音。';
    $('mediaNotice').hidden = false;
  }
}
function updateNextPreview() {
  if (display || !manifest || (remote && !readMode)) return;
  const position = visible.indexOf(state.page), next = visible[position + 1];
  $('nextPreview').hidden = next === undefined;
  if (next === undefined) return;
  const slide = manifest.slides[next], src = assetURL(slide.thumb || slide.image);
  if ($('nextImage').getAttribute('src') !== src) $('nextImage').src = src;
  $('nextTitle').textContent = slide.title || '第 ' + (position + 2) + ' 页';
}
function render() {
  if (!manifest) return;
  const slide = manifest.slides[state.page];
  if (!slide) return;
  if (state.page !== lastPage) {
    cancelPen(lastPage);
    pointers.clear();
    surface.classList.remove('erasing');
    gesture = activeStroke = panPreview = null;
    clearInkPreviews();
    clearLaser();
    // All canvases share the same decoded-page barrier. A slow phone must
    // not draw the current page's ink on the previous slide while it loads.
    if (!(remote && readMode)) selectPoster(state.page);
    $('notes').textContent = publicRoom && !('notes' in slide)
      ? '作者未公开演讲稿备注。' : slide.notes?.trim() || '本页没有演讲备注。';
    $('notes').classList.toggle('empty', !slide.notes?.trim());
    const position = visible.indexOf(state.page);
    const pageLabel = '第 ' + (position + 1) + ' 页';
    $('app').style.setProperty('--deck-progress', String((position + 1) / visible.length));
    $('notesPage').textContent = pageLabel;
    const slideTitle = String(slide.title || '').trim();
    $('notesTitle').textContent = slideTitle || pageLabel;
    $('speakerPanel').classList.toggle('plainTitle', !slideTitle || /^第\s*\d+\s*页$/u.test(slideTitle));
    $('mediaControl').hidden = !(slide.media && manifest.dynamic && !slide.staticOnly);
    $('notes').scrollTop = 0;
    if (lastPage >= 0 && !display && !matchMedia('(prefers-reduced-motion: reduce)').matches) {
      $('notes').animate?.(
        [
          { opacity: 0.55, transform: 'translateY(3px)' },
          { opacity: 1, transform: 'translateY(0)' },
        ],
        { duration: 170, easing: 'ease-out' },
      );
    }
    updateNextPreview();
    $('mediaNotice').hidden = true;
    $('visualPanel').classList.remove('sound-request');
    lastPage = state.page;
    fit();
  }
  $('counter').textContent = String(visible.indexOf(state.page) + 1) + ' / ' + visible.length;
  updateStepLabel();
  updateInkTools();
  const key = state.page + ':' + state.step + ':' + !!engine;
  if (pageKey !== key) {
    pageKey = key;
    if (!(remote && readMode)) renderSlide(state.page, state.step);
  } else if (!mediaTask) {
    mediaTask = updateMedia().finally(() => (mediaTask = null));
  }
  transform();
  // Reconcile on every state change (also in manuscript view). An erase
  // can follow the commit before the browser's next paint callback.
  if (state.ended) {
    clearInkPreviews();
    deferredErases.length = 0;
  }
  else if (inkPreviews.size) {
    for (const stroke of state.ink[state.page] || []) dropInkPreview(stroke.id);
  }
  paint();
  if (deferredErases.length) queueMicrotask(flushDeferredErases);
  status();
  updateClock();
  if (state.ended) { clearLaser(); finish(); }
}
const inkPreviews = new Map();
const deferredErases = [];
let previewSince = 0, lastPan = 0;
function dropInkPreview(id) {
  const preview = inkPreviews.get(id);
  if (!preview) return;
  clearTimeout(preview.timer);
  inkPreviews.delete(id);
}
function clearInkPreviews() {
  for (const id of inkPreviews.keys()) dropInkPreview(id);
}
function erasing(id) {
  return gesture?.erased?.has(id) || deferredErases.some(edit => edit.ids.has(id));
}
function flushDeferredErases() {
  // Preserve one undo group per swipe. An erase on another socket can reach
  // the NAS before the originator's ink; send it only once that ink exists.
  while (deferredErases.length) {
    const {page, ids, waiting} = deferredErases[0];
    const lines = state.ink[page] || [];
    for (const line of lines) waiting.delete(line.id);
    if (waiting.size) return;
    deferredErases.shift();
    savedInk = null;
    if (lines.some(line => ids.has(line.id))) send({type:'erase', page, ids:[...ids]});
    paint();
    updateInkTools();
  }
}
const cap = new Map();
$('engineStage').addEventListener('engineaudioenabled', () => action('activate'));
$('engineStage').addEventListener('enginefallback', (e) => {
  const index = e.detail?.index;
  if (index === state.page) {
    fallBackToPoster(index);
    reportCapability(index, 0, false);
    updateStepLabel();
    notify('此页影音与当前设备不兼容，已使用静态画面。');
  }
});
function updateStepLabel() {
  const pos = visible.indexOf(state.page);
  const steps = effectiveSteps(state.page);
  $('stepLabel').textContent = steps ? '动画 ' + Math.min(steps, state.step) + ' / ' + steps : '';
  const nav = document.querySelector('.nav');
  const unavailable = remote && (!socketUp || !displayConnected);
  nav.querySelector('[data-action=prev]').disabled = unavailable || (pos === 0 && Math.min(state.step, steps) === 0);
  nav.querySelector('[data-action=next]').disabled = unavailable || (pos === visible.length - 1 && state.step >= steps);
  $('pageButton').setAttribute(
    'aria-label',
    '选择放映页，当前第 ' + (pos + 1) + ' 页，共 ' + visible.length + ' 页',
  );
}
function effectiveSteps(i) {
  return cap.has(i) ? cap.get(i) : stepCount(i);
}
function sendTransient(obj) {
  // Let transient motion yield to navigation and the final ink transaction.
  const transient = (obj.type === 'laser' || obj.type === 'trail') && !obj.last && !obj.released;
  if (socketUp && (!remote || displayConnected) && (!transient || socket.bufferedAmount < 4096)) {
    try {
      socket.send(JSON.stringify(obj));
    } catch {}
  }
  if (display) channel?.postMessage({ kind: 'transient', event: obj, offline: !socketUp });
  if (presenter && !socketUp) channel?.postMessage({ kind: 'transmit', event: obj });
}
const beam = laserOverlay($('laserTrail'), () => panPreview || state);
const seenLaserPackets = new Set();
let laserInput = null, laserHoldTimer, laserFlushTimer, laserKeepalive;
let legacyTip;
function rememberLaser(packet) {
  if (seenLaserPackets.has(packet)) return false;
  seenLaserPackets.add(packet);
  if (seenLaserPackets.size > 256) seenLaserPackets.delete(seenLaserPackets.values().next().value);
  return true;
}
function drawLaser(event) {
  if (state.ended || document.hidden || !Number.isFinite(event.x) || !Number.isFinite(event.y)) return;
  if (event.packet && !rememberLaser(event.packet)) return;
  const pts = event.points?.length ? event.points : [[event.x, event.y]];
  let key = event.gesture;
  if (!key) {
    // Previous players include the end of the last piece as the start of the next.
    const [x,y] = pts[0];
    key = legacyTip && pts.length > 1 && legacyTip.x === x && legacyTip.y === y
      ? legacyTip.key : random();
    legacyTip = {key, x:event.x, y:event.y};
  }
  beam.append(key, pts, event.released === true);
}
// Four decimal places keep a preview within a fraction of one pixel on a
// full 4K slide. The original stroke sent for saving stays at full precision.
const previewPoint = ([x,y]) => [Math.round(x*10000)/10000,Math.round(y*10000)/10000];
function flushLaser(released = false) {
  clearTimeout(laserFlushTimer);
  laserFlushTimer = null;
  if (!laserInput) return;
  const {key, tail, pending} = laserInput;
  const pts = tail ? [tail, ...pending] : pending.slice();
  if (!pts.length) return;
  const tip = pts.at(-1);
  const packet = random();
  rememberLaser(packet);
  const samples = pts.map(previewPoint);
  sendTransient({type:'laser', page:state.page, x:samples.at(-1)[0], y:samples.at(-1)[1], points:samples, packet,
    gesture:key, released});
  laserInput.tail = tip;
  pending.length = 0;
}
function emitLaser(x, y) {
  if (!laserInput || !Number.isFinite(x) || !Number.isFinite(y)) return;
  const {key, tail, pending} = laserInput;
  const last = pending.at(-1) || tail;
  if (last && last[0] === x && last[1] === y) return;
  const point = [x,y];
  beam.append(key,[point]);
  // Preserve first and last samples and stay inside the server's 16-point limit.
  if (pending.length >= 15) laserInput.pending = pending.filter((_, i) => i % 2 === 0);
  laserInput.pending.push(point);
  if (!tail) flushLaser();
  else if (!laserFlushTimer) laserFlushTimer = setTimeout(flushLaser, 40);
}
function beginLaser(g, mouse) {
  function start() {
    if (gesture !== g || state.ended || frozen || document.hidden) return;
    laserInput = {key:random(), tail:null, pending:[]};
    emitLaser(...documentPoint(g.last));
    laserKeepalive = setInterval(() => {
      if (!laserInput?.tail || laserInput.pending.length) return;
      beam.append(laserInput.key,[laserInput.tail]);
      flushLaser();
    }, 500);
  }
  if (mouse) laserHoldTimer = setTimeout(start, 180);
  else start();
}
function endLaserPath() {
  clearTimeout(laserHoldTimer);
  clearInterval(laserKeepalive);
  if (!laserInput) return;
  flushLaser(true);
  if (laserInput.tail) beam.append(laserInput.key,[laserInput.tail],true);
  laserInput = null;
}
function clearLaser() {
  clearTimeout(laserHoldTimer);
  clearTimeout(laserFlushTimer);
  clearInterval(laserKeepalive);
  laserFlushTimer = laserInput = legacyTip = null;
  beam.clear();
}
function drawTransient(m) {
  if (!m) return;
  if (m.type === 'trail' && m.last && deferredErases.length) {
    for (const edit of deferredErases) edit.waiting.delete(m.stroke.id);
    queueMicrotask(flushDeferredErases);
  }
  if (m.page !== state.page) return;
  if (m.type === 'laser') return drawLaser(m);
  if (m.type === 'trail') {
    const id = m.stroke.id;
    dropInkPreview(id);
    if (!m.last && !state.ended && !state.ink[state.page]?.some(s => s.id === id)
        && !serverState.ink[state.page]?.some(s => s.id === id)) {
      // The server explicitly cancels abandoned or rejected strokes. Older
      // servers and local presenter channels have no socket lifecycle signal.
      const timer = m.managed ? null : setTimeout(() => { dropInkPreview(id); paint(); }, 15000);
      if (inkPreviews.size >= 64) dropInkPreview(inkPreviews.keys().next().value);
      inkPreviews.set(id, {stroke:m.stroke, timer, released:m.released === true && m.managed === true});
    }
    paint();
  }
  if (m.type === 'capability' && !display && Number.isInteger(m.steps) && m.steps >= 0) {
    cap.set(m.page, m.steps);
    if (m.dynamic === false) $('engineStage').hidden = true;
    updateStepLabel();
  }
}
function emitTrail({cancel = false, force = false, released = false, page = state.page} = {}) {
  if (!activeStroke) return;
  const now = performance.now();
  if (!cancel && !force && now - previewSince < 85) return;
  previewSince = now;
  const pts = activeStroke.points,
    step = Math.max(1, Math.ceil(pts.length / 90));
  const preview = pts.filter((_, i) => i % step === 0 || i === pts.length - 1).map(previewPoint);
  const event = { type: 'trail', page, stroke: { ...activeStroke, points: preview }, last:cancel, released };
  if (released && presenter && !socketUp && channel) drawTransient(event);
  sendTransient(event);
}
function cancelPen(page = state.page) {
  if (!activeStroke) return;
  emitTrail({cancel:true, page});
  dropInkPreview(activeStroke.id);
  activeStroke = null;
  if (gesture?.type === 'pen') gesture = null;
  paint();
}
function gridPoint(e) {
  const b = $('slideBox').getBoundingClientRect();
  return { x: (e.clientX - b.left) / b.width, y: (e.clientY - b.top) / b.height };
}
function documentPoint(p, view = panPreview || state) {
  return [
    clamp(view.cx + (p.x - 0.5) / view.zoom, 0, 1),
    clamp(view.cy + (p.y - 0.5) / view.zoom, 0, 1),
  ];
}
function pinchStart() {
  const [a, b] = [...pointers.values()];
  const m = { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 };
  const box = $('slideBox');
  return {
    type: 'pinch',
    len: Math.hypot((a.x - b.x) * box.clientWidth, (a.y - b.y) * box.clientHeight) || 1,
    zoom: (panPreview || state).zoom,
    anchor: documentPoint(m),
  };
}
function eraseAt(p, pointerType) {
  const box = $('slideBox'), radius = pointerType === 'touch' ? 16 : 10;
  const point = documentPoint(p), previous = gesture.eraseFrom || point;
  const width = box.clientWidth * state.zoom, height = box.clientHeight * state.zoom;
  const ids = gesture.erased;
  const before = ids.size;
  for (const line of state.ink[state.page] || []) {
    if (!ids.has(line.id) && hitStroke(line,previous,point,width,height,radius)) ids.add(line.id);
  }
  for (const {stroke, released} of inkPreviews.values()) {
    if (released && !ids.has(stroke.id) && hitStroke(stroke,previous,point,width,height,radius)) ids.add(stroke.id);
  }
  gesture.eraseFrom = point;
  surface.style.setProperty('--eraser-x',(100*p.x)+'%');
  surface.style.setProperty('--eraser-y',(100*p.y)+'%');
  surface.style.setProperty('--eraser-tip',(2*radius)+'px');
  surface.classList.add('erasing');
  if (ids.size !== before) { savedInk = null; paint(); }
}
function stageDown(e) {
  if (remote && (!socketUp || !displayConnected)) return notify('播放设备恢复连接后即可操作画面。');
  if (state.ended || frozen || e.button !== 0) return;
  const p = gridPoint(e);
  pointers.set(e.pointerId, p);
  try {
    e.currentTarget.setPointerCapture(e.pointerId);
  } catch {}
  if (e.pointerType === 'touch' && tool === 'hand') wake();
  if (pointers.size === 2) {
    if (gesture?.type === 'laser') endLaserPath();
    if (gesture?.erased) {
      surface.classList.remove('erasing');
      savedInk = null;
      paint();
    }
    cancelPen();
    gesture = pinchStart();
    return;
  }
  if (pointers.size !== 1) return;
  gesture = {
    type: tool,
    start: p,
    last: p,
    view: { zoom: state.zoom, cx: state.cx, cy: state.cy },
    time: performance.now(),
    moved: false,
  };
  const [x, y] = documentPoint(p);
  if (tool === 'eraser') {
    gesture.erased = new Set();
    eraseAt(p,e.pointerType);
  }
  if (tool === 'pen') {
    activeStroke = { id: random(), color: $('inkColor').value, width: 0.0038, points: [[x, y]] };
    emitTrail({force:true});
    paint();
  }
  if (tool === 'laser') {
    endLaserPath();
    beginLaser(gesture, e.pointerType === 'mouse');
  }
}
function panChange(view, final = false) {
  panPreview = view;
  transform();
  const now = performance.now();
  if (final || now - lastPan > 70) {
    lastPan = now;
    send({ type: 'set', patch: view });
  }
}
function stageMove(e) {
  if (!pointers.has(e.pointerId)) {
    if (e.pointerType === 'mouse' && (e.clientY < 72 || e.clientY > innerHeight - 72)) wake();
    return;
  }
  if (gesture?.type === 'laser' && e.pointerType === 'mouse' && !(e.buttons & 1)) {
    endLaserPath();
    pointers.delete(e.pointerId);
    gesture = null;
    return;
  }
  const p = gridPoint(e);
  pointers.set(e.pointerId, p);
  if (!gesture) return;
  if (gesture.type === 'pinch' && pointers.size >= 2) {
    const [a, b] = [...pointers.values()],
      box = $('slideBox');
    const len = Math.hypot((a.x - b.x) * box.clientWidth, (a.y - b.y) * box.clientHeight);
    const z = clamp((gesture.zoom * len) / gesture.len, 1, 6),
      mx = (a.x + b.x) / 2,
      my = (a.y + b.y) / 2;
    panChange(setView(z, gesture.anchor[0] - (mx - 0.5) / z, gesture.anchor[1] - (my - 0.5) / z));
    return;
  }
  gesture.last = p;
  if (Math.abs(gesture.start.x - p.x) + Math.abs(gesture.start.y - p.y) > 0.013) gesture.moved = true;
  if (gesture.type === 'hand' && gesture.view.zoom > 1) {
    const v = gesture.view;
    panChange(
      setView(v.zoom, v.cx + (gesture.start.x - p.x) / v.zoom, v.cy + (gesture.start.y - p.y) / v.zoom),
    );
  } else if (gesture.type === 'laser') {
    for (const sample of e.getCoalescedEvents?.() || []) emitLaser(...documentPoint(gridPoint(sample)));
    emitLaser(...documentPoint(p));
  } else if (gesture.type === 'pen' && activeStroke) {
    for (const pt of e.getCoalescedEvents?.().length ? e.getCoalescedEvents() : [e]) {
      const loc = documentPoint(gridPoint(pt)),
        last = activeStroke.points.at(-1);
      if (Math.abs(last[0] - loc[0]) + Math.abs(last[1] - loc[1]) > 0.0005)
        activeStroke.points.push(loc);
    }
    if (activeStroke.points.length > 1500)
      activeStroke.points = activeStroke.points.filter(
        (_, i) => i % 2 === 0 || i === activeStroke.points.length - 1,
      );
    emitTrail();
    paint();
  } else if (gesture.type === 'eraser') {
    eraseAt(p,e.pointerType);
  }
}
function stageUp(e) {
  if (!pointers.delete(e.pointerId) || !gesture) return;
  const g = gesture,
    final = gridPoint(e);
  if (g.type === 'eraser') {
    if (e.type === 'pointerup') eraseAt(final,e.pointerType);
    surface.classList.remove('erasing');
    savedInk = null;
  }
  gesture = null;
  if (g.type === 'laser') {
    if (e.type === 'pointerup') emitLaser(...documentPoint(final));
    endLaserPath();
    return;
  }
  if (g.type === 'pinch' || (g.type === 'hand' && panPreview)) {
    if (panPreview) panChange(panPreview, true);
    panPreview = null;
  } else if (g.type === 'pen' && activeStroke) {
    if (e.type === 'pointerup') {
      // Keep the final preview visible until this exact stroke is in shared ink.
      emitTrail({force:true, released:true});
      if (!send({type:'ink', page:state.page, stroke:activeStroke})) cancelPen();
    } else cancelPen();
    activeStroke = null;
  } else if (g.type === 'eraser' && e.type === 'pointerup' && g.erased.size) {
    const waiting = new Set([...g.erased].filter(id => inkPreviews.get(id)?.released));
    deferredErases.push({page:state.page, ids:g.erased, waiting});
    flushDeferredErases();
    updateInkTools();
  } else if (g.type === 'hand' && e.type === 'pointerup') {
    const dx = final.x - g.start.x,
      dy = final.y - g.start.y;
    if (Math.abs(dx) > 0.14 && Math.abs(dx) > Math.abs(dy) * 1.5) pageTarget(dx < 0 ? 1 : -1);
    else if (display && !g.moved && e.pointerType === 'mouse') pageTarget(1);
  }
  transform();
  paint();
}
const surface = $('gestureSurface');
surface.addEventListener('pointerdown', stageDown);
surface.addEventListener('pointermove', stageMove);
surface.addEventListener('pointerup', stageUp);
surface.addEventListener('pointercancel', stageUp);
surface.addEventListener('lostpointercapture', e => {
  if ((gesture?.type === 'laser' || gesture?.type === 'pen') && pointers.has(e.pointerId)) stageUp(e);
});
window.addEventListener('blur', () => {
  if (activeStroke) { cancelPen(); pointers.clear(); }
  if (gesture?.type === 'laser') {
    endLaserPath();
    pointers.clear();
    gesture = null;
  }
});
document.addEventListener('visibilitychange', () => {
  if (document.hidden) {
    clearLaser();
    if (activeStroke) { cancelPen(); pointers.clear(); }
  }
  else if (display && manifest && posters.get(state.page)?.ready) warmNextPoster(state.page);
});
surface.addEventListener(
  'wheel',
  (e) => {
    if (!e.ctrlKey && !e.metaKey) return;
    e.preventDefault();
    const p = gridPoint(e),
      a = documentPoint(p),
      z = clamp(state.zoom * Math.exp(-e.deltaY * 0.008), 1, 6);
    send({ type: 'set', patch: setView(z, a[0] - (p.x - 0.5) / z, a[1] - (p.y - 0.5) / z) });
  },
  { passive: false },
);
function setTool(next) {
  if (tool === 'pen' && next !== tool) cancelPen();
  if (tool === 'laser' && next !== tool) {
    endLaserPath();
    if (gesture?.type === 'laser') gesture = null;
  }
  if (next !== tool && gesture?.erased) {
    gesture = null;
    surface.classList.remove('erasing');
    savedInk = null;
    paint();
  }
  tool = next;
  surface.dataset.tool = next;
  document
    .querySelectorAll('[data-tool]')
    .forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.tool === next)));
  updateInkTools();
}
function updateInkTools() {
  const hasMarks = !!state.ink?.[state.page]?.length;
  const canUndo = hasMarks || state.erasures?.some(group => group.page === state.page)
    || deferredErases.some(edit => edit.page === state.page);
  $('inkTools').hidden = tool !== 'pen' && tool !== 'eraser' && !canUndo;
  $('inkColor').hidden = tool !== 'pen';
  $('inkTools').querySelector('[data-action=undo]').disabled = !canUndo;
  $('inkTools').querySelector('[data-action=clear]').disabled = !hasMarks;
}
function setMode(read) {
  if (read && !display) cancelPen();
  if (!read) savedInk = null;
  readMode = read;
  if (read) updateNextPreview();
  document.body.classList.toggle('read', read);
  document.body.classList.toggle('mirror', !read);
  for (const name of ['read', 'mirror'])
    document
      .querySelector('[data-action=' + name + ']')
      .setAttribute('aria-pressed', String((name === 'read') === read));
  requestAnimationFrame(fit);
  if (!read && manifest) {
    if (remote) {
      if (lastPage === state.page) selectPoster(state.page);
      pageKey = ''; render();
    }
    loadEngine();
  } else if (remote && engine) {
    // Muted previews can stop decoding when only the manuscript is visible.
    engine.setMedia({ action:'pause' }).catch(() => {});
  }
}
function enterShow() {
  showEntered = true;
  maybeStartClock();
}
function maybeStartClock() {
  if (!display || !showEntered || state.ended || frozen || resyncing || restoring) return;
  if (!receivedSnapshot && (socketUp || !offlineStartAllowed)) return;
  if (reviewOldClock && receivedSnapshot) {
    reviewOldClock = false;
    if (!temporaryRoom && !offlineDirty && Number.isFinite(state.timing?.since)
        && serverNow() - state.timing.since > 12*3600000) {
      notify('上次计时未暂停，已超过 12 小时。可在「逐页计时」中重新计时。');
    }
  }
  if (!state.timing) send({type:'timer', action:'start'});
  else if (state.timing.suspended && state.timing.since == null && !offlineDirty)
    send({type:'timer', action:'resume'});
}
function toggleTiming() {
  const action = !state.timing ? 'start' : Number.isFinite(state.timing.since) ? 'pause' : 'resume';
  send({ type: 'timer', action });
}
const textWhenChanged = (node, value) => {
  if (node && node.textContent !== value) node.textContent = value;
};
let lastTiming, totalBanked = 0, listedTiming, listedPage, speakerPace;
function updateClock() {
  if (!manifest || (display && modalName !== 'timing')) return;
  const timing = state.timing, pages = timing?.pages;
  if (pages !== lastTiming) {
    totalBanked = Object.values(pages || {}).reduce((total, ms) => total + ms, 0);
    lastTiming = pages;
  }
  const running = Number.isFinite(timing?.since);
  const live = running ? Math.max(0, serverNow() - timing.since) : 0;
  if (speakerPace) speakerPace.paint(pages,visible.indexOf(state.page),live,!timing?'待计时':running?'':'已暂停');
  const total = formatDuration(totalBanked + live);
  const pageTime = formatDuration((pages?.[state.page] || 0) + live);
  const control = !timing ? '开始' : running ? '暂停' : '继续';
  const blocked = state.ended || (remote && (!socketUp || !displayConnected));
  textWhenChanged($('clock'), total);
  textWhenChanged($('pageClock'), pageTime);
  textWhenChanged($('timerToggle'), control);
  $('timerToggle').setAttribute('aria-label', control + '排练计时');
  $('timerToggle').disabled = blocked;
  if (modalName !== 'timing') return;
  textWhenChanged($('timingTotal'), total);
  textWhenChanged($('timingStatus'), !timing ? '尚未开始' : running ? '计时中' : '已暂停');
  textWhenChanged($('timingToggle'), control + '计时');
  if (!$('timingToggle')) return;
  $('timingToggle').disabled = blocked;
  $('timingReset').disabled = !timing || blocked;
  const list = $('timingPages');
  if (listedTiming !== pages || listedPage !== state.page) {
    const items = document.createDocumentFragment();
    for (const [key, ms] of Object.entries(pages || {})) {
      const index = Number(key);
      const row = textNode('li', '');
      const label = '第 ' + (index + 1) + ' 页';
      const title = manifest.slides[index]?.title?.trim();
      row.append(textNode('span', title && title !== label ? label + ' · ' + title : label),
        textNode('strong', formatDuration(ms)));
      if (index === state.page) {
        row.setAttribute('aria-current', 'page');
        row.lastChild.id = 'timingCurrent';
      }
      items.append(row);
    }
    list.replaceChildren(items);
    listedTiming = pages;
    listedPage = state.page;
  }
  textWhenChanged($('timingCurrent'), pageTime);
}
function openTiming() {
  const body = dialog('timing', '逐页计时');
  const summary = textNode('div', '', 'timingSummary');
  const caption = textNode('div', '');
  caption.append(textNode('small', '本场累计'), textNode('strong', '00:00'));
  caption.lastChild.id = 'timingTotal';
  const status = textNode('span', '');
  status.id = 'timingStatus';
  summary.append(caption, status);
  const actions = textNode('div', '', 'row');
  const toggle = button('开始计时', toggleTiming, 'primary');
  toggle.id = 'timingToggle';
  const reset = button('重新计时', confirmReset);
  reset.id = 'timingReset';
  actions.append(toggle, reset);
  const list = textNode('ol', '', 'timingPages');
  list.id = 'timingPages';
  list.setAttribute('aria-label', '已讲页面用时');
  listedTiming = listedPage = null;
  body.append(summary, actions, list);
  updateClock();
}
function confirmReset() {
  const body = dialog('resetTiming', '重新计算本场用时？');
  body.append(textNode('p', '之前各页的用时将被清零，计时会保留当前的运行或暂停状态。'),
    button('取消', openTiming),
    button('清零并重新计时', () => {
      send({ type: 'timer', action: 'reset' });
      openTiming();
    }, 'primary'));
}
function openJump() {
  const b = dialog('jump', '选择放映页');
  const here = Math.max(0,visible.indexOf(state.page)), size = 24;
  const navigation = textNode('div', '', 'jumpNav');
  const grid = textNode('div', '', 'jumpGrid');
  let first = Math.floor(here / size) * size;
  function choose(position) {
    if (!Number.isInteger(position) || visible[position] === undefined) return;
    gotoPage(visible[position]);
    closeDialog();
  }
  for (const [label, direction] of [['上一页', -1], ['下一页', 1]]) {
    const choice = button(label, () => { pageTarget(direction,true); closeDialog(); });
    choice.disabled = visible[here + direction] === undefined;
    navigation.append(choice);
  }
  if (visible.length >= 8) {
    const form = document.createElement('form');
    const input = document.createElement('input');
    input.type = 'number';
    input.min = '1'; input.max = String(visible.length);
    input.inputMode = 'numeric'; input.required = true;
    input.placeholder = String(here + 1);
    input.setAttribute('aria-label','输入放映页码');
    const go = textNode('button','跳转','primary');
    go.type = 'submit';
    form.append(input,textNode('span','/ ' + visible.length),go);
    form.addEventListener('submit', e => { e.preventDefault(); choose(input.valueAsNumber - 1); });
    navigation.append(form);
  }
  b.append(navigation);
  const range = textNode('span','');
  range.setAttribute('aria-live','polite');
  const previous = button('上一组',() => showGroup(first - size));
  const next = button('下一组',() => showGroup(first + size));
  if (visible.length > size) {
    const group = textNode('div','','jumpGroups');
    group.append(previous,range,next);
    b.append(group);
  }
  function showGroup(start) {
    first = start;
    const end = Math.min(first+size,visible.length);
    previous.disabled = first === 0; next.disabled = end === visible.length;
    range.textContent = (first + 1) + ' – ' + end + ' 页';
    grid.replaceChildren();
    // Never create hundreds of image elements when opening a long deck.
    for (let pos = first; pos < end; pos++) {
      const slide = manifest.slides[visible[pos]], label = '第 ' + (pos + 1) + ' 页';
      const item = button('',() => choose(pos),pos === here ? 'current' : '');
      const img = new Image();
      img.alt = ''; img.loading = 'lazy'; img.decoding = 'async';
      if (slide.thumb || !navigator.connection?.saveData)
        img.src = assetURL(slide.thumb || slide.image);
      item.append(img,textNode('span',String(pos + 1)));
      item.title = slide.title || label;
      item.setAttribute('aria-label',slide.title ? label + '，' + slide.title : label);
      if (pos === here) item.setAttribute('aria-current','page');
      grid.append(item);
    }
  }
  b.append(grid);
  showGroup(first);
}
async function externalEnd(body) {
  const info = config.integration;
  const tip = textNode('p', '正在确认关联账号…');
  const actions = textNode('div', '', 'endChoices');
  const choose = (label, choice, proof) => {
    const control = button(label, () => {
      if (choice === 'cancel') return closeDialog();
      if (!socketUp || restoring || offlineDirty) return notify('等待恢复连接后可结束本场放映。');
      if (send({type:'end', save:choice === 'save', proof})) closeDialog();
    }, choice === 'save' ? 'primary' : '');
    control.dataset.endChoice = choice;
    return control;
  };
  actions.append(choose('不保存并结束','discard'), choose('继续放映','cancel'));
  body.append(tip,actions);
  try {
    const options = await api('/api/rooms/' + room + '/save-options', undefined, 7500);
    if (!body.contains(tip)) return;
    if (!options.allowed) tip.textContent = '此应用仅允许临时放映，结束后将清除计时和批注。';
    else if (!options.linked) {
      tip.textContent = '本场尚未关联幕间。可先绑定账号，返回后点击「已绑定，重新检查」。';
      const bind = textNode('a', '前往' + info.name + '绑定幕间');
      bind.href = info.bind;
      bind.target = '_blank';
      bind.rel = 'noopener noreferrer';
      actions.prepend(bind, button('已绑定，重新检查', endDialog));
    } else {
      tip.textContent = '保存至 ' + options.name + ' 的幕间个人库。' +
        (options.own ? (options.copy ? '这版文稿已保存，仅新增本次记录。' :
          '将同时保存当前版本与放映记录，文稿约占 ' + Math.max(.01, options.size / 1e6).toFixed(2) + ' MB。')
          : '仅保存你的计时和批注。回看原稿时需重新验证访问权限。');
      actions.prepend(choose('保存并结束','save',options.proof));
    }
  } catch (error) {
    tip.textContent = message(error);
    actions.prepend(button('重试',endDialog));
  }
}
function endDialog() {
  const b = dialog('end', '结束这场放映？');
  if (externalRoom) return externalEnd(b);
  if (publicRoom) {
    b.append(textNode('p', '本场不保存记录。结束后将断开遥控设备，清除临时批注和计时。'));
    const actions = textNode('div', '', 'endChoices');
    const cancel = button('继续放映', closeDialog);
    const end = button('结束放映', () => {
      closeDialog();
      send({type:'end', save:false});
    }, 'primary');
    end.dataset.endChoice = 'discard';
    actions.append(cancel, end);
    b.append(actions);
    return;
  }
  b.append(textNode('p', config?.portable
    ? '保存后可带走本场用时和批注，在幕间文件库导入。选择不保存会丢弃本场记录。'
    : '保存后可回看逐页用时和批注。选择不保存会丢弃本场记录。'));
  if (!socketUp) b.append(textNode('p', config?.portable ? '重新连上这台电脑的助手后会同步选择。' : '播放设备联网后会同步这次选择。', 'fine'));
  const actions = textNode('div', '', 'endChoices');
  for (const [choice, label] of [['save','保存并结束'], ['discard','不保存并结束'], ['cancel','继续放映']]) {
    const control = button(label, () => {
      closeDialog();
      if (choice !== 'cancel') send({ type:'end', save:choice === 'save' });
    }, choice === 'save' ? 'primary' : '');
    control.dataset.endChoice = choice;
    actions.append(control);
  }
  b.append(actions);
}
let finished = '',
  cleanupScheduled = false;
function remoteReview(body) {
  const pages = state.timing?.pages;
  const summary = textNode('p', '', 'timingSummary');
  const total = pages ? formatDuration(Object.values(pages).reduce((sum, ms) => sum + ms, 0)) : '未记录';
  summary.append(textNode('span', '本场累计'), textNode('strong', total));
  const label = textNode('label', '逐页用时', 'reviewLabel');
  label.htmlFor = 'reviewPage';
  const select = document.createElement('select');
  select.id = 'reviewPage';
  for (const [index, slide] of manifest.slides.entries()) {
    const prefix = '第 ' + (index + 1) + ' 页';
    const time = pages?.[index] !== undefined ? formatDuration(pages[index]) : pages ? '未讲' : '未记录';
    const title = slide.title?.trim();
    select.add(new Option(prefix + ' · ' + time + (title && title !== prefix ? ' · ' + title : ''), index));
  }
  select.value = String(state.page);
  const notes = document.createElement('details');
  notes.className = 'reviewNotes';
  const manuscript = textNode('div', '');
  manuscript.tabIndex = 0;
  notes.append(textNode('summary', '查看本页讲稿'), manuscript);
  const nav = textNode('div', '', 'row');
  const previous = button('上一页', () => selectPage(select.selectedIndex - 1));
  const next = button('下一页', () => selectPage(select.selectedIndex + 1));
  nav.append(previous, next);
  function selectPage(index) {
    const slide = manifest.slides[index];
    if (!slide) return;
    select.value = String(index);
    manuscript.textContent = slide.notes?.trim() || '本页没有演讲备注。';
    manuscript.scrollTop = 0;
    previous.disabled = index === 0;
    next.disabled = index === manifest.slides.length - 1;
  }
  select.onchange = () => selectPage(select.selectedIndex);
  selectPage(state.page);
  body.append(summary, label, select, nav, notes);
}
function downloadRecovery() {
  const copy = { room, title: config.title, state: record.state, timing_base: record.timingBase };
  const url = URL.createObjectURL(new Blob([JSON.stringify(copy, null, 2)], { type: 'application/json' }));
  const link = document.createElement('a');
  link.href = url;
  link.download = '放映离线记录-' + room + '.json';
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}
function finish() {
  if (!state.ended) return;
  if (socketUp && [...pending.values()].some((entry) => entry.cmd.type === 'end')) return;
  if (externalRoom) {
    if (finished) return;
    finished = state.discarded ? 'discarded' : 'saved';
    clearInterval(clockTimer);
    const body = dialog('finished', '放映已结束');
    $('dismiss').hidden = true;
    if (remote) {
      body.append(textNode('p','已退出本场遥控。'));
      return;
    }
    body.append(textNode('p',state.discarded ? '本场未保存，已清除临时计时和批注。' : '已保存到关联的幕间账号。'));
    const actions = textNode('div','','row');
    if (!state.discarded && state.archive_path) {
      const view = textNode('a','查看放映记录');
      view.href = state.archive_path;
      actions.append(view);
    }
    const back = textNode('a','返回' + config.integration.name);
    back.href = config.integration.back;
    actions.append(back);
    body.append(actions);
    return;
  }
  if (publicRoom) {
    if (finished) return;
    finished = 'discarded';
    clearInterval(clockTimer);
    const b = dialog('finished', '放映已结束');
    $('dismiss').hidden = true;
    const link = textNode('a', '返回公共作品');
    link.href = '/gallery';
    b.append(textNode('p', '本场批注和计时未保存。'), link);
    return;
  }
  const waitingForHost = config?.portable && owner &&
    (state.discarded ? !discardConfirmed : offlineDirty);
  const outcome = waitingForHost ? 'waiting' : state.discarded ? 'discarded' : 'saved';
  if (finished !== outcome) {
    finished = outcome;
    clearInterval(clockTimer);
    const b = dialog('finished', '放映已结束');
    $('dismiss').hidden = true;
    if (portableUI && owner) {
      if (!waitingForHost) portableUI.finished(b, state.discarded);
    } else if (state.discarded) {
      const link = textNode('a', '返回文件库');
      link.href = '/library';
      if (owner) b.append(link);
    } else if (remote && remoteFinalReceived) remoteReview(b);
    else b.append(textNode('p', remote ? '已退出本场遥控。' : '可查看本次排练的逐页用时、讲稿和批注。'));
    if (!config?.portable && owner && !state.discarded) {
      const a = textNode('a', '查看本场排练记录');
      a.href = '/archive/' + encodeURIComponent(room) + '?view=timing';
      b.append(a);
      if (display && preferences.keep && prepared) {
        b.append(
          button(
            '清理保留在本机的放映包',
            async () => {
              if (offlineDirty) return notify('请等本场批注回传后再清理。');
              await writes;
              await removeRoom(room);
              prepared = preferences.keep = false;
              notify('已清理本机放映包。');
            },
            'linkButton',
          ),
        );
      }
    }
    b.append(textNode('p', '', 'fine'));
    b.lastChild.id = 'syncEnd';
  }
  if (!state.discarded && archivedConflict && recoveryDiffers && owner && !$('saveRecovery')) {
    const recovery = button('下载本机离线副本', downloadRecovery, 'linkButton');
    recovery.id = 'saveRecovery';
    $('dialogBody').append(recovery);
  }
  if ($('syncEnd'))
    $('syncEnd').textContent = state.discarded
      ? !discardConfirmed
        ? config?.portable ? '正在等待放映助手确认丢弃。' : '本机已放弃本场记录。请保持此页打开，或联网后重新打开本场，让 NAS 同步移除记录。'
        : '本场记录未保存。'
      : remote && remoteFinalReceived
      ? '这份回看仅在当前页面保留，刷新或关闭后将结束。'
      : archivedConflict
      ? config?.portable
        ? recoveryDiffers ? '记录已保存在放映包旁。此窗口另有尚未同步的改动，可下载本机副本。' : '记录已保存在放映包旁。'
        : 'NAS 上已有本场归档。本机另存了尚未核对的离线记录。'
      : offlineDirty
      ? config?.portable ? '正在等待放映助手确认保存。请保持此页打开。' : '用时与批注正在本机保存。请保持此页打开，或联网后重新打开同一放映地址。'
      : config?.portable ? '记录已保存在放映包旁。' : '本场记录已归档。';
  if (config?.portable) return;
  const cleanLocal = display || (presenter && record?.ready && state.discarded);
  if (preparing || (state.discarded && !discardConfirmed)) return;
  if (cleanLocal && preferences.keep && prepared && !offlineDirty && !cleanupScheduled) {
    cleanupScheduled = true;
    persist({ state, config: { ...config, state }, dirty: false, ready: true, keep: true });
  }
  if (cleanLocal && !offlineDirty && !pending.size && !preferences.keep && !cleanupScheduled) {
    cleanupScheduled = true;
    writes.finally(() => removeRoom(room)).catch(() => {});
  }
}
async function issueInvite() {
  const body = dialog('invite', '连接遥控设备');
  body.append(textNode('p', '正在生成本场配对邀请…'));
  try {
    const result = await api('/api/rooms/' + room + '/invite', {});
    inviteUrl = new URL(result.url, location.origin).href;
    inviteCode = '';
    inviteExpires = Date.now() + 1000 * (result.expires_in || 180);
    if (modalName === 'invite') showInvite();
  } catch (e) {
    if (modalName === 'invite') {
      body.replaceChildren(textNode('p', message(e)), button('重新生成', issueInvite));
      if (portableUI) {
        portableUI.inviteHelp(body, '');
        body.append(button(display ? '进入放映' : '返回演讲者窗口', startPresentation, 'primary'));
      }
    }
  }
}
let qrLoad;
function loadQR() {
  if (window.QRCode) return Promise.resolve(window.QRCode);
  if (!qrLoad)
    qrLoad = new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = '/static/vendor/qrcode.js';
      script.onload = () => (window.QRCode ? resolve(window.QRCode) : reject(Error('二维码组件未加载')));
      script.onerror = () => {
        qrLoad = null;
        script.remove();
        reject(Error('二维码组件未加载'));
      };
      document.head.append(script);
    });
  return qrLoad;
}
function showInvite() {
  const body = dialog('invite', inviteCode ? '在遥控设备上输入配对码' : '连接遥控设备');
  if (inviteCode) {
    const code = textNode('div', inviteCode, 'code');
    code.setAttribute('role', 'status');
    code.setAttribute('aria-label', '配对码 ' + inviteCode.split('').join(' '));
    body.append(textNode('p', '在刚打开配对页的设备上输入这六位数字。'), code);
  } else {
    body.append(textNode('p', config?.portable ? '手机连到电脑所在的网络后，打开系统相机扫码。' : '用手机或平板扫码，或把配对网址发到另一台电脑。'));
    const can = document.createElement('canvas');
    can.className = 'qr';
    can.setAttribute('aria-label', '遥控配对二维码');
    body.append(can);

    const row = document.createElement('div');
    row.hidden = true;
    row.id = 'inviteAddress';
    row.className = 'fieldRow';
    const field = document.createElement('input');
    field.readOnly = true;
    field.value = inviteUrl;
    field.className = 'field';
    field.setAttribute('aria-label', '配对网址');
    const copy = button('复制网址', async () => {
      try {
        await navigator.clipboard.writeText(inviteUrl);
        copy.textContent = '已复制';
      } catch {
        field.focus();
        field.select();
        copy.textContent = '已选中网址';
      }
    });
    row.append(field, copy);
    const link = button(
      '无法扫码？查看配对网址',
      () => {
        row.hidden = !row.hidden;
        link.setAttribute('aria-expanded', String(!row.hidden));
        if (!row.hidden) {
          field.focus();
          field.select();
        }
      },
      'linkButton',
    );
    link.setAttribute('aria-expanded', 'false');
    link.setAttribute('aria-controls', 'inviteAddress');
    function offerAddress() {
      can.hidden = true;
      row.hidden = false;
      link.hidden = true;
      field.setAttribute('aria-label', '复制此网址在另一台设备打开');
    }
    body.append(link, row);
    can.width = can.height = 224;
    if (inviteUrl)
      loadQR()
        .then((qr) => qr.toCanvas(can, inviteUrl, { width: 224, margin: 3 }))
        .then(() => {
          // The QR library specifies pixel CSS dimensions as well as canvas dimensions.
          can.style.removeProperty('width');
          can.style.removeProperty('height');
        })
        .catch(offerAddress);
    else offerAddress();
  }
  const note = textNode('p', '', 'fine');
  note.id = 'expiry';
  const actions = document.createElement('div');
  actions.className = 'row';
  actions.append(
    button('重新生成', issueInvite),
    button(display ? '进入放映' : '返回演讲者窗口', startPresentation, 'primary'),
  );
  body.append(note, actions);
  if (portableUI) portableUI.inviteHelp(body, inviteUrl, Boolean(inviteCode));
  updateExpiry();
}
function updateExpiry() {
  if (modalName !== 'invite' || !$('expiry')) return;
  const s = Math.ceil((inviteExpires - Date.now()) / 1000);
  $('expiry').textContent = s > 0 ? '本次邀请有效期还剩 ' + s + ' 秒。' : '本次邀请已过期，请重新生成。';
}
async function startPresentation() {
  closeDialog();
  if (display) await fullscreen();
}
const fullButton = document.querySelector('[data-action="full"]');
function updateFullscreenButton() {
  const active = !!(document.fullscreenElement || document.webkitFullscreenElement);
  const label = active ? '退出全屏' : '进入全屏';
  fullButton.setAttribute('aria-label', label);
  fullButton.title = label + ' (F)';
  fullButton.querySelector('span').textContent = active ? label : '全屏';
  fullButton.querySelector('use').setAttribute('href', active ? '#i-collapse' : '#i-expand');
}
document.addEventListener('fullscreenchange', updateFullscreenButton);
document.addEventListener('webkitfullscreenchange', updateFullscreenButton);
updateFullscreenButton();
async function fullscreen() {
  try {
    if (document.fullscreenElement) await document.exitFullscreen();
    else if (document.webkitFullscreenElement && document.webkitExitFullscreen)
      document.webkitExitFullscreen();
    else if (document.documentElement.requestFullscreen)
      await document.documentElement.requestFullscreen();
    else if (document.documentElement.webkitRequestFullscreen)
      document.documentElement.webkitRequestFullscreen();
    else notify('此浏览器可使用系统的全屏或添加到主屏幕功能。');
  } catch {
    notify('浏览器未允许进入全屏，仍可继续放映。');
  }
}
async function offlineDialog() {
  const b = dialog('offline', '准备离线放映');
  const info = textNode(
    'p',
    prepared
      ? '本机已保存完整放映包，可以在断网后使用同机双窗口。'
      : '下载本场所有页面、讲稿、内嵌影音和播放器，供这台设备断网演讲。外链内容需要网络。',
  );
  const label = textNode('label', '结束后在此设备保留放映包', 'check'),
    check = document.createElement('input');
  check.type = 'checkbox';
  check.checked = preferences.keep;
  label.prepend(check);
  const progress = document.createElement('progress');
  progress.hidden = true;
  const detail = textNode('p', '', 'fine'),
    start = button(
      prepared ? '重新准备' : '下载完整放映包',
      async () => {
        if (preparing) return;
        preparing = true;
        start.disabled = true;
        check.disabled = true;
        progress.hidden = false;
        try {
          await writes;
          await prepare(room, { ...config, state }, check.checked, (n, max) => {
            progress.max = max;
            progress.value = n;
            detail.textContent = '正在校验与保存 ' + n + ' / ' + max + ' 项';
          });
          prepared = true;
          preferences.keep = check.checked;
          record = await readRoom(room);
          persist({
            state,
            config: { ...config, state: serverState },
            dirty: offlineDirty,
            baseRev: offlineBase,
            ready: true,
            keep: check.checked,
          });
          await writes;
          detail.textContent = '已校验完整，可以离线放映。';
          start.textContent = '重新准备';
          status();
        } catch (e) {
          detail.textContent = message(e);
        } finally {
          preparing = false;
          if (state.ended) finish();
          check.disabled = false;
          start.disabled = false;
        }
      },
      'primary',
    );
  check.onchange = () => {
    preferences.keep = check.checked;
    if (prepared) persist({ keep: preferences.keep, ready: true });
  };
  b.append(info);
  const affected = manifest.slides.flatMap((slide, i) => {
    if (slide.hidden || !(slide.staticOnly || slide.warnings?.length)) return [];
    const warnings = (slide.warnings || []).map(String).join('，') || '使用静态备用页';
    return ['第 ' + (i + 1) + ' 页 · ' + warnings];
  });
  if (affected.length) {
    const details = document.createElement('details');
    details.append(textNode('summary', '查看 ' + affected.length + ' 页兼容性提示'));
    affected.forEach((msg) => details.append(textNode('p', msg, 'fine')));
    b.append(details);
  }
  b.append(label, progress, detail, start);
  if (prepared)
    b.append(
      button('清理此设备的放映包', async () => {
        if (offlineDirty) return notify('本机有未同步进度，联网回传后可以清理。');
        await writes;
        await removeRoom(room);
        prepared = false;
        record = {};
        preferences.keep = false;
        closeDialog();
        notify('已清理本机放映包。');
      }),
    );
}
async function mediaDialog() {
  const b = dialog('media', '影音控制');
  const field = document.createElement('input');
  field.type = 'number';
  field.min = '0';
  field.step = '1';
  field.placeholder = '秒';
  field.className = 'field';
  const l = textNode('label', '定位到播放时间（秒）');
  l.append(field);
  const act = (action, time) => {
    const at = Date.now();
    const m = { action, at, time: Number.isFinite(time) ? time : mediaTime(state.media, at) };
    send({ type: 'set', patch: { media: m } });
    closeDialog();
  };
  const row = document.createElement('div');
  row.className = 'row';
  row.append(
    button('播放', () => act('play'), 'primary'),
    button('暂停', () => act('pause')),
    button('从头播放', () => act('play', 0)),
  );
  b.append(
    row,
    l,
    button('从此处播放', () => {
      const t = Number(field.value);
      if (field.value && Number.isFinite(t) && t >= 0) act('play', t);
    }),
  );
}
function showKeys() {
  const body = dialog('keys', '键盘快捷键');
  const list = document.createElement('dl');
  list.className = 'shortcuts';
  const shortcuts = [
    ['下一步 / 上一步', ['→', '←']],
    ['直接翻页', ['Page Down', 'Page Up']],
    ['跳到指定页', ['G']],
    ['移动 / 激光笔 / 画笔 / 橡皮', ['H', 'L', 'D', 'E']],
    ['全屏', ['F']],
    ['显示快捷键', ['?']],
  ];
  if (owner) shortcuts.push(['打开演讲者窗口', ['P']]);
  for (const [label, keys] of shortcuts) {
    const row = document.createElement('div'),
      values = document.createElement('dd');
    keys.forEach((k) => values.append(textNode('kbd', k)));
    row.append(textNode('dt', label), values);
    list.append(row);
  }
  body.append(list);
}
function action(name) {
  if (!config) return;
  if (name === 'next' || name === 'prev') return pageTarget(name === 'next' ? 1 : -1);
  if (name === 'jump') return openJump();
  if (name === 'nextPage') return pageTarget(1, true);
  if (name === 'keys') return showKeys();
  if (name === 'read' || name === 'mirror') return setMode(name === 'read');
  if (name === 'undo') {
    const index = deferredErases.map(edit => edit.page).lastIndexOf(state.page);
    if (index < 0) return send({type:'undo', page:state.page});
    deferredErases.splice(index,1);
    savedInk = null;
    paint();
    flushDeferredErases();
    return updateInkTools();
  }
  if (name === 'clear') {
    const page = state.page,
      count = state.ink?.[page]?.length || 0;
    if (!count) return;
    const body = dialog('clear', '清除本页批注？');
    body.append(
      textNode('p', '将清除第 ' + (visible.indexOf(page) + 1) + ' 页已画的 ' + count + ' 笔。'),
      button('取消', closeDialog),
      button(
        '清除本页',
        () => {
          closeDialog();
          send({ type: 'clear', page });
        },
        'primary',
      ),
    );
    return;
  }
  if (name === 'zoomIn' || name === 'zoomOut' || name === 'resetZoom')
    return send({
      type: 'set',
      patch: setView(name === 'resetZoom' ? 1 : state.zoom * (name === 'zoomIn' ? 1.4 : 1 / 1.4)),
    });
  if (name === 'larger' || name === 'smaller') {
    noteSize = clamp(noteSize + (name === 'larger' ? 2 : -2), 14, 40);
    $('notes').style.setProperty('--notes-size', noteSize + 'px');
    return;
  }
  if (name === 'present') {
    const w = window.open('/present/' + room, 'ppt-presenter-' + room, 'popup,width=1160,height=800');
    if (!w) notify('请允许本站弹出窗口后再试。');
    return;
  }
  if (name === 'invite') {
    if (!remoteConnected) return inviteUrl && inviteExpires > Date.now() ? showInvite() : issueInvite();
    const b = dialog('connected', '遥控设备已连接');
    b.append(
      textNode('p', '当前一台设备已获得本场放映的控制权。'),
      button('更换遥控设备', issueInvite),
      button('断开当前遥控器', async () => {
        try {
          await api('/api/rooms/' + room + '/disconnect', {});
          closeDialog();
          notify('已断开遥控器。');
        } catch (e) {
          notify(message(e));
        }
      }),
    );
    return;
  }
  if (name === 'offline' && !temporaryRoom) return portableUI ? portableUI.network() : offlineDialog();
  if (name === 'full') return fullscreen();
  if (name === 'end') return endDialog();
  if (name === 'media') return mediaDialog();
  if (name === 'activate') {
    mediaBlocked = false;
    $('visualPanel').classList.remove('sound-request');
    $('mediaNotice').hidden = true;
    return;
  }
  if (name === 'timer') return toggleTiming();
  if (name === 'report' && remote) return latency.openReport(dialog('report', '网络实测'));
  if (name === 'timing') return openTiming();
}
document.addEventListener('click', (e) => {
  const b = e.target.closest('button[data-action],button[data-tool]');
  if (!b) return;
  if ($('options').contains(b)) $('options').querySelector('summary').focus({ preventScroll: true });
  $('options').open = false;
  wake();
  if (b.dataset.tool) setTool(b.dataset.tool);
  else action(b.dataset.action);
});
document.addEventListener('pointerdown', (e) => {
  if (!$('options').contains(e.target)) $('options').open = false;
});
document.addEventListener('keydown', (e) => {
  if ($('options').open && e.key === 'Escape') {
    $('options').open = false;
    $('options').querySelector('summary').focus();
    e.preventDefault();
    return;
  }
  // Navigation keys scroll a focused long manuscript before they can change slides.
  if (
    e.target === $('notes') &&
    ['ArrowDown', 'ArrowUp', 'Home', 'End', 'PageUp', 'PageDown', ' '].includes(e.key)
  )
    return;
  if (
    !config ||
    e.ctrlKey ||
    e.metaKey ||
    e.altKey ||
    $('panel').open ||
    e.target.closest?.('input,textarea,select')
  )
    return;
  if ($('options').open || (e.target.closest?.('button,a,summary') && [' ', 'Enter'].includes(e.key)))
    return;
  const k = e.key.toLowerCase();
  const actions = {
    arrowright: 'next',
    arrowdown: 'next',
    ' ': 'next',
    arrowleft: 'prev',
    arrowup: 'prev',
    f: 'full',
    g: 'jump',
    '?': 'keys',
    p: 'present',
  };
  if (k === 'pageup' || k === 'pagedown') {
    e.preventDefault();
    pageTarget(k === 'pagedown' ? 1 : -1, true);
  } else if (k === 'home' || k === 'end') {
    e.preventDefault();
    gotoPage(k === 'home' ? visible[0] : visible.at(-1));
  } else if (actions[k] && (k !== 'p' || owner)) {
    e.preventDefault();
    action(actions[k]);
  } else {
    const tools = {l:'laser', d:'pen', e:'eraser', h:'hand'};
    if (Object.hasOwn(tools,k)) setTool(tools[k]);
  }
});
let openingEngine = false,
  engineAttempted = false;
async function loadEngine() {
  if (engineAttempted || openingEngine || !manifest?.dynamic) return;
  if (remote && readMode) return;
  openingEngine = true;
  try {
    const { openEngine } = await import('/static/engine.js');
    engine = await openEngine({ manifest, assetURL, stage: $('engineStage'), muted: !display });
    engineAttempted = true;
    pageKey = '';
    render();
  } catch {
    engineAttempted = true;
    if (display) reportCapability(state.page, 0, false);
    notify('此设备将使用静态备用页。');
  } finally {
    openingEngine = false;
  }
}
function reportCapability(page, steps, dynamic) {
  if (!display) return;
  if (!dynamic) steps = 0;
  cap.set(page, steps);
  const msg = { type: 'capability', page, steps, dynamic };
  if (socketUp) sendTransient(msg);
  else channel?.postMessage({ kind: 'transient', event: msg });
}
async function loadConfig(first) {
  if (owner && !temporaryRoom) record = (await readRoom(room).catch(() => null)) || {};
  serverOffset = Number.isFinite(record?.serverOffset) ? record.serverOffset : 0;
  timingBase = record?.timingBase || 0;
  lastRestoreId = record?.lastRestoreId || '';
  restoreAtTail = !!record?.restoreAtTail;
  try {
    config = first
      ? { ...first.config, state: first.state, server_ms: first.server_ms,
          remote_connected: first.remote_connected, display_connected: first.display_connected }
      : await api('/api/rooms/' + room, undefined, owner && record?.ready ? 2500 : 45000);
    syncTime(config.server_ms);
    if (remote && config.role !== 'remote' && config.role !== 'display') throw Error('此设备尚未配对。');
    if (owner && config.role !== 'display' && config.role !== 'owner' && config.role !== 'presenter')
      throw Error(temporaryRoom ? '请在发起本场放映的浏览器中打开此页。' : '请在已登录的播放设备上打开此页。');
  } catch (e) {
    const unavailable = e instanceof TypeError || e.name === 'TimeoutError' || e.status >= 500;
    if (owner && e.status === 404 && record?.state?.discarded && record.config) {
      // A previous discard reached the NAS before this device received its receipt.
      config = { ...record.config, state:discardedState(record.state) };
      record.dirty = false;
      discardConfirmed = true;
    } else {
      if (!unavailable || !owner || !record?.ready) throw e;
      config = record.config;
      discardConfirmed = record.state?.discarded === true && !record.dirty;
      offlineStartAllowed = true;
      notify('已打开本机离线放映包。');
    }
  }
  prepared = Boolean(record?.ready);
  preferences.keep = Boolean(record?.keep);
  offlineDirty = display && Boolean(record?.dirty);
  offlineBase = record?.baseRev || 0;
  manifest = config.manifest;
  if (!manifest?.slides?.length) throw Error('这份文件还没有可放映的页面。');
  visible = manifest.slides.map((s, i) => (s.hidden ? null : i)).filter((i) => i !== null);
  if (!visible.length) throw Error('所有幻灯片均为隐藏页。');
  serverState = normalize(config.state);
  state = normalize(offlineDirty || (presenter && record?.dirty) ? record.state : config.state);
  if (offlineDirty && !offlineStartAllowed && config.state.ended) {
    if (state.discarded) {
      state = serverState;
      offlineDirty = false;
    } else acceptArchive(config.state);
  }
  if (config.capability && !display) cap.set(config.capability.page, config.capability.steps);
  if (!visible.includes(state.page)) state = { ...state, page: visible[0], step: 0 };
  remoteConnected = !!config.remote_connected;
  displayConnected = !!config.display_connected;
}
async function boot() {
  if (route === 'join') {
    if (!room) return fatal('配对网址无效。');
    $('loading').hidden = true;
    $('joinView').hidden = false;
    const submit = $('pairForm').querySelector('button');
    let standby = null;
    const requestCode = async () => {
      submit.disabled = refresh.disabled = true;
      standby?.stop();
      standby = null;
      try {
        const early = window.pptPairStart;
        delete window.pptPairStart;
        const begin = started => api('/api/join/' + entry + '/begin?warm=1', {}, 12000, started);
        const data = await begin(early).catch(error => {
          // Showing an existing PIN twice is safe. Never replay a PIN attempt.
          if (error.status && ![502,503,504].includes(error.status)) throw error;
          $('pairFeedback').textContent = '网络波动，正在重新获取配对码…';
          return begin();
        });
        if (data.warm) standby = pairTransport(data.warm);
        submit.disabled = false;
        $('pairFeedback').textContent = '';
        if (!$('pairInput').value) $('pairInput').focus();
      } catch (e) {
        $('pairFeedback').textContent = message(e);
      } finally {
        refresh.disabled = false;
      }
    };
    const refresh = button('重新在播放页显示配对码', requestCode, 'linkButton');
    $('joinView').append(refresh);
    $('pairForm').onsubmit = async (e) => {
      e.preventDefault();
      if (submit.disabled) return;
      submit.disabled = refresh.disabled = true;
      $('pairFeedback').textContent = '正在连接放映电脑…';
      try {
        const submitted = performance.now();
        const data = await api('/api/join/' + entry + '/verify',
          { code: $('pairInput').value.trim(), warm: standby?.proof }, 20000);
        const target = new URL(data.url, location.origin);
        const match = target.pathname.match(/^\/remote\/([A-Za-z0-9_-]{8,100})$/);
        if (target.origin !== location.origin || !match ||
            /^pub_[A-Za-z0-9_-]{32}$/.test(match[1]) !== publicRoom ||
            /^ext_[A-Za-z0-9_-]{32}$/.test(match[1]) !== externalRoom)
          throw Error('配对返回地址无效。');
        $('pairInput').value = '';
        try { history.replaceState(null, '', target.pathname); }
        catch { location.replace(target.href); return; }
        room = match[1];
        $('joinView').hidden = true;
        $('loading').hidden = false;
        if (data.warm !== true) { standby?.stop(); standby = null; }
        startPlayer(data.socket_config === true, standby, submitted).catch(err => fatal(message(err)));
        standby = null;
      } catch (err) {
        $('pairFeedback').textContent = message(err);
        submit.disabled = refresh.disabled = false;
        $('pairInput').select();
      }
    };
    await requestCode();
    return;
  }
  if (!room || (!owner && !remote)) return fatal('放映地址无效。');
  return startPlayer();
}
async function startPlayer(paired = false, standby = null, submitted = null) {
  pairSubmitted = submitted;
  const initial = paired ? await (standby || pairTransport())?.claim() : null;
  try {
    await loadConfig(initial?.frame);
  } catch (error) {
    initial?.socket.close();
    throw error;
  }
  if (temporaryRoom) document.querySelector('[data-action=offline]').remove();
  if (config.portable && owner) {
    const {portableControls} = await import('./player-portable.js');
    portableUI = portableControls({api, dialog, textNode, button, notify, issueInvite, loadQR});
    document.querySelector('[data-action=offline]').textContent = '局域网与热点';
  }
  document.body.classList.add(wsRole === 'display' ? 'display' : remote ? 'remote' : 'presenter');
  if (externalRoom && owner) {
    const back = button('返回' + config.integration.name, () => {
      window.open(config.integration.back, '_blank', 'noopener,noreferrer');
    });
    document.querySelector('[data-action=present]').after(back);
  }
  document.title = config.title + ' · ' + (display ? '放映' : '演讲者视图');
  $('title').textContent = config.title;
  $('modeLabel').textContent = display ? '观众画面' : remote ? '遥控器' : '演讲者窗口';
  $('loading').hidden = true;
  $('app').hidden = false;
  if (!remote && !config.portable && !temporaryRoom) navigator.serviceWorker?.register('/sw.js', { scope: '/' }).catch(() => {});
  setTool('hand');
  setMode(!remote || !temporaryRoom || manifest.slides.some(slide => slide.notes?.trim()));
  setupChannel();
  render();
  fit();
  loadEngine();
  connect(initial);
  // Fetch after starting the transport. Display and audience never mount a
  // pace widget, and old prepared packages may predate this optional module.
  if (!display && $('speakerPace')) import('./pace.js').then(({Pace})=>{
    if (state.ended) return;
    const onlineDeck = !temporaryRoom && !config.portable;
    const plan=remote && onlineDeck && config.pace?.length===visible.length ? config.pace : [];
    speakerPace=new Pace({count:visible.length,indices:visible,local:plan,button:$('speakerPace'),
      deck:presenter && onlineDeck ? config.deck_id : null,room:remote && onlineDeck ? room : null,
      refresh:updateClock});
    updateClock();
    if(!remote||config.role!=='remote')speakerPace.load();
  }).catch(()=>{});
  wake();
  const obs = new ResizeObserver(fit);
  obs.observe($('stageWrap'));
  addEventListener('resize', fit);
  if (!state.ended) clockTimer = setInterval(() => {
    if (!document.hidden) updateClock();
    updateExpiry();
  }, 1000);
  updateClock();
  if (display) {
    document.addEventListener('pointermove', (e) => {
      if (document.body.classList.contains('calm') && (e.clientY < 72 || e.clientY > innerHeight - 72))
        wake();
    });
    document.addEventListener('focusin', (e) => {
      if (e.target.closest('.chrome')) wake();
    });
    for (const el of document.querySelectorAll('.chrome')) {
      el.addEventListener('pointerenter', wake);
      el.addEventListener('pointermove', wake);
    }
    let seen = temporaryRoom && remoteConnected;
    if (!temporaryRoom) try {
      seen = sessionStorage.getItem('ppt-shown-' + room) === 'yes';
      sessionStorage.setItem('ppt-shown-' + room, 'yes');
    } catch {}
    if (!seen && !state.ended && (temporaryRoom || config.portable || navigator.onLine) && !offlineDirty && !prepared) await issueInvite();
    else enterShow();
  }
}
boot().catch((e) => fatal(message(e)));
