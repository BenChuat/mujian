import { parse } from '@web-ppt/core';
import { Viewer } from '@web-ppt/viewer-core';
import { prepareAdvancedRendering } from '@web-ppt/core/advanced-rendering';
import { prepareModernCharts } from '@web-ppt/core/modern-charts';

const surface = document.querySelector('main');
const enableSound = document.querySelector('button');
let pres, viewer, port, muted;
const failed = new Set();
let activePage = -1;
let mediaRevision = 0;

function makeViewer(index) {
  viewer?.destroy();
  viewer = new Viewer(surface, pres, {index, skipHidden:false, animate:true, autoAdvance:false, media:'player'});
  viewer.onLinkClick = () => true;
}
function compatible(elements) {
  for (const item of elements || []) {
    if (item.kind === 'unsupported') return false;
    if (item.media) {
      const {kind, src, mime, external} = item.media;
      if (!src || external || !/^(blob:|data:)/.test(src)) return false;
      if (mime && !document.createElement(kind === 'video' ? 'video' : 'audio').canPlayType(mime)) return false;
    }
    if (item.children && !compatible(item.children)) return false;
  }
  return true;
}
function mediaNodes() {
  return [...(surface.lastElementChild?.querySelectorAll('video,audio') || [])];
}
function configureMedia() {
  for (const element of mediaNodes()) {
    element.muted = muted;
    element.playsInline = true;
  }
}
function show(index, step, staticOnly, expectedSteps) {
  enableSound.hidden = true;
  if (activePage !== index) {
    mediaRevision++;
    for (const element of mediaNodes()) element.pause();
  }
  activePage = index;
  if (staticOnly || failed.has(index) || !compatible(pres.slides[index]?.elements)) {
    failed.add(index);
    return {dynamic:false,steps:0};
  }
  if (!viewer) makeViewer(index);
  if (viewer.index !== index) viewer.goTo(index, viewer.index < index ? 'forward' : 'backward');
  if (expectedSteps > 0 && viewer.animationTotal === 0) {
    failed.add(index);
    return {dynamic:false,steps:0};
  }
  const desired = Math.max(0,Math.min(viewer.animationTotal,step));
  if (desired < viewer.animationDone) {
    // Recreate the current slide so a backward jump does not replay intervening slides.
    makeViewer(index);
  }
  while (viewer.animationDone < desired) viewer.playNextAnimation();
  configureMedia();
  return {dynamic:true,steps:viewer.animationTotal};
}
async function media({action,time}) {
  const items = mediaNodes();
  const revision = ++mediaRevision;
  const starts = [];
  for (const el of items) {
    if (Number.isFinite(time) && time >= 0 && Math.abs(el.currentTime-time) > .3) el.currentTime=time;
    if (action === 'pause') el.pause();
    if (action === 'play') starts.push(el.play());
  }
  if (starts.length) {
    let timer;
    try {
      // Hidden tabs can defer play() until they are foregrounded. Let the
      // browser honor the pending request without keeping an RPC open forever.
      await Promise.race([Promise.all(starts),new Promise(resolve => {timer=setTimeout(resolve,6500);})]);
    } catch (e) {
      if (revision===mediaRevision) {
        if (e.name === 'NotAllowedError') enableSound.hidden = false;
        throw e;
      }
    } finally { clearTimeout(timer); }
  }
  return items.map(el => ({kind:el.localName, playing:!el.paused, time:el.currentTime}));
}
enableSound.onclick = () => media({action:'play'}).then(() => {
  enableSound.hidden = true;
  port?.postMessage({mediaEnabled:true});
}).catch(() => { enableSound.hidden = false; });
surface.addEventListener('error', event => {
  if (event.target instanceof HTMLMediaElement && event.target.error && activePage >= 0) {
    failed.add(activePage);
    port?.postMessage({fallback:activePage});
  }
}, true);
// The embedding application owns navigation and a slide may contain hyperlinks.
surface.addEventListener('click', e => {
  if (e.target.closest('a')) { e.stopImmediatePropagation(); e.preventDefault(); }
}, true);
async function dispatch({type,bytes,index,step,staticOnly,expectedSteps,command,silent}) {
  if (type === 'open') {
    muted = silent;
    const buffer = new Uint8Array(bytes);
    await prepareModernCharts(buffer);
    await prepareAdvancedRendering(buffer);
    pres = await parse(buffer, {zip:{maxEntries:16000,maxEntryBytes:250000000,maxTotalBytes:1200000000,maxCompressionRatio:500}});
    for (const font of pres.embeddedFonts || []) {
      if (!font.src?.startsWith('blob:') && !font.src?.startsWith('data:')) continue;
      try {
        const face = new FontFace(font.family, 'url(' + JSON.stringify(font.src) + ')', {
          weight:font.bold ? 'bold':'normal',style:font.italic ? 'italic':'normal'});
        document.fonts.add(await face.load());
      } catch { /* Browser uses the installed replacement when an embedded font cannot load. */ }
    }
    return {length:pres.slides.length};
  }
  if (type === 'show') {
    try { return show(index,step,staticOnly,expectedSteps); }
    catch { failed.add(index); return {dynamic:false,steps:0}; }
  }
  if (type === 'media') return media(command);
}
window.addEventListener('message', event => {
  if (event.source !== parent || !event.ports[0] || port) return;
  port = event.ports[0];
  let pending = Promise.resolve();
  port.onmessage = ({data}) => {
    const reply = async () => {
      try { port.postMessage({id:data.id,value:await dispatch(data)}); }
      catch (error) { port.postMessage({id:data.id,error:error.message || '无法播放'}); }
    };
    // Keep document/slide changes ordered. A deferred play promise must not
    // hold a later pause, seek or slide change hostage in a background tab.
    pending = pending.then(() => { if(data.type==='media') { void reply(); } else { return reply(); } });
  };
  port.start();
});
