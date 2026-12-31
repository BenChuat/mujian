const DB = 'ppt-offline-rooms-v1';
export const cacheName = (room) => 'ppt-prepared-v1-' + room;

function openDB() {
  return new Promise((resolve, reject) => {
    const request = indexedDB.open(DB, 1);
    request.onupgradeneeded = () => request.result.createObjectStore('rooms');
    request.onsuccess = () => resolve(request.result);
    request.onerror = () => reject(request.error);
  });
}
async function store(mode, action) {
  const db = await openDB();
  try {
    return await new Promise((resolve, reject) => {
      const tx = db.transaction('rooms', mode);
      const request = action(tx.objectStore('rooms'));
      tx.oncomplete = () => resolve(request.result);
      tx.onerror = tx.onabort = () => reject(tx.error || new Error('无法读写本机存储'));
    });
  } finally {
    db.close();
  }
}
export const readRoom = (room) => store('readonly', (s) => s.get(room));
export const saveRoom = (room, record) => store('readwrite', (s) => s.put(record, room));
export async function removeRoom(room) {
  if ('caches' in window) await caches.delete(cacheName(room));
  await store('readwrite', (s) => s.delete(room));
}
async function retainedDeck(config) {
  const keys = await store('readonly', (s) => s.getAllKeys());
  for (const id of keys) {
    const saved = await readRoom(id);
    if (!saved?.ready || saved.config?.deck_id !== config.deck_id || !saved.config.asset_base) continue;
    if (saved.config.manifest?.version !== config.manifest.version || !(await caches.has(cacheName(id))))
      continue;
    return { cache: await caches.open(cacheName(id)), prefix: saved.config.asset_base };
  }
  return null;
}
async function byteLength(response) {
  if (!response.body?.getReader) return (await response.blob()).size;
  const reader = response.body.getReader();
  let count = 0;
  try {
    while (true) {
      const { value, done } = await reader.read();
      if (done) return count;
      count += value.byteLength;
    }
  } finally {
    reader.releaseLock();
  }
}
export async function prepare(room, config, keep, progress) {
  if (!window.isSecureContext || !('serviceWorker' in navigator) || !('caches' in window))
    throw Error('此浏览器未提供离线存储，请用 HTTPS 和普通浏览窗口打开。');
  await navigator.serviceWorker.register('/sw.js', { scope: '/' });
  await navigator.serviceWorker.ready;
  let engine = [];
  if (config.manifest.dynamic) {
    const engineList = await fetch('/static/engine-assets.json', { cache: 'no-store' });
    if (!engineList.ok) throw Error('动态播放器清单未就绪，暂时无法保存完整离线包。');
    engine = await engineList.json();
  }
  const urls = new Set([
    '/static/show.html',
    '/static/player.js',
    '/static/player-ink.js',
    '/static/player-laser.js',
    '/static/player-latency.js',
    '/static/player-storage.js',
    '/static/rehearsal.js',
    '/static/pace.js',
    '/static/pace.css',
    '/static/player.css',
  ]);
  const enginePaths = Array.isArray(engine) ? engine : engine.files;
  (enginePaths || []).forEach((file) => urls.add(file));
  const sizes = {};
  for (const file of config.manifest.files || []) {
    const name = typeof file === 'string' ? file : file.path;
    const url = new URL(config.asset_base + name, location.origin);
    if (url.origin !== location.origin || !url.pathname.startsWith(config.asset_base))
      throw Error('资源清单包含无效地址。');
    urls.add(url.pathname);
    const bytes = typeof file === 'object' ? file.size : config.manifest.file_sizes?.[name];
    if (Number.isSafeInteger(bytes)) sizes[url.pathname] = bytes;
  }
  if (!config.manifest.files?.length) throw Error('文件尚未生成完整的离线资源清单。');
  const estimate = await navigator.storage?.estimate?.();
  const needed =
    Number(config.manifest.total_bytes) || Object.values(sizes).reduce((sum, n) => sum + n, 0);
  if (estimate?.quota && needed > estimate.quota - estimate.usage)
    throw Error(
      '本机空间不足，还需约 ' +
        Math.ceil((needed - estimate.quota + estimate.usage) / 1048576) +
        ' MB。',
    );
  if (keep) await navigator.storage?.persist?.().catch(() => false);
  const previous = await readRoom(room);
  const retained = await retainedDeck(config);
  const name = cacheName(room);
  const cache = await caches.open(name);
  let count = 0;
  try {
    for (const url of urls) {
      const parsed = new URL(url, location.origin);
      if (
        parsed.origin !== location.origin ||
        !(parsed.pathname.startsWith('/static/') || parsed.pathname.startsWith(config.asset_base))
      )
        throw Error('资源清单地址无效。');
      progress(count, urls.size);
      // Deck identifiers are immutable, and the server has authorized this room's manifest.
      // Reuse confirmed bytes from earlier sessions on the same computer.
      let response;
      if (
        retained &&
        parsed.pathname.startsWith(config.asset_base) &&
        Number.isSafeInteger(sizes[url])
      ) {
        const oldURL = retained.prefix + parsed.pathname.slice(config.asset_base.length);
        const candidate = await retained.cache.match(oldURL);
        if (candidate && Number(candidate.headers.get('content-length')) === sizes[url])
          response = candidate;
      }
      response ??= await fetch(parsed.href, { credentials: 'same-origin', cache: 'reload' });
      if (!response.ok || response.redirected || response.status !== 200)
        throw Error('下载失败，请重新连接后重试。');
      const length =
        sizes[url] ??
        (response.headers.has('content-length') && !response.headers.has('content-encoding')
          ? Number(response.headers.get('content-length'))
          : null);
      await cache.put(parsed.href, response);
      const saved = await cache.match(parsed.href);
      if (!saved || (length !== null && (await byteLength(saved)) !== length))
        throw Error('资源完整性校验失败，请重新准备。');
      progress(++count, urls.size);
    }
    await saveRoom(room, {
      ...previous,
      config,
      state: previous?.dirty ? previous.state : config.state,
      ready: true,
      keep,
    });
  } catch (err) {
    if (!previous?.ready) await caches.delete(name);
    if (err.name === 'QuotaExceededError') throw Error('浏览器存储空间不足，清理空间后可重试。');
    throw err;
  }
}
