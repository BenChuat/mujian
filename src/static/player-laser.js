// Laser coordinates are in slide space. The overlay itself stays in viewport
// space so its line width and backing bitmap remain stable while zooming.
const lifetime = 1200;

export function laserOverlay(canvas, getView) {
  const strokes = new Map();
  const ctx = canvas.getContext('2d');
  let frame = 0, previousBounds = null;

  function paint(now) {
    frame = 0;
    const w = canvas.clientWidth, h = canvas.clientHeight;
    if (!w || !h || document.hidden) { clear(); return; }
    const ratio = Math.min(window.devicePixelRatio || 1, 2, 2560 / Math.max(w, h));
    const width = Math.max(1, Math.round(w * ratio)), height = Math.max(1, Math.round(h * ratio));
    if (canvas.width !== width) canvas.width = width;
    if (canvas.height !== height) canvas.height = height;
    ctx.setTransform(width / w, 0, 0, height / h, 0, 0);
    if (previousBounds) ctx.clearRect(...previousBounds);
    const {cx, cy, zoom} = getView();
    const x = p => ((p.x - cx) * zoom + .5) * w;
    const y = p => ((p.y - cy) * zoom + .5) * h;
    const cutoff = now - lifetime;
    let left = w, top = h, right = 0, bottom = 0;
    for (const [key, stroke] of strokes) {
      const pts = stroke.points;
      const age = Math.max(0, now - stroke.updated);
      if (age >= lifetime) { strokes.delete(key); continue; }
      while (pts.length > 1 && pts[1].time <= cutoff) pts.shift();
      let first = pts[0];
      if (pts.length > 1 && first.time < cutoff) {
        const next = pts[1], part = (cutoff - first.time) / (next.time - first.time);
        first = {x:first.x + (next.x - first.x) * part, y:first.y + (next.y - first.y) * part};
      }
      const tip = pts[pts.length - 1];
      for (const p of pts) {
        const px = x(p), py = y(p);
        left = Math.min(left, px - 6); top = Math.min(top, py - 6);
        right = Math.max(right, px + 6); bottom = Math.max(bottom, py + 6);
      }
      ctx.globalAlpha = 1 - Math.max(0, (age - (stroke.released ? 0 : 600)) / (stroke.released ? lifetime : 600));
      ctx.strokeStyle = ctx.fillStyle = '#ff432e';
      ctx.lineCap = ctx.lineJoin = 'round';
      ctx.lineWidth = 4;
      ctx.beginPath();
      ctx.moveTo(x(first), y(first));
      for (let i = 1; i < pts.length - 1; i++) {
        const a = pts[i], b = pts[i + 1];
        ctx.quadraticCurveTo(x(a), y(a), (x(a) + x(b)) / 2, (y(a) + y(b)) / 2);
      }
      ctx.lineTo(x(tip), y(tip));
      ctx.stroke();
      ctx.beginPath();
      ctx.arc(x(tip), y(tip), 4, 0, 2 * Math.PI);
      ctx.fill();
      ctx.fillStyle = '#ffe7ce';
      ctx.beginPath();
      ctx.arc(x(tip), y(tip), 1.7, 0, 2 * Math.PI);
      ctx.fill();
    }
    ctx.globalAlpha = 1;
    previousBounds = strokes.size ? [left, top, right - left, bottom - top] : null;
    if (strokes.size) frame = requestAnimationFrame(paint);
  }
  function append(key, points, released = false) {
    const now = performance.now();
    let stroke = strokes.get(key);
    if (!stroke) {
      if (strokes.size >= 32) strokes.delete(strokes.keys().next().value);
      stroke = {points:[], updated:now};
      strokes.set(key, stroke);
    }
    const start = Math.max(now - 50, stroke.updated);
    points.forEach(([x,y], i) => {
      const last = stroke.points.at(-1);
      if (last && last.x === x && last.y === y) return;
      stroke.points.push({x, y, time:start + (now - start) * (i + 1) / points.length});
    });
    if (stroke.points.length > 512) stroke.points.splice(0, stroke.points.length - 512);
    stroke.updated = now;
    stroke.released = released;
    if (!frame) frame = requestAnimationFrame(paint);
  }
  function clear() {
    cancelAnimationFrame(frame);
    frame = 0;
    strokes.clear();
    previousBounds = null;
    ctx.setTransform(1, 0, 0, 1, 0, 0);
    ctx.clearRect(0, 0, canvas.width, canvas.height);
  }
  return {append, clear};
}
