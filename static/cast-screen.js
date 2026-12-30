import {$,app,api,brand,button,confirmAction,dismiss,esc,icon,modal,on,report,sheet,socketURL,toast} from './cast-base.js';
import {Room} from './cast-room.js';
import {stageHTML,toolsHTML} from './cast-board.js';

let room,idle,beat,retry,hideDock,trusted=false,joining=false;
const resume='mujian.activeScreen';
const remember=value=>{try{value?sessionStorage.setItem(resume,value):sessionStorage.removeItem(resume)}catch{}};
function idleOff(){
  clearInterval(beat);clearTimeout(retry);
  const old=idle;idle=null;old?.close();
}
async function listen(){
  if(document.hidden||room||joining)return;
  idleOff();
  try{
    trusted=(await api('/api/cast/receiver')).trusted;
    if(document.hidden||room||joining||!$('#standby'))return;
    $('#standby').hidden=!trusted;
    if(!trusted)return;
    const ws=idle=new WebSocket(socketURL('/ws/cast-idle'));
    ws.onopen=()=>{if(idle===ws)beat=setInterval(()=>{if(ws.readyState===1)ws.send('ping')},18000)};
    ws.onmessage=e=>{
      const m=JSON.parse(e.data);
      if(m.type==='start'&&idle===ws&&!room&&!joining)project(m.id);
    };
    ws.onclose=()=>{if(ws===idle){idleOff();retry=setTimeout(listen,5000)}};
  }catch{retry=setTimeout(listen,6000)}
}
document.addEventListener('visibilitychange',()=>document.hidden?idleOff():!room&&listen());

function landing(error=''){
  document.body.className='';
  app.innerHTML=`<div class="receive">
    <header><a href="/" class="home-logo">${brand}</a><a href="/mobile" class="soft small">${icon('phone',18)}手机控制器</a></header>
    <section class="welcome"><div class="tv-art" aria-hidden="true">
      <div class="beam"></div><div class="tv-illustration"><div class="horizon"><i></i><i></i><i></i></div><div class="foot"></div></div>
      <div class="mini-phone"><i></i><i></i><b>${icon('arrow',28)}</b></div><div class="light-signal"><i></i><i></i><i></i></div></div>
      <div class="join-box"><div class="eyebrow">${icon('screen',19)} 接收放映</div>
      <h1>输入放映码</h1><p class="sub">在手机上选择文稿并点「播放」，<br>将手机显示的 8 位数字填在这里。</p>
      <form id="code-form"><input id="code" name="screen-code" inputmode="numeric" aria-label="八位放映码" maxlength="12" autocomplete="off" placeholder="0000 0000" autofocus required>
        <p class="error" role="alert">${esc(error)}</p>
        <button type="submit" class="solid wide">开始放映 ${icon('arrow')}</button>
      </form><p id="standby" class="success" hidden><i class="dot"></i>也可从信任此浏览器的手机直接发送</p>
      </div></section>
    <footer><span>${icon('shield',17)} 无需登录，讲稿仅在手机上可见</span>
      <nav aria-label="放映帮助"><a href="/guide">使用指南</a><a href="/app">手机端下载 ${icon('download',16)}</a></nav>
    </footer></div>`;
  const code=$('#code');
  code.oninput=()=>{
    const raw=code.value.replace(/\D/g,'').slice(0,8);
    code.value=raw.length>4?raw.slice(0,4)+' '+raw.slice(4):raw;
    $('.error').textContent='';
  };
  $('#code-form').onsubmit=e=>{
    e.preventDefault();
    const raw=code.value.replace(/\s/g,'');
    if(!/^[0-9]{8}$/.test(raw)){ $('.error').textContent='请填写完整的 8 位放映码';code.focus();return }
    join({code:raw});
  };
  listen();
}
async function join(data){
  if(joining||room)return;
  joining=true;idleOff();
  const b=$('#code-form button');
  if(b){b.disabled=true;b.textContent='正在连接…'}
  try{
    const r=await api('/api/cast/redeem',data);
    project(r.id);
  }catch(e){joining=false;landing(e.message)}
  finally{joining=false}
}
function project(ident){
  if(room)return;
  idleOff();remember(ident);
  document.body.className='projecting';
  app.innerHTML=`<div class="projector">
    ${stageHTML}<div class="safety" hidden></div>
    <div class="tv-top"><button data-meter data-do="connection">${icon('network',16)}<span>连接中</span></button>
      <div class="tv-utilities"><button data-do="full">${icon('full',19)}全屏</button><button data-do="quit">${icon('exit',18)}退出本屏</button></div></div>
    <div class="tv-dock"><div class="page-controls">${button('prev','left','上一页')}<button data-do="jump" class="page-label">—</button>${button('next','right','下一页')}</div>${toolsHTML}</div>
    </div>`;
  const root=$('.projector');
  const cover=mode=>{
    if(mode!=='black')root.classList.remove('reveal');
    const panel=$('.safety');
    panel.hidden=!mode;
    panel.textContent=mode==='waiting'?'请在手机确认此屏幕':mode==='stale'?'连接中断，已隐藏画面':'';
    root.classList.toggle('covered',!!mode);
    root.classList.toggle('black',mode==='black');
  };
  room=new Room(root,ident,{
    cover,
    draw:m=>{
      $('.page-label').textContent=(m.page+1)+' / '+room.pages.length;
      $('[data-do="prev"]').disabled=!m.page;
      $('[data-do="next"]').disabled=m.page===room.pages.length-1;
    },
    exit:info=>quit(info.replaced?'此屏幕已在另一标签页接管':'本屏放映已结束'),
    trusted:async()=>{try{trusted=(await api('/api/cast/receiver')).trusted}catch{}},
  });
  // A subsequent explicit pairing refreshes the trust cookie without keeping
  // a browser identity on an ordinary public computer.
  api('/api/cast/receiver').catch(()=>{});
  on(root,{
    connection:()=>room.diagnostics(),prev:()=>room.go(room.page-1),next:()=>room.go(room.page+1),
    jump:()=>{
      modal('跳转到指定页',`<form id="goto"><label>页码 · 共 ${room.pages.length} 页<input type="number" inputmode="numeric" min="1" max="${room.pages.length}" value="${room.page+1}" required></label><button class="solid wide">放映此页</button></form>`);
      $('#goto input').select();
      $('#goto').onsubmit=e=>{e.preventDefault();room.go(Number($('#goto input').value)-1);dismiss()};
    },
    full:toggleFull,
    quit:()=>confirmAction('退出本屏？','此电脑将清除放映画面，手机仍可换屏或结束本场。','退出本屏',async()=>{
      try{await api('/api/cast/'+ident+'/leave',{})}
      catch(e){if(e.status!==410)throw e}
      if(room?.id===ident)quit('已退出本屏');
    })
  });
  refreshFull();
}
function quit(message){
  room?.stop();room=null;remember(null);
  clearTimeout(hideDock);dismiss();
  if(document.fullscreenElement)document.exitFullscreen().catch(()=>{});
  landing();toast(message);
}
async function toggleFull(){
  try{
    if(document.fullscreenElement)await document.exitFullscreen();
    else if(document.documentElement.requestFullscreen)await document.documentElement.requestFullscreen();
    else if(document.documentElement.webkitRequestFullscreen)document.documentElement.webkitRequestFullscreen();
    else throw Error();
  }catch{toast('浏览器未允许全屏，可尝试按 F11')}
}
function refreshFull(){
  if(!room)return;
  const full=!!(document.fullscreenElement||document.webkitFullscreenElement);
  document.body.classList.toggle('fullscreen',full);
  $('[data-do="full"]').innerHTML=icon(full?'shrink':'full',19)+(full?'退出全屏':'全屏');
  reveal();
}
function reveal(){
  if(!room)return;
  const black=$('.projector.black');
  if(black)black.classList.add('reveal');
  document.body.classList.remove('quiet');
  clearTimeout(hideDock);
  if(black||document.body.classList.contains('fullscreen'))hideDock=setTimeout(()=>{
    if($('.tv-dock:hover,.tv-utilities:hover')||sheet.open)return;
    black?.classList.remove('reveal');
    if(document.body.classList.contains('fullscreen'))document.body.classList.add('quiet');
  },2400);
}
for(const k of ['fullscreenchange','webkitfullscreenchange'])document.addEventListener(k,refreshFull);
for(const k of ['pointermove','pointerdown'])document.addEventListener(k,reveal,{passive:true});
document.addEventListener('keydown',e=>{
  if(!room||sheet.open||e.ctrlKey||e.altKey||e.metaKey||e.repeat)return;
  if(['ArrowRight','ArrowDown','PageDown',' ','ArrowLeft','ArrowUp','PageUp','Home','End','f','F'].includes(e.key)){
    if(e.key===' '&&e.target.closest('button'))return;
    e.preventDefault();
    if(e.key.toLowerCase()==='f')toggleFull();
    else if(room.ready())room.go(e.key==='Home'?0:e.key==='End'?room.pages.length-1:
      room.page+(['PageUp','ArrowLeft','ArrowUp'].includes(e.key)?-1:1));
  }
});
async function initial(){
  const ticket=location.hash.slice(1);
  if(ticket)history.replaceState(null,'','/tv');
  if(room||joining){if(ticket)toast('请先退出当前放映');return}
  if(ticket){
    while(document.hidden||document.prerendering){
      await new Promise(ok=>{
        document.addEventListener('visibilitychange',ok,{once:true});
        document.addEventListener('prerenderingchange',ok,{once:true});
      });
    }
    return join({token:ticket});
  }
  let last;
  try{last=sessionStorage.getItem(resume)}catch{}
  if(last&&/^[A-Za-z0-9_-]{22}$/.test(last))project(last);
  else landing();
}
// Pasting a full invite into an already open /tv tab changes only the
// fragment. Browsers do not reload the page or run the module a second time.
window.addEventListener('hashchange',()=>{if(location.hash)initial().catch(report)});
initial().catch(report);
