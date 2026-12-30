// Online transitions are authoritative on the NAS. The display uses these same
// transitions while offline, with all timestamps expressed in the NAS clock.
export function timingAfter(timing, page, command, now) {
  const action = command.type === 'timer' ? command.action : null;
  if (!timing) {
    return action === 'start' || action === 'resume' ? { pages: { [page]: 0 }, since: now, version: 0 } : timing;
  }
  const running = Number.isFinite(timing.since);
  if (action === 'reset')
    return { ...timing, suspended: undefined, pages: running ? { [page]: 0 } : {}, since: running ? now : null };
  if (action === 'resume')
    return running ? timing : { ...timing, suspended: undefined, pages: { ...timing.pages, [page]: timing.pages[page] || 0 }, since: now };
  const next = command.type === 'set' ? command.patch.page : undefined;
  const turning = running && Number.isInteger(next) && next !== page;
  const stopping = running && (action === 'pause' || command.type === 'end');
  if (!turning && !stopping) return timing;
  const pages = { ...timing.pages };
  pages[page] = (pages[page] || 0) + (running ? Math.max(0, now - timing.since) : 0);
  if (turning) pages[next] ??= 0;
  return { ...timing, pages, since: turning && running ? Math.max(timing.since, now) : null };
}

export function formatDuration(ms) {
  const seconds = Math.floor(Math.max(0, ms || 0) / 1000);
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return (hours ? hours + ':' : '') + String(minutes).padStart(2, '0') + ':' +
    String(seconds % 60).padStart(2, '0');
}
