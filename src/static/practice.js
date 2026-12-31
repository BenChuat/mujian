// The library and the Android controller share this single-device view.
// No pairing capabilities, sockets, or writes to a live presentation.
import {Pace, recap} from './pace.js';
import {formatDuration, timingAfter} from './rehearsal.js';

const clamp = (v, min, max) => Math.min(max, Math.max(min, v));
const now = () => Math.round(performance.now());
const sessionKey = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
  b => b.toString(16).padStart(2,'0')).join('');
const spent = ms => ms>0 && ms<1000 ? '不足 1 秒' : formatDuration(ms);
const preference = (name, fallback) => {
  try { return JSON.parse(localStorage.getItem('practice.' + name)) ?? fallback; }
  catch { return fallback; }
};
function remember(name, value) {
  // Preferences are shared on this device. Manuscripts, slides and times are not.
  try { localStorage.setItem('practice.' + name, JSON.stringify(value)); } catch {}
}

// Coordinates are CSS pixels relative to the slide centre. A pinch keeps
// the point between the fingers stationary, independently of the note pane.
function slideGestures(stage, picture, control, listen, step) {
  const points = new Map();
  let zoom=1, x=0, y=0, start, pinch, tap;
  const distance = (a,b) => Math.hypot(a.x-b.x,a.y-b.y);
  const middle = (a,b) => ({x:(a.x+b.x)/2,y:(a.y+b.y)/2});
  const point = e => {
    const r=stage.getBoundingClientRect();
    return {x:e.clientX-r.left-r.width/2,y:e.clientY-r.top-r.height/2};
  };
  function paint() {
    const image=picture.firstElementChild;
    if (!image) return;
    const rx=Math.max(0,(image.offsetWidth*zoom-picture.clientWidth)/2);
    const ry=Math.max(0,(image.offsetHeight*zoom-picture.clientHeight)/2);
    x=clamp(x,-rx,rx);
    y=clamp(y,-ry,ry);
    image.style.transform = zoom===1 ? '' : 'translate('+x+'px,'+y+'px) scale('+zoom+')';
    if (stage.classList.contains('pr-zoomed') !== (zoom>1)) {
      stage.classList.toggle('pr-zoomed',zoom>1);
      control.setAttribute('aria-pressed',String(zoom>1));
      control.title = zoom>1 ? '还原幻灯片' : '放大幻灯片';
      control.setAttribute('aria-label',control.title);
    }
  }
  function scale(base, to, center) {
    zoom=clamp(to,1,5);
    x=center.x-(base.at.x-base.x)*zoom/base.zoom;
    y=center.y-(base.at.y-base.y)*zoom/base.zoom;
    paint();
  }
  function toggle(at={x:0,y:0}) {
    scale({zoom,x,y,at},zoom>1 ? 1 : 2,at);
  }
  listen(stage,'pointerdown',e=>{
    if (control.disabled || e.button!==0 || e.target.closest('button') || points.size>=2) return;
    stage.setPointerCapture(e.pointerId);
    const at=point(e);
    points.set(e.pointerId,at);
    if (points.size===1) start={zoom,x,y,at};
    else {
      const [a,b]=points.values();
      tap=start=null;
      pinch={zoom,x,y,at:middle(a,b),span:Math.max(distance(a,b),1)};
    }
  });
  listen(stage,'pointermove',e=>{
    if (!points.has(e.pointerId)) return;
    const at=point(e);
    points.set(e.pointerId,at);
    if (pinch && points.size===2) {
      const [a,b]=points.values();
      scale(pinch,pinch.zoom*distance(a,b)/pinch.span,middle(a,b));
    } else if (start?.zoom>1) scale(start,start.zoom,at);
  });
  function release(e) {
    if (!points.delete(e.pointerId)) return;
    if (pinch) {
      if (!points.size) pinch=null;
      return;
    }
    const base=start;
    start=null;
    if (!base || e.type!=='pointerup') return;
    const at=point(e), dx=at.x-base.at.x, dy=at.y-base.at.y;
    if (distance(at,base.at)<9) {
      if (tap && now()-tap.time<330 && distance(at,tap.at)<35) { toggle(at);tap=null; }
      else tap={time:now(),at};
    } else {
      tap=null;
      if (base.zoom===1 && Math.abs(dx)>40 && Math.abs(dx)>1.6*Math.abs(dy)) step(dx<0 ? 1 : -1);
    }
  }
  for (const event of ['pointerup','pointercancel','lostpointercapture']) listen(stage,event,release);
  function reset() {
    points.clear();
    tap=start=pinch=null;
    x=y=0;
    zoom=1;
    paint();
  }
  return {toggle,reset,paint};
}

let styles;
function stylesheet(url) {
  if (!styles) styles = new Promise((resolve,reject) => {
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.href = url;
    link.onload = resolve;
    link.onerror = () => {
      link.remove();
      styles = null;
      reject(new Error('练习页加载失败，请检查网络后重试'));
    };
    document.head.append(link);
  });
  return styles;
}

async function request(url, body, c = new AbortController()) {
  const timeout = setTimeout(() => c.abort(), 18000);
  try {
    const response = await fetch(url, {
      signal:c.signal, cache:'no-store', method:body ? 'POST' : 'GET',
      headers:body ? {'Content-Type':'application/json'} : {},
      body:body ? JSON.stringify(body) : undefined
    });
    const info = await response.json();
    if (!response.ok) throw Object.assign(new Error(info.detail || '文稿暂时无法打开'),{status:response.status});
    return info;
  } catch (e) {
    if (e.status) throw e;
    throw new Error('连接中断，请检查网络后重试');
  } finally { clearTimeout(timeout); }
}

// A slow connection should not trap the phone on the file that was tapped.
// Keep the existing detail sheet in place until loading actually succeeds.
async function prepare(path, view, options) {
  const wait = document.getElementById('practice-wait');
  const button = wait.querySelector('button');
  const controller = new AbortController();
  const stopped = new Promise(resolve => {
    wait.oncancel = button.onclick = event => {
      event.preventDefault();
      resolve(null);
      controller.abort();
    };
  });
  const show = setTimeout(() => {
    if (options.cancelled?.()) button.click();
    else wait.showModal();
  }, 550);
  try {
    const ready = Promise.all([request(path, undefined, controller), stylesheet(view.dataset.style)]);
    const result = await Promise.race([ready, stopped]);
    return result?.[0];
  } finally {
    clearTimeout(show);
    wait.oncancel = button.onclick = null;
    if (wait.open) wait.close();
  }
}

export async function openPractice(source, id, options = {}) {
  const view = document.getElementById('practice-view');
  // The guide's example is static and uses the same controls as a real deck.
  const demo = source === 'demo';
  const path = demo ? '/static/practice-demo/forest.json' : '/api/practice/' + source + '/' + encodeURIComponent(id);
  const info = await prepare(path, view, options);
  const loadedAt=performance.now(), firstOpened=info?.opened;
  if (!info) return null;
  if (!info.pages?.length) throw new Error('没有可练习的页面');
  if (options.cancelled?.() || document.getElementById('practice')) return null;
  options.beforeOpen?.();
  const root = view.content.firstElementChild.cloneNode(true);
  const $ = selector => root.querySelector(selector);
  const button = name => $('[data-pr="' + name + '"]');
  const pages = info.pages, count = pages.length, canSave = source === 'library';
  const desk = $('.pr-desk'), stage = $('.pr-stage'), picture = $('.pr-image');
  const notes = $('.pr-reading'), text = $('.pr-text'), blank = $('.pr-blank');
  const strip = $('.pr-strip'), overlay = $('.pr-overlay'), list = $('.pr-list');
  const message = $('.pr-message'), divider = $('.pr-divider'), panes = $('.pr-panes');
  const bar = $('.pr-progress'), timer = button('timer');
  const events = new AbortController(), {signal} = events;
  const listen = (el,type,handler,opts) => el.addEventListener(type,handler,{...opts,signal});
  const reduced = matchMedia('(prefers-reduced-motion: reduce)');
  const theme = document.querySelector('meta[name="theme-color"]');
  const originalTheme = theme?.content;
  const initial = pages.findIndex(s => s.n >= (options.number || 1));
  let index = initial < 0 ? count - 1 : initial;
  let dark = !!preference('dark',options.dark || false);
  let font = clamp(Number(preference('font',21)) || 21, 15, 38);
  let concealed = false, ended = false, saving = false, full = false, returnFocus;
  let noticeTimer, imageTimeout, tick, keep, wake, clock, snapshot, previous, popping = false;
  const pace = new Pace({count,deck:canSave?id:null,button:$('.pr-pace'),refresh:drawTime,beforeEdit:pause});
  const running = () => clock?.since != null;
  const base = source === 'public' ? '/gallery/' + id + '/pages/'
    : source === 'library' ? '/api/decks/' + id + '/preview/' : path + '/page/';
  const url = (i, thumb = false) => demo ? '/static/practice-demo/' + pages[i].n + '.svg'
    : base + pages[i].n + (source === 'public' ? '.png' : '') + (thumb ? '?thumbnail=1' : '');

  function notice(copy) {
    message.textContent = copy;
    message.hidden = false;
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { message.hidden = true; }, 2800);
  }
  function bindNative() {
    options.native?.('control',{active:!ended,volume:!!options.volume && overlay.hidden && !ended});
    options.native?.('theme',{dark:dark && !ended});
  }
  function appearance() {
    root.classList.toggle('pr-night',dark);
    button('theme').setAttribute('aria-pressed',String(dark));
    if (theme) theme.content = dark ? '#10231f' : '#f4f6f1';
    bindNative();
  }
  async function awake() {
    if (ended || wake || document.hidden || options.nativeApp || !navigator.wakeLock) return;
    try {
      const lock = await navigator.wakeLock.request('screen');
      if (ended || document.hidden || wake) { await lock.release(); return; }
      wake = lock;
      wake.addEventListener('release',() => { if (wake === lock) wake = null; },{once:true});
    } catch { /* system battery policy */ }
  }
  function turnTimer(command) {
    clock = timingAfter(clock, index, command, now());
    clearInterval(tick);
    if (running()) tick = setInterval(drawTime, 300);
    timer.querySelector('span').textContent = running() ? '暂停计时' : clock ? '继续计时' : '开始计时';
    root.classList.toggle('pr-running',running());
    root.classList.toggle('pr-paused',!!clock && !running());
    drawTime();
  }
  function elapsed() {
    return Object.values(clock?.pages || {}).reduce((total,n) => total+n,0);
  }
  function drawTime() {
    const delta = running() ? Math.max(0, now()-clock.since) : 0;
    pace.paint(clock?.pages,index,delta,!clock?'待计时':running()?'':'已暂停');
    const total = formatDuration(elapsed()+delta);
    const pageTime = formatDuration((clock?.pages[index] || 0) + delta);
    if ($('.pr-total').textContent !== total) $('.pr-total').textContent = total;
    if ($('.pr-current-time b').textContent !== pageTime) $('.pr-current-time b').textContent = pageTime;
  }
  function pause() {
    stopScroll();
    if (running()) turnTimer({type:'timer',action:'pause'});
  }
  function toggleTimer() {
    if (!overlay.hidden || document.hidden) return;
    if (running()) return pause();
    snapshot = null;
    turnTimer({type:'timer', action:clock ? 'resume' : 'start'});
  }

  // Keep at most the current page and its neighbours in memory. The view
  // never pairs a stale image with a newly selected page's manuscript.
  const images = new Map();
  const gestures = slideGestures(stage,picture,button('zoom'),listen,step);
  function imageAt(i) {
    if (!images.has(i)) {
      const image = new Image();
      image.alt = '第 ' + (i+1) + ' 页幻灯片';
      image.draggable = false;
      image.decoding = 'async';
      image.src = url(i);
      images.set(i,image);
    }
    return images.get(i);
  }
  function forgetImage(i) {
    const image = images.get(i);
    if (!image) return;
    image.onload = image.onerror = null;
    image.removeAttribute('src');
    images.delete(i);
  }
  function drawSlide() {
    clearTimeout(imageTimeout);
    gestures.reset();
    button('zoom').disabled=true;
    for (const [i,image] of images) {
      image.onload = image.onerror = null;
      if (Math.abs(i-index)>1) forgetImage(i);
    }
    const here = index, image = imageAt(here);
    const waiting = $('.pr-loading'), error = $('.pr-error');
    error.hidden = true;
    waiting.hidden = false;
    picture.replaceChildren();
    const ready = () => {
      if (ended || here !== index || images.get(here) !== image) return;
      clearTimeout(imageTimeout);
      image.onload = image.onerror = null;
      waiting.hidden = true;
      if (!image.complete || !image.naturalWidth) {
        error.hidden = false;
        forgetImage(here);
        pause();
        return;
      }
      picture.replaceChildren(image);
      button('zoom').disabled=false;
      if (here+1<count && !navigator.connection?.saveData && !document.hidden) imageAt(here+1);
    };
    if (image.complete) ready();
    else {
      image.onload = image.onerror = ready;
      imageTimeout = setTimeout(ready, 18000);
    }
  }

  // Reading is independent from slide swipes. A finger, wheel or page turn
  // stops the prompter immediately and never turns slides automatically.
  const speeds = [0.5, 1, 1.5, 2];
  let speed = Number(preference('speed',1)), scrolling = false, frame;
  if (!speeds.includes(speed)) speed = 1;
  function stopScroll() {
    if (!scrolling) return;
    scrolling = false;
    cancelAnimationFrame(frame);
    button('scroll').setAttribute('aria-pressed','false');
    button('scroll').querySelector('span').textContent = '自动滚动';
  }
  function toggleScroll() {
    if (scrolling) return stopScroll();
    if (notes.scrollTop + notes.clientHeight >= notes.scrollHeight-1) notes.scrollTop = 0;
    let last = performance.now(), y = notes.scrollTop;
    scrolling = true;
    button('scroll').setAttribute('aria-pressed','true');
    button('scroll').querySelector('span').textContent = '暂停滚动';
    function animate(t) {
      if (!scrolling || ended) return;
      y += Math.max(0, Math.min(t-last,100)) * speed * font / 1300;
      last = t;
      notes.scrollTop = y;
      if (notes.scrollHeight - notes.clientHeight - notes.scrollTop <= 1) stopScroll();
      else frame = requestAnimationFrame(animate);
    }
    frame = requestAnimationFrame(animate);
  }
  function checkOverflow() {
    const controls = $('.pr-scroll-tools');
    const naturalHeight = notes.clientHeight + (controls.hidden ? 0 : controls.offsetHeight);
    controls.hidden = notes.hidden || text.offsetHeight <= naturalHeight+1;
    if (controls.hidden) stopScroll();
  }
  function resizeFont(step) {
    const relative = notes.scrollTop / Math.max(1,notes.scrollHeight-notes.clientHeight);
    stopScroll();
    font = clamp(font + step,15,38);
    root.style.setProperty('--pr-font',font+'px');
    if (step) remember('font',font);
    button('smaller').disabled = notes.hidden || font <= 15;
    button('larger').disabled = notes.hidden || font >= 38;
    checkOverflow();
    notes.scrollTop = relative * (notes.scrollHeight-notes.clientHeight);
  }
  const hasNotes = pages.some(page => page.notes.trim());
  function drawNotes() {
    stopScroll();
    const copy = pages[index].notes.trim();
    const hide = button('hide');
    hide.setAttribute('aria-pressed',String(concealed));
    hide.title = concealed ? '显示讲稿' : '隐藏讲稿';
    hide.setAttribute('aria-label',hide.title);
    text.textContent = concealed ? '' : copy;
    notes.hidden = !copy || concealed;
    button('smaller').disabled = notes.hidden || font <= 15;
    button('larger').disabled = notes.hidden || font >= 38;
    blank.hidden = !notes.hidden;
    button('reveal').hidden = !concealed;
    if (!blank.hidden) {
      const unpublished = source === 'public' && !hasNotes;
      $('.pr-blank strong').textContent = concealed ? '讲稿已隐藏' :
        unpublished ? '这份作品只公开了正文' : '本页没有演讲稿备注';
      $('.pr-blank p').textContent = concealed ? '试着只看画面讲一遍。' :
        !hasNotes && source !== 'public' ? '可以先看图练习。上传带演讲者备注的 PPTX 后，这里会显示讲稿。'
          : '可以对着画面练习，照常翻页和计时。';
    }
    notes.scrollTop = 0;
    checkOverflow();
  }
  function conceal() {
    concealed = !concealed;
    drawNotes();
    button('hide').focus({preventScroll:true});
  }

  // Small thumbnails are fetched only when a strip/list item is in view.
  const thumbs = new IntersectionObserver(entries => {
    for (const entry of entries) {
      if (ended || !entry.isIntersecting) continue;
      const node = entry.target;
      thumbs.unobserve(node);
      if (!node.isConnected) continue;
      const image = new Image();
      image.alt = '';
      image.onerror = () => image.remove();
      image.src = url(Number(node.dataset.preview),true);
      node.append(image);
    }
  },{rootMargin:'80px'});
  function tile(i) {
    const card = document.createElement('button');
    card.type = 'button';
    card.dataset.page = i;
    card.setAttribute('aria-label','第 '+(i+1)+' 页');
    const preview = document.createElement('span');
    preview.className = 'pr-mini';
    if (pages[i].thumb) {
      preview.dataset.preview = i;
      thumbs.observe(preview);
    }
    const number = document.createElement('b');
    number.textContent = i+1;
    preview.append(number);
    card.append(preview);
    return card;
  }
  function follow() {
    if (!strip.clientWidth || !strip.children.length) return;
    const active = strip.children[index];
    if (!active) return;
    const left = active.offsetLeft-(strip.clientWidth-active.offsetWidth)/2;
    strip.scrollTo({left, behavior:reduced.matches ? 'instant' : 'smooth'});
  }
  function show(next, force=false) {
    if (ended || !overlay.hidden || next<0 || next>=count || (next===index && !force)) return;
    if (next !== index) {
      if (running()) clock = timingAfter(clock,index,{type:'set',patch:{page:next}},now());
      options.haptic?.();
    }
    const old = strip.children[index];
    if (old) { old.tabIndex=-1; old.removeAttribute('aria-current'); }
    index = next;
    drawSlide();
    drawNotes();
    drawTime();
    $('.pr-number b').textContent = index+1;
    bar.value = index+1;
    button('prev').disabled = index===0;
    button('next').querySelector('span').textContent = index===count-1 ? '完成练习' : '下一页';
    button('next').title = index===count-1 ? '完成练习' : '下一页（→）';
    if (strip.children[index]) {
      const active = strip.children[index];
      active.setAttribute('aria-current','page');
      active.tabIndex = 0;
      if (strip.contains(document.activeElement)) active.focus({preventScroll:true});
      follow();
    }
  }
  function step(delta) {
    // Physical next-page keys must never end a run on an extra press.
    if (!ended && !document.hidden && overlay.hidden && Math.abs(delta)===1) show(index+delta);
  }

  let stacked, split, drag;
  const splitKey = () => stacked ? 'height' : 'width';
  function changeSplit(value,save=false) {
    const min = stacked ? 22 : 36, max = stacked ? 62 : 72;
    split = clamp(Math.round(value),min,max);
    panes.style.setProperty('--pr-split',split+'%');
    divider.setAttribute('aria-valuemin',min);
    divider.setAttribute('aria-valuemax',max);
    divider.setAttribute('aria-valuenow',split);
    divider.setAttribute('aria-valuetext','幻灯片占 '+split+'%');
    if (save) remember(splitKey(),split);
  }
  function layout() {
    const vertical = getComputedStyle(panes).flexDirection==='column';
    if (stacked !== vertical) {
      stacked = vertical;
      divider.setAttribute('aria-orientation',stacked ? 'horizontal' : 'vertical');
      changeSplit(Number(preference(splitKey(),0)) || (stacked ? 37 : 60));
    }
    if (strip.clientWidth && count>1 && !strip.children.length) {
      const fragment = document.createDocumentFragment();
      for (let i=0;i<count;i++) {
        const card = tile(i);
        card.tabIndex = i===index ? 0 : -1;
        if (i===index) card.setAttribute('aria-current','page');
        fragment.append(card);
      }
      strip.append(fragment);
    }
    checkOverflow();
    gestures.paint();
    follow();
  }
  listen(divider,'pointerdown',e => {
    if (!e.isPrimary || e.button!==0) return;
    stopScroll();
    divider.setPointerCapture(e.pointerId);
    drag = {id:e.pointerId, rect:panes.getBoundingClientRect()};
    root.classList.add('pr-drag');
  });
  listen(divider,'pointermove',e => {
    if (drag?.id!==e.pointerId) return;
    const rect=drag.rect;
    changeSplit(100*(stacked ? (e.clientY-rect.top)/rect.height : (e.clientX-rect.left)/rect.width));
  });
  listen(divider,'lostpointercapture',()=>{
    drag=null;
    root.classList.remove('pr-drag');
    remember(splitKey(),split);
  });
  listen(divider,'dblclick',()=>changeSplit(stacked ? 37 : 60,true));

  function openList(summary) {
    if (!overlay.hidden) return;
    pause();
    returnFocus = document.activeElement;
    overlay.hidden = false;
    desk.inert = true;
    overlay.classList.toggle('pr-summary',summary);
    $('#pr-overview-title').textContent = summary ? '本次练习' : '选择页面';
    $('.pr-results').hidden = $('.pr-decision').hidden = !summary;
    $('.pr-save-error').textContent = '';
    button('save').hidden = !canSave;
    button('leave').textContent = canSave ? '不保存退出' : '退出练习';
    button('again').textContent = '再练一遍';
    button('again').removeAttribute('data-confirmed');
    const values = clock?.pages || {}, total = elapsed();
    const max = Math.max(1,...Object.values(values));
    if (summary) {
      $('.pr-results div:first-child strong').textContent = spent(total);
      $('.pr-results div:last-child strong').textContent = Object.keys(values).length+' / '+count;
    }
    $('.pr-summary-hint').textContent = summary
      ? (canSave ? '点击某页回到讲稿。保存后可在「放映记录」中回看。'
                 : '点击某页回到讲稿。'+(demo ? '示例稿' : source==='temp' ? '临时稿' : '公共作品')+'退出后不保存用时。')
      : clock ? '计时已暂停，选页后可继续计时。' : '点击任意一页开始练习。';
    const fragment = document.createDocumentFragment();
    pages.forEach((page,i) => {
      const row = tile(i);
      row.removeAttribute('aria-label');
      if (i===index) row.setAttribute('aria-current','page');
      const label = document.createElement('span');
      label.className='pr-row-name';
      const name = document.createElement('b');
      name.textContent = '第 '+(i+1)+' 页';
      label.append(name);
      if (summary) {
        const meter = document.createElement('i');
        meter.style.setProperty('--pr-rate',((values[i] || 0)*100/max)+'%');
        label.append(meter);
      } else if (!concealed && page.notes.trim()) {
        const hint = document.createElement('small');
        hint.textContent = page.notes.trim().slice(0,80);
        label.append(hint);
      }
      row.append(label);
      if (clock) {
        const duration = document.createElement('span');
        duration.className='pr-duration';
        duration.textContent = i in values ? spent(values[i]) : '未练';
        row.append(duration);
      }
      fragment.append(row);
    });
    list.replaceChildren(fragment);
    const box=$('.pace-compare');
    box.hidden=true;
    if (summary) {
      recap({pace,box,times:pages.map((_,i)=>values[i]??null),previous,
        rows:()=>Array.from(list.children,(row,i)=>[i,row.querySelector('.pr-duration')])});
    }
    button('return').focus({preventScroll:true});
    list.scrollTop = summary ? 0 : list.children[index].offsetTop-list.clientHeight/2;
    bindNative();
  }
  function closeList() {
    if (saving || overlay.hidden) return;
    for (const preview of list.querySelectorAll('[data-preview]')) thumbs.unobserve(preview);
    list.replaceChildren();
    $('.pace-compare').dataset.request=String((Number($('.pace-compare').dataset.request)||0)+1);
    overlay.hidden=true;
    desk.inert=false;
    bindNative();
    (returnFocus?.isConnected && desk.contains(returnFocus) ? returnFocus : stage).focus({preventScroll:true});
  }
  function finish() {
    if (ended || !overlay.hidden) return;
    pause();
    if (!elapsed()) leave();
    else openList(true);
  }
  function again() {
    const b = button('again');
    if (!b.hasAttribute('data-confirmed')) {
      b.setAttribute('data-confirmed','');
      b.textContent = '确认重练';
      $('.pr-summary-hint').textContent='从第一页重新开始，本轮用时留作对比，退出后清除。';
      return;
    }
    previous=pages.map((_,i)=>clock.pages[i]??null);
    if(firstOpened)info.opened=firstOpened+Math.floor((performance.now()-loadedAt)/1000);
    closeList();
    clock=null;
    snapshot=null;
    show(0,true);
    turnTimer({type:'timer',action:'start'});
  }
  async function save() {
    if (saving || !canSave || !elapsed()) return;
    saving=true;
    const error = $('.pr-save-error'), action = button('save');
    error.textContent='';
    action.textContent='保存中…';
    $('.pr-overview').inert=true;
    snapshot ??= {key:sessionKey(), page:index, opened:info.opened, pages:clock.pages};
    try {
      const result = await request(path+'/record',snapshot);
      if (!result.archive) throw new Error('没有收到保存确认，请重试');
      leave(result.archive);
    } catch (e) {
      error.textContent=e.message;
      $('.pr-overview').inert=false;
      action.textContent='重新保存';
      saving=false;
      action.focus();
    }
  }
  function leave(archive) {
    if (ended) return;
    ended=true;
    pace.close();
    events.abort();
    stopScroll();
    thumbs.disconnect();
    resize.disconnect();
    clearInterval(tick);
    clearInterval(keep);
    clearTimeout(imageTimeout);
    clearTimeout(noticeTimer);
    if (wake) wake.release().catch(()=>{});
    if (full && document.fullscreenElement) document.exitFullscreen().catch(()=>{});
    if (theme) theme.content=originalTheme;
    bindNative();
    for (const i of images.keys()) forgetImage(i);
    root.close();
    root.remove();
    if (!popping && !options.nativeApp && history.state?.mujianPractice) history.back();
    options.close?.(archive);
  }
  async function back() {
    if (ended || saving || pace.close()) return;
    if (!overlay.hidden) closeList();
    else finish();
  }
  async function fullscreen() {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await document.documentElement.requestFullscreen();
    } catch { notice('此设备暂时无法使用全屏'); }
  }
  const actions = {
    finish, timer:toggleTimer, prev:()=>step(-1),
    next:()=>index===count-1 ? finish() : step(1), pages:()=>openList(false),
    smaller:()=>resizeFont(-2), larger:()=>resizeFont(2),
    hide:conceal, reveal:conceal, retry:drawSlide, scroll:toggleScroll, zoom:gestures.toggle,
    speed:()=>{
      speed=speeds[(speeds.indexOf(speed)+1)%speeds.length];
      remember('speed',speed);
      button('speed').textContent=speed+'×';
    },
    theme:()=>{ dark=!dark;remember('dark',dark);appearance(); },
    full:fullscreen, return:closeList, again, leave:()=>leave(), save
  };
  listen(root,'click',e=>{
    if (saving) return;
    if (e.target===overlay) return closeList();
    const target = e.target.closest('button');
    if (!target || target.disabled) return;
    if (target.hasAttribute('data-page')) {
      const page = Number(target.dataset.page);
      closeList();
      show(page);
    } else actions[target.dataset.pr]?.();
  });
  // Hiding a focused control (reveal, retry, the disabled first-page arrow)
  // can move focus to the document body even with a modal dialog open.
  listen(document,'keydown',e=>{
    if (!overlay.hidden || e.ctrlKey || e.altKey || e.metaKey || e.isComposing) return;
    if (e.target===divider && e.key.startsWith('Arrow')) {
      e.preventDefault();
      changeSplit(split+(['ArrowUp','ArrowLeft'].includes(e.key) ? -3 : 3),true);
      return;
    }
    const shortcuts = {
      ArrowLeft:()=>step(-1), PageUp:()=>step(-1), ArrowRight:()=>step(1), PageDown:()=>step(1),
      Home:()=>show(0), End:()=>show(count-1), ' ':toggleTimer
    };
    if (!Object.hasOwn(shortcuts,e.key)) return;
    if (e.target===notes && ['Home','End'].includes(e.key)) return;
    e.preventDefault();
    if (!e.repeat) shortcuts[e.key]();
  });
  listen(root,'cancel',e=>{e.preventDefault();back();});
  listen(notes,'pointerdown',stopScroll);
  listen(notes,'wheel',stopScroll,{passive:true});
  listen(notes,'keydown',stopScroll);
  listen(document,'fullscreenchange',()=>{
    full = !!document.fullscreenElement;
    button('full').setAttribute('aria-pressed',String(full));
  });
  async function keepTemp() {
    if (document.hidden || ended) return;
    try { await request(path+'/keep',{}); }
    catch (e) {
      if (ended || ![401,403,404,410].includes(e.status)) return;
      leave();
      options.error?.(e.message);
    }
  }
  listen(document,'visibilitychange',()=>{
    if (document.hidden) {
      const wasRunning = running();
      pause();
      if (wasRunning) root.dataset.interrupted = 'true';
    } else {
      awake();
      if(overlay.hidden)pace.load();
      if (source==='temp') keepTemp();
      if (root.dataset.interrupted) {
        delete root.dataset.interrupted;
        notice('切到后台时已暂停计时');
      }
    }
  });
  if (source==='temp') keep = setInterval(keepTemp,300000);
  if (!options.nativeApp) {
    const push = () => history.pushState({mujianPractice:true},'');
    push();
    listen(window,'popstate',()=>{
      popping=true;
      back();
      if (!ended) push();
      popping=false;
    });
  }

  $('.pr-title').textContent=info.title;
  $('.pr-title').title=info.title;
  $('.pr-number span').textContent=count;
  $('.pr-turn').classList.toggle('pr-left',!!options.left);
  bar.max=count;
  strip.hidden=count===1;
  button('speed').textContent=speed+'×';
  button('full').hidden=!document.fullscreenEnabled || !!document.fullscreenElement;
  button('hide').disabled=!hasNotes;
  const resize = new ResizeObserver(layout);
  document.body.append(root);
  root.showModal();
  appearance();
  resizeFont(0);
  layout();
  show(index,true);
  pace.load();
  resize.observe(panes);
  resize.observe(notes);
  resize.observe(strip);
  awake();
  return {back,step,bindNative};
}
