// The opaque sandbox gets an ArrayBuffer and has no credential or network access.
export async function openEngine({manifest,assetURL,stage,muted=false}) {
  if (!manifest.dynamic) throw Error('静态文稿');
  const [runtimeResponse, deckResponse] = await Promise.all([
    fetch('/static/vendor/ppt-viewer.js'), fetch(assetURL(manifest.dynamic))
  ]);
  if (!runtimeResponse.ok || !deckResponse.ok) throw Error('动态放映素材未就绪');
  const [runtime, bytes] = await Promise.all([runtimeResponse.text(), deckResponse.arrayBuffer()]);
  const frame = document.createElement('iframe');
  frame.setAttribute('sandbox','allow-scripts');
  frame.setAttribute('allow','autoplay');
  frame.title='动态幻灯片';
  frame.style.cssText='display:block;border:0;width:100%;height:100%;background:transparent;';
  const nonce = [...crypto.getRandomValues(new Uint8Array(16))].map(v => v.toString(16).padStart(2,'0')).join('');
  const policy = "default-src 'none'; script-src 'nonce-"+nonce+"'; style-src 'unsafe-inline'; img-src data: blob:; font-src data: blob:; media-src data: blob:; connect-src 'none'; base-uri 'none'; form-action 'none'";
  frame.srcdoc = '<meta charset="utf-8"><meta http-equiv="Content-Security-Policy" content="'+policy+'"><style>html,body,main{margin:0;width:100%;height:100%;overflow:hidden}main{position:relative}button{position:absolute;inset:auto 1em 1em auto;padding:.7em 1em;font:16px sans-serif;z-index:5}</style><main></main><button hidden>启用影音</button><script nonce="'+nonce+'">'+runtime.replace(/<\/script/gi,'<\\/script')+'<\/script>';
  const channel = new MessageChannel();
  const pending = new Map(), counts = new Map(), failed = new Set();
  let sequence = 0;
  let open = true;
  let current = -1;
  function destroy() {
    open=false;
    for (const {reject,timer} of pending.values()) {clearTimeout(timer);reject(Error('播放器已关闭'));}
    pending.clear();
    channel.port1.close();
    frame.remove();
  }
  function request(type, values={}, transfer=[]) {
    if (!open) return Promise.reject(Error('播放器已关闭'));
    const id = ++sequence;
    return new Promise((resolve,reject) => {
      const timer = setTimeout(() => {pending.delete(id); reject(Error('动态放映响应超时'));},type === 'open'?90000:10000);
      pending.set(id,{resolve,reject,timer});
      channel.port1.postMessage({id,type,...values},transfer);
    });
  }
  channel.port1.onmessage = ({data}) => {
    if (data.mediaEnabled) {
      stage.dispatchEvent(new CustomEvent('engineaudioenabled'));
      return;
    }
    if (Number.isInteger(data.fallback)) {
      failed.add(data.fallback);
      if (data.fallback===current) {
        stage.hidden = true;
        stage.dispatchEvent(new CustomEvent('enginefallback',{detail:{index:current}}));
      }
      return;
    }
    const callback = pending.get(data.id);
    if (!callback) return;
    clearTimeout(callback.timer);
    pending.delete(data.id);
    if (data.error) callback.reject(Error(data.error));
    else callback.resolve(data.value);
  };
  try {
    const loaded = new Promise((resolve,reject) => {
      const timer = setTimeout(() => reject(Error('放映窗口未就绪')),15000);
      frame.onload = () => {clearTimeout(timer);resolve();};
    });
    stage.replaceChildren(frame);
    await loaded;
    frame.contentWindow.postMessage({connect:true},'*',[channel.port2]);
    const info = await request('open',{bytes,silent:muted},[bytes]);
    if (info.length !== manifest.slides.length) throw Error('动态文件页数与备用页面不一致');
  } catch (e) { destroy(); throw e; }
  return {
    async show(index,step=0) {
      current = index;
      const page = manifest.slides[index];
      if (!page) return false;
      const result = await request('show',{index,step,expectedSteps:page.steps,staticOnly:!!page.staticOnly || failed.has(index)});
      counts.set(index,result.steps);
      return result.dynamic;
    },
    stepCount(index) { return failed.has(index) ? 0 : counts.get(index) ?? manifest.slides[index]?.steps ?? 0; },
    setMedia(command) {return request('media',{command});},
    destroy
  };
}
