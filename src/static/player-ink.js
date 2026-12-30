// Keep optimistic, offline and compact WebSocket edits in the same order as the room.
const undoLimit = 12, pointLimit = 100000;
const pointsIn = group => group.removed.reduce((n, [, line]) => n + line.points.length, 0);

export function editInk(state, cmd) {
  const page = cmd.page, lines = state.ink[page] || [];
  let history = state.erasures || [], next;
  switch (cmd.type) {
    case 'ink':
      if (lines.some(s => s.id === cmd.stroke.id)) return state;
      next = [...lines, cmd.stroke];
      break;
    case 'erase': {
      const ids = new Set(cmd.ids), removed = [];
      next = lines.filter((line, index) => {
        if (!ids.has(line.id)) return true;
        removed.push([index, line]);
        return false;
      });
      if (!removed.length) return state;
      history = [...history, {page, after:next.length, removed}];
      let points = history.reduce((n, group) => n + pointsIn(group), 0);
      while (history.length > undoLimit || points > pointLimit) points -= pointsIn(history.shift());
      break;
    }
    case 'undo': {
      let i = history.length - 1;
      while (i >= 0 && history[i].page !== page) i--;
      if (i < 0 || lines.length !== history[i].after) {
        if (!lines.length) return state;
        next = lines.slice(0, -1);
        break;
      }
      const removed = new Map(history[i].removed);
      let current = 0;
      next = Array.from({length:lines.length + removed.size}, (_, at) =>
        removed.has(at) ? removed.get(at) : lines[current++]);
      history = history.filter((_, index) => index !== i);
      break;
    }
    case 'clear':
      next = [];
      history = history.filter(group => group.page !== page);
      break;
    default:
      return state;
  }
  return {...state, ink:{...state.ink, [page]:next}, erasures:history};
}

// Measure in rendered pixels: the eraser stays finger-sized at any zoom or aspect ratio.
function pointDistance(x, y, ax, ay, bx, by) {
  const dx = bx - ax, dy = by - ay, len = dx * dx + dy * dy;
  const t = len ? Math.max(0, Math.min(1, ((x-ax)*dx + (y-ay)*dy) / len)) : 0;
  return (x-ax-t*dx)**2 + (y-ay-t*dy)**2;
}
const bounds = new WeakMap();
function strokeBounds(line) {
  let box = bounds.get(line);
  if (!box) {
    box = [1, 1, 0, 0];
    for (const [x,y] of line.points) {
      box[0] = Math.min(box[0],x); box[1] = Math.min(box[1],y);
      box[2] = Math.max(box[2],x); box[3] = Math.max(box[3],y);
    }
    bounds.set(line,box);
  }
  return box;
}
export function hitStroke(line, from, to, width, height, radius) {
  const reach = radius + line.width * width / 2;
  const [ax, ay] = [from[0]*width, from[1]*height], [bx, by] = [to[0]*width, to[1]*height];
  const left = Math.min(ax,bx)-reach, top = Math.min(ay,by)-reach;
  const right = Math.max(ax,bx)+reach, bottom = Math.max(ay,by)+reach;
  const box = strokeBounds(line);
  if (box[0]*width > right || box[2]*width < left || box[1]*height > bottom || box[3]*height < top) return false;
  const limit = reach*reach;
  let cx = line.points[0][0]*width, cy = line.points[0][1]*height;
  if (pointDistance(cx,cy,ax,ay,bx,by) <= limit) return true;
  for (let i = 1; i < line.points.length; i++) {
    const dx = line.points[i][0]*width, dy = line.points[i][1]*height;
    if (Math.min(cx,dx) <= right && Math.max(cx,dx) >= left && Math.min(cy,dy) <= bottom && Math.max(cy,dy) >= top) {
      // A fast swipe can cross a stroke with all four endpoints outside the tip.
      const cSide = (bx-ax)*(cy-ay) - (by-ay)*(cx-ax);
      const dSide = (bx-ax)*(dy-ay) - (by-ay)*(dx-ax);
      const aSide = (dx-cx)*(ay-cy) - (dy-cy)*(ax-cx);
      const bSide = (dx-cx)*(by-cy) - (dy-cy)*(bx-cx);
      if ((cSide*dSide < 0 && aSide*bSide < 0) || pointDistance(dx,dy,ax,ay,bx,by) <= limit ||
          pointDistance(ax,ay,cx,cy,dx,dy) <= limit || pointDistance(bx,by,cx,cy,dx,dy) <= limit) return true;
    }
    cx = dx; cy = dy;
  }
  return false;
}
