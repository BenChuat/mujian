const prefix = 'ppt-prepared-v1-';
// Wi-Fi association can outlive the route to the NAS. Avoid a separate
// network timeout for every module and page when opening a prepared show.
// This hint is scoped to one document. Reloading always checks the NAS.
const usingPackage = new Map();
function preferPackage(event) {
  const id = event.resultingClientId || event.clientId;
  if (!id) return;
  usingPackage.set(id, Date.now() + 30000);
  if (usingPackage.size > 32) usingPackage.delete(usingPackage.keys().next().value);
}
self.addEventListener('install', (e) => e.waitUntil(self.skipWaiting()));
self.addEventListener('activate', (e) => e.waitUntil(self.clients.claim()));
async function cached(request, event) {
  const url = new URL(request.url);
  const navigation = request.mode === 'navigate';
  const client = event.clientId ? await self.clients.get(event.clientId) : null;
  const source = new URL(client?.url || url.href);
  const match = (navigation ? url : source).pathname.match(/^\/(?:show|present)\/([a-zA-Z0-9_-]+)\/?$/);
  const assetMatch = url.pathname.match(/^\/assets\/([a-zA-Z0-9_-]+)\//);
  const room = match?.[1] || assetMatch?.[1];
  if (!room || (assetMatch && assetMatch[1] !== room)) return;
  if (!(await caches.has(prefix + room))) return;
  const cache = await caches.open(prefix + room);
  const candidate = await cache.match(navigation ? '/static/show.html' : url.href, { ignoreVary: true });
  if (!candidate) return;
  const range = request.headers.get('range');
  if (!range) return candidate;
  const blob = await candidate.blob(),
    size = blob.size;
  const parts = /^bytes=(\d*)-(\d*)$/i.exec(range);
  if (!parts || !(parts[1] || parts[2]))
    return new Response(null, { status: 416, headers: { 'Content-Range': 'bytes */' + size } });
  const start = parts[1] ? Number(parts[1]) : Math.max(0, size - Number(parts[2]));
  const end = parts[1] && parts[2] ? Math.min(size - 1, Number(parts[2])) : size - 1;
  if (start > end || start >= size)
    return new Response(null, { status: 416, headers: { 'Content-Range': 'bytes */' + size } });
  return new Response(blob.slice(start, end + 1), {
    status: 206,
    headers: {
      'Content-Type': candidate.headers.get('Content-Type') || blob.type,
      'Accept-Ranges': 'bytes',
      'Content-Range': 'bytes ' + start + '-' + end + '/' + size,
      'Content-Length': String(end - start + 1),
    },
  });
}
self.addEventListener('fetch', (event) => {
  const req = event.request,
    url = new URL(req.url);
  if (req.method !== 'GET' || url.origin !== self.location.origin) return;
  if (
    !(req.mode === 'navigate' && /^\/(show|present)\/[\w-]+\/?$/.test(url.pathname)) &&
    !url.pathname.startsWith('/static/') &&
    !url.pathname.startsWith('/assets/')
  )
    return;
  event.respondWith(
    (async () => {
      const local = req.mode !== 'navigate' && usingPackage.get(event.clientId) > Date.now();
      if (self.navigator.onLine === false || local) {
        const copy = await cached(req, event);
        if (copy) return copy;
      }
      const controller = new AbortController();
      let fallback, settled = false;
      const timeout = setTimeout(async () => {
        const copy = await cached(req, event).catch(() => null);
        // Never abort ordinary online requests or substitute an unrelated file.
        if (!copy || settled) return;
        fallback = copy;
        controller.abort();
      }, 2000);
      try {
        const response = await fetch(req, { signal: controller.signal });
        settled = true;
        if (response.status >= 500) return (await cached(req, event)) || response;
        return response;
      } catch (e) {
        if (fallback) preferPackage(event);
        const backup = fallback || await cached(req, event);
        if (backup) return backup;
        throw e;
      } finally {
        settled = true;
        clearTimeout(timeout);
      }
    })(),
  );
});
