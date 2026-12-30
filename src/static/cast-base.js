export const $=(s,root=document)=>root.querySelector(s), $$=(s,root=document)=>[...root.querySelectorAll(s)];
export const app=$('#app'), sheet=$('#sheet'), host=document.documentElement.dataset.role==='host';
export const esc=v=>String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
export const id=()=>Array.from(crypto.getRandomValues(new Uint32Array(3)),x=>x.toString(36).padStart(7,'0')).join('');
export const prettySize=n=>n>=1e9?(n/1e9).toFixed(2)+' GB':n>=1e6?(n/1e6).toFixed(1)+' MB':Math.ceil(n/1000)+' KB';
export const clamp=(v,min,max)=>Math.min(max,Math.max(min,v));
export const dateText=t=>new Date(t*1000).toLocaleDateString('zh-CN',{month:'short',day:'numeric'});
export const pageSrc=(room,i,thumb=false)=>'/api/cast/'+encodeURIComponent(room)+'/'+(host?'host':'screen')+'/page/'+i+(thumb?'?thumb=1':'');
export const socketURL=path=>(location.protocol==='https:'?'wss://':'ws://')+location.host+path;
const paths={
  book:'M12 6q-4-3-10-1v14q6-2 10 1 4-3 10-1V5q-6-2-10 1v14',
  files:'M3 6a2 2 0 0 1 2-2h5l2 3h7a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z M3 10h18',
  gallery:'M3 5a2 2 0 0 1 2-2h5v7H3zM14 3h5a2 2 0 0 1 2 2v5h-7zM3 14h7v7H5a2 2 0 0 1-2-2zM14 14h7v5a2 2 0 0 1-2 2h-5z',
  user:'M16 8a4 4 0 1 1-8 0a4 4 0 0 1 8 0ZM4 21v-2a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v2',
  upload:'M12 16V3m-5 5 5-5 5 5M3 14v4a3 3 0 0 0 3 3h12a3 3 0 0 0 3-3v-4',
  download:'M12 3v13m-5-5 5 5 5-5M4 17v2a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2v-2',
  slide:'M5 3h14a2 2 0 0 1 2 2v12H3V5a2 2 0 0 1 2-2zM9 21h6m-3-4v4M8 11l3-3 2 2 3-3',
  screen:'M3 4h18a1 1 0 0 1 1 1v11a1 1 0 0 1-1 1H3a1 1 0 0 1-1-1V5a1 1 0 0 1 1-1zM12 17v3m-4 0h8',
  phone:'M8 2h8a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2zM11 18h2',
  right:'m9 5 7 7-7 7',left:'m15 5-7 7 7 7',arrow:'M4 12h16m-7-7 7 7-7 7',down:'m6 9 6 6 6-6',
  search:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-1.8 5.2L21 21',close:'M6 6l12 12M6 18 18 6',
  play:'M7 4v16l13-8Z',go:'M6 4l10 8-10 8zm13 0v16',pause:'M8 5v14M16 5v14',plus:'M12 5v14M5 12h14',
  pauseClock:'M12 8v5l3 2M9 2h6m-3 0v3m6 2 2-2M20 13a8 8 0 1 1-16 0a8 8 0 0 1 16 0',
  reset:'M4 10a8 8 0 1 1 1 7M4 4v6h6',check:'M4 12l5 5L20 6',
  link:'M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-2 2M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l2-2',
  copy:'M10 8h9a2 2 0 0 1 2 2v9a2 2 0 0 1-2 2h-9a2 2 0 0 1-2-2v-9a2 2 0 0 1 2-2ZM15 4V3H3v12h1',
  share:'M12 15V2M7 7l5-5 5 5M6 10H4v11h16V10h-2',
  shield:'M12 2 3.8 5v6c0 5 3.2 8 8.2 11 5-3 8.2-6 8.2-11V5ZM8.5 12l2.3 2.4 5-5',
  exit:'M11 4H4v16h7M8 12h13m-5-5 5 5-5 5',network:'M4 19v-3m5 3v-7m5 7V8m5 11V4',
  eye:'M2 12c5-10 15-10 20 0-5 10-15 10-20 0ZM15 12a3 3 0 1 1-6 0 3 3 0 0 1 6 0',
  hide:'M3 3l18 18M9 5.5A11 11 0 0 1 22 12l-2.5 3.5M6 6C4 8 3 10 2 12c3 6 10 8 15 5M10 10l4 4',
  pen:'m4 16 12-12a3 3 0 1 1 4 4L8 20l-5 1zM14 6l4 4',undo:'M9 5 3 11l6 6M4 11h10a6 6 0 0 1 6 6v2',
  eraser:'M3 14 14 3a2 2 0 0 1 3 0l4 4a2 2 0 0 1 0 3L10 21H8l-5-5a1.5 1.5 0 0 1 0-2ZM8 9l7 7M10 21h11',
  laser:'M10 10 3 17l4 4 7-7zM15 9l3-3m-6 0V2m6 10h4m-5 3 3 3M9 7 6 4',
  pan:'M12 3v18M3 12h18M9 6l3-3 3 3M9 18l3 3 3-3M6 9l-3 3 3 3m12-6 3 3-3 3',
  zoom:'M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0Zm-1.8 5.2L21 21M7 10h6m-3-3v6',
  trash:'M3 6h18m-16 0 1 15h12l1-15M9 6V3h6v3M10 10v7m4-7v7',
  full:'M3 9V3h6m6 0h6v6M3 15v6h6m6 0h6v-6',shrink:'M3 9h6V3m6 0v6h6M3 15h6v6m6 0v-6h6',
  notes:'M5 3h14v18H5zM9 8h6m-6 4h6m-6 4h3',more:'M5 12h.1m6.9 0h.1m6.9 0h.1',
  lock:'M5 10h14v11H5zM8 10V7a4 4 0 0 1 8 0v3m-4 4v3',
  settings:'M4 7h4m4 0h8M4 17h8m4 0h4M8 4h4v6H8zM12 14h4v6h-4z',
  sound:'m3 9 4 0 5-4v14l-5-4H3zM16 8q4 4 0 8m3-11q7 7 0 14',
  minus:'M5 12h14', info:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 11v5m0-9v.2'
};
export const icon=(name,size=21)=>`<svg aria-hidden="true" class="ico" width="${size}" height="${size}" viewBox="0 0 24 24" fill="${name==='play'?'currentColor':'none'}" stroke="currentColor" stroke-width="${name==='more'?4:name==='network'?2.7:1.8}" stroke-linecap="round" stroke-linejoin="round"><path d="${paths[name]}"/></svg>`;
export const brand=`<span class="brand"><svg width="33" height="33" viewBox="0 0 36 36" aria-hidden="true"><rect x="1" y="1" width="34" height="34" rx="11" fill="#185b48"/><path d="M8 25V11h4l6 7 6-7h4v14h-4V17l-6 7-6-7v8z" fill="#d7fb9c"/><path d="M15 9h6l-3 4z" fill="#fff"/></svg>幕间</span>`;
export const button=(action,name,label,extra='')=>`<button class="square ${extra}" data-do="${action}" title="${label}" aria-label="${label}">${icon(name)}</button>`;
export function on(root,actions){
  root.onclick=e=>{
    const target=e.target.closest('[data-do]');
    if(!target||target.disabled||!Object.hasOwn(actions,target.dataset.do))return;
    Promise.resolve().then(()=>actions[target.dataset.do](target,e)).catch(report);
  };
}
export async function api(path,body,method=body?'POST':'GET'){
  const c=new AbortController(),timer=setTimeout(()=>c.abort(),15000);
  try{
    const r=await fetch(path,{method,signal:c.signal,cache:'no-store',headers:body?{'Content-Type':'application/json'}:{},body:body?JSON.stringify(body):undefined});
    const data=await r.json().catch(()=>({}));
    if(!r.ok)throw Object.assign(new Error(typeof data.detail==='string'?data.detail:'请求未完成，请重试'),{status:r.status});
    return data;
  }catch(e){
    if(e.status)throw e;
    throw new Error('连接中断，请检查网络后重试');
  }finally{clearTimeout(timer)}
}
let toastTimer;
export function toast(message){
  const node=$('#toast');
  (sheet.open?sheet:document.body).append(node);
  node.textContent=message;
  node.hidden=false;
  clearTimeout(toastTimer);
  toastTimer=setTimeout(()=>{node.hidden=true},3000);
}
export function report(e){toast(e.message||'暂时无法完成，请重试')}
export function dismiss(){
  if(sheet.contains($('#toast')))document.body.append($('#toast'));
  if(sheet.open)sheet.close();
}
export function modal(title,content,actions={},extra=''){
  if(sheet.contains($('#toast')))document.body.append($('#toast'));
  sheet.className=extra;
  sheet.innerHTML=`<div class="sheet-body"><div class="sheet-head"><h2 id="sheet-title">${esc(title)}</h2>${button('dismiss','close','关闭')}</div>${content}</div>`;
  on(sheet,{dismiss,...actions});
  if(!sheet.open)sheet.showModal();
  sheet.scrollTop=0;
}
sheet.addEventListener('click',e=>{if(e.target===sheet)dismiss()});
sheet.addEventListener('close',()=>{if(!sheet.open){if(sheet.contains($('#toast')))document.body.append($('#toast'));sheet.replaceChildren()}});
export function confirmAction(title,copy,label,run,danger=false){
  modal(title,`<p class="sub">${esc(copy)}</p><div class="row actions"><button class="soft" data-do="dismiss">取消</button><button class="${danger?'danger':'solid'}" data-do="confirm">${esc(label)}</button></div>`,
    {confirm:async b=>{b.disabled=true;try{await run();if(b.isConnected)dismiss()}finally{b.disabled=false}}});
}
export const get=(key,fallback)=>{try{return JSON.parse(localStorage.getItem('cast.'+key))??fallback}catch{return fallback}};
export const set=(key,value)=>{try{localStorage.setItem('cast.'+key,JSON.stringify(value))}catch{}};
export const prefs={vibrate:get('vibrate',true),volume:get('volume',false),left:get('left',false),dark:get('dark',false),font:get('font',21),confirm:get('confirm',false),pause:get('pause',false)};
export const nativeApp=/MujianApp\//.test(navigator.userAgent);
let channel;
export function native(cmd,fields={}){if(!channel)return false;channel.postMessage(JSON.stringify({cmd,...fields}));return true}
if(host&&nativeApp){
  const connect=e=>{
    if(e.data!=='mujian.native.v1'||!e.ports?.length||e.source)return;
    channel?.close();
    channel=e.ports[0];
    channel.onmessage=event=>{
      let detail;
      try{detail=JSON.parse(event.data)}catch{return}
      window.dispatchEvent(new CustomEvent('mujian',{detail}));
    };
    native('ready');
    window.dispatchEvent(new CustomEvent('mujian',{detail:{type:'ready'}}));
  };
  window.addEventListener('message',connect);
}
export function haptic(){if(prefs.vibrate&&!native('vibrate'))navigator.vibrate?.(18)}
export function setTheme(dark){
  document.documentElement.classList.toggle('dark',dark);
  $('meta[name=theme-color]').content=dark?'#10231f':'#f6f7f1';
  if(host)native('theme',{dark});
}
