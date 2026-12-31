import {$,$$,app,sheet,icon,esc,button,toast,api,report,native,modal,dismiss,confirmAction,on,clamp,prefs,set,setTheme,pageSrc} from './cast-base.js';
import {Room} from './cast-room.js';
import {stageHTML,toolsHTML} from './cast-board.js';
import {Pace} from './pace.js';
import {formatDuration} from './rehearsal.js';

const label=card=>card.pending?'等待你确认':!card.screen?'等待屏幕接入':!card.connected?'等待屏幕重连':card.black?'画面已隐藏':card.away?'屏幕在后台':card.painted==null?'屏幕加载中':'已显示第 '+(card.painted+1)+' 页';
const timeText=sec=>String(Math.floor(sec/60)).padStart(2,'0')+':'+String(sec%60).padStart(2,'0');
// Use the same save/discard choices from the remote and the file list.
export function confirmEnd(card,submit,next=null){
  const saveable=card.source==='library'&&card.paired;
  const warning=card.source==='temp'?'本场临时稿和批注将清理，手机原文件不受影响。':
    card.source==='public'?'公共作品不保存记录。':saveable?'可将逐页用时和批注保存到原稿的放映记录。':'文稿仍保留在个人库。';
  const name=(label,doc)=>{
    const group={library:'个人库',public:'公共作品',temp:'临时稿'}[doc.source];
    const key=doc.doc||doc.id;
    const image=doc.source==='public'?'/gallery/'+key+'/cover':doc.source==='library'?'/api/decks/'+key+'/cover':'';
    return `<div class="show-name">${next&&image?`<img src="${esc(image)}" alt="">`:''}
      <span><small>${label} · ${group}</small><b class="wrap">${esc(doc.title)}</b></span></div>`;
  };
  const verb=next?'切换':'结束';
  const run=async(save,b)=>{
    const buttons=$$('button',sheet),text=b.textContent;
    for(const el of buttons)el.disabled=true;
    b.textContent=save?'正在保存记录…':'正在'+verb+'…';
    try{await submit(save)}
    catch(e){
      if(!b.isConnected)return report(e);
      for(const el of buttons)el.disabled=false;
      b.textContent=text;
      $('#finish-error',sheet).textContent=e.message||'未完成，请重试';
    }
  };
  modal(next?'切换文稿？':'结束本场放映？',`<div class="show-names">${name('当前',card)}
    ${next?icon('down',16)+name('即将放映',next):''}</div>
    <p class="sub">${next?'将结束本场，用新链接或新码连接屏幕。':card.screen?'屏幕将清空。':''}${warning}</p>
    <p id="finish-error" role="alert" class="error"></p>
    <div class="stack">${saveable?`<button class="solid" data-do="save">保存记录并${verb}</button>`:''}
    <button class="${next&&!saveable&&card.source!=='temp'?'solid':'danger'}" data-do="discard">${saveable?'不保存并'+verb:next?'结束本场并切换':'确认结束'}</button>
    <button class="soft" data-do="dismiss">${next?'保持当前放映':'取消'}</button></div>`,
    {save:b=>run(true,b),discard:b=>run(false,b)});
}

export function present(me,callbacks){
  let card=me.current, room, done=false, active=false, cardVisible=true, mode='notes',manual=false,
      shown=-1, until=0, timerBase=0, clock=null, refreshing=false, finishing=false, connected=false,
      devices=[], devicesAt=0, oldCardKey='', layoutReady=false, nativeState='';
  const ident=card.id;
  document.body.className='presenting';
  setTheme(prefs.dark);
  const tall=matchMedia('(orientation: portrait)');
  const preview=i=>pageSrc(ident,i,true);
  app.innerHTML=`<div class="presenter">
   <div class="remote-head">${button('back','left','回到首页')}<button class="peer-state" data-do="pair"><span></span>${icon('down',15)}</button>
   <button data-meter data-do="connection"><i>${icon('network',16)}</i><span>连接中</span></button><button class="end" data-do="end">结束</button></div>
   <div class="remote-body">
    <div class="remote-options"><div class="segmented"><button data-do="notes">讲稿</button><button data-do="sync">同步画面</button></div>
    <button data-do="timer" class="clock">${icon('pauseClock',17)}<b>开始计时</b></button>
    ${button('settings','settings','放映设置')}</div>
    <div class="paper">
      <div class="previews"><button data-do="here"><img alt="当前页"><span>当前页</span></button><button data-do="ahead"><img alt="下一页"><span>下一页</span></button></div>
      <button id="cast-pace" type="button" hidden></button>
      <div class="notes-text" tabindex="0"></div>
    </div>
    <div class="synchronous">${stageHTML}${toolsHTML}</div>
    <div class="utilities"><button data-do="pages">${icon('gallery',18)}<span id="cursor">—</span></button><button data-do="black">${icon('hide',19)}隐藏画面</button>${button('pair','screen','连接与换屏')}</div>
    <div class="thumb-controls"><button class="back" data-do="prev">${icon('left',23)}上一页</button><button data-do="next" class="advance">下一页 ${icon('arrow',26)}</button></div>
   </div></div><section class="invite" hidden></section>`;
  const root=$('.presenter'),invite=$('.invite');
  const pace=new Pace({count:card.count,deck:card.source==='library'?card.doc:null,button:$('#cast-pace'),refresh:timer});
  const manage=(action,opts={})=>api('/api/cast/'+ident+'/control',{action,...opts});
  function copied(link){
    if(done||!link)return;
    if(link===me.url){toast('已复制接收网址，电脑打开后还需输入放映码');return}
    if(link!==card.link)return;
    const b=$('[data-do=copy]',invite);
    if(!b)return;
    b.innerHTML=icon('check',20)+'链接已复制';
    clearTimeout(b.reset);
    b.reset=setTimeout(()=>{if(b.isConnected)b.innerHTML=icon('copy',20)+'复制放映链接'},3200);
  }
  async function copyText(link){
    if(!link||done||refreshing)return;
    if(native('copy',{link}))return;
    try{await navigator.clipboard.writeText(link);copied(link)}
    catch{
      if(done||link!==card.link&&link!==me.url)return;
      modal('长按复制链接',`<input id="address" aria-label="放映链接" readonly value="${esc(link)}">`);
      $('#address').select();
    }
  }
  const clientClock=()=>clock?.since!=null?performance.now()-timerBase:0;
  function timer(){
    if(done)return;
    const total=Object.values(clock?.pages||{}).reduce((sum,v)=>sum+v,0)+clientClock();
    pace.paint(clock?.pages,Math.max(shown,0),clientClock(),!clock?'待计时':clock.since==null?'已暂停':'');
    $('.clock b').textContent=!clock?'开始计时':formatDuration(total);
    $('.clock').classList.toggle('running',clock?.since!=null);
    $('.clock').classList.toggle('paused',!!clock&&clock.since==null);
    if($('#elapsed'))$('#elapsed').textContent=formatDuration(total);
    if($('#left-time')){
      const seconds=Math.max(0,Math.ceil((until-performance.now())/1000));
      $('#left-time').textContent=seconds?'剩余 '+timeText(seconds):'入口已过期';
      if(!seconds)for(const b of $$('[data-needs-key]',invite))b.disabled=true;
    }
    if(cardVisible&&me.user&&Date.now()-devicesAt>7000&&!document.hidden)fetchDevices();
  }
  function bindNative(force=false){
    if(done)return;
    const active=!cardVisible,volume=prefs.volume&&!sheet.open, key=[active,volume,prefs.dark].join('/');
    if(!force&&key===nativeState)return;
    if(native('control',{active,volume})){
      nativeState=key;
      if(force)native('theme',{dark:prefs.dark});
    }
  }
  const watchSheet=new MutationObserver(()=>bindNative());
  watchSheet.observe(sheet,{attributes:true,attributeFilter:['open']});
  function style(){
    $('.thumb-controls').classList.toggle('reverse',prefs.left);
    $('.notes-text').style.fontSize=prefs.font+'px';
    root.dataset.mode=mode;
    $('[data-do="sync"]').setAttribute('aria-selected',mode==='sync');
    $('[data-do="notes"]').setAttribute('aria-selected',mode==='notes');
    setTheme(prefs.dark);
    bindNative();
  }
  function orientation(){
    if(!manual)mode=tall.matches&&room?.pages.some(s=>s.notes?.trim())?'notes':'sync';
    style();
  }
  function reloadPlan(){
    if(!done&&!document.hidden)pace.load();
  }
  function exit(info){
    if(done)return;
    done=true;
    pace.close();
    document.removeEventListener("visibilitychange",reloadPlan);
    watchSheet.disconnect();
    tall.removeEventListener('change',orientation);
    room.stop();
    setTheme(false);native('control',{active:false});
    if(info.home)callbacks.home(card);
    else callbacks.finish(info);
  }
  function status(newCard){
    if(done||newCard.order<card.order)return;
    const was=card;
    card=newCard;
    until=performance.now()+card.left*1000;
    const ready=room.online&&card.connected&&!card.pending&&(card.painted!=null||card.black);
    if(ready&&!active){active=true;cardVisible=false;dismiss()}
    if(!card.screen&&was.screen){active=false;cardVisible=true}
    if(!connected&&room.online)reloadPlan();
    connected=room.online;
    const message=connected?label(card):'正在重连';
    if($('.peer-state span').textContent!==message)$('.peer-state span').textContent=message;
    $('.peer-state').classList.toggle('caution',!ready||card.black);
    root.classList.toggle('shielded',card.black);
    if(was.black!==card.black||!layoutReady)$('[data-do="black"]').innerHTML=icon(card.black?'eye':'hide',19)+(card.black?'恢复画面':'隐藏画面');
    controls();
    paintCard();
  }
  function controls(){
    const enabled=room.ready();
    $('[data-do="next"]').disabled=!enabled||room.page>=room.pages.length-1;
    $('[data-do="prev"]').disabled=!enabled||room.page<=0;
    $('[data-do="black"]').disabled=!room.online;
    $('.clock').disabled=!room.online;
  }
  function draw(m){
    clock=m.timing;
    if(clock?.since!=null)timerBase=performance.now()-Math.max(0,m.server_ms-clock.since);
    if(shown!==m.page||m.pages){
      shown=m.page;
      if(!layoutReady){layoutReady=true;orientation()}
      const page=room.pages[m.page],next=room.pages[m.page+1];
      $('#cursor').textContent=(m.page+1)+' / '+room.pages.length;
      const here=$('[data-do="here"]'),ahead=$('[data-do="ahead"]');
      $('img',here).src=preview(m.page);
      $('span',here).textContent='当前 · '+(m.page+1);
      ahead.disabled=!next;
      $('img',ahead).hidden=!next;
      if(next)$('img',ahead).src=preview(m.page+1);
      $('span',ahead).textContent=next?'下一页 · '+(m.page+2):'最后一页';
      const text=$('.notes-text');
      text.textContent=page.notes?.trim()||'本页没有演讲稿';
      text.classList.toggle('muted',!page.notes?.trim());text.scrollTop=0;
    }
    timer();controls();
  }
  function paintCard(force=false){
    root.hidden=cardVisible;invite.hidden=!cardVisible;
    bindNative();
    if(!cardVisible)return;
    const key=[card.link,card.screen,card.connected,card.pending,card.confirm,card.painted,card.black,card.away,connected].join('/');
    if(oldCardKey===key&&!force)return;
    oldCardKey=key;
    const code=card.code?card.code.slice(0,4)+' '+card.code.slice(4):'---- ----';
    const degraded=card.degraded?'按静态页放映，动画和音视频不播放':'';
    invite.innerHTML=`<div class="card-wrap"><div class="between card-top">${button('back','left',card.paired?'回到文件库':'取消连接并返回文件库')}
      <h2>${card.screen?'放映屏幕':'连接屏幕'}</h2><button class="end" data-do="end">结束</button></div>
      <div class="connection-file"><img alt="" src="${preview(0)}"><div><b>${esc(card.title)}</b>
        <small>${card.count} 页 · ${({public:'公共作品',temp:'临时放映',library:'个人库'})[card.source]}</small></div></div>
      ${degraded?`<p class="limitation">${icon('info',15)}${degraded}</p>`:''}
      ${!card.screen?`<div class="link-box"><div class="between"><span class="pulsing">${connected?'等待屏幕接入':'正在连接服务'}</span><span id="left-time"></span></div>
      <div class="url">${icon('link',18)}<span>${esc(card.link?card.link.split('#')[0]+'#'+card.link.split('#')[1].slice(0,6)+'…':me.url)}</span></div>
        <div class="row"><button class="lime" data-needs-key data-do="copy">${icon('copy',20)}复制放映链接</button>
        <button data-needs-key class="share" aria-label="分享链接" data-do="share">${icon('share')}</button></div></div>
      <div class="pair-code"><div class="hint">也可以在电脑打开</div><button class="address" data-do="address">${esc(me.url.replace(/^https?:\/\//,''))} ${icon('copy',15)}</button>
        <strong aria-label="放映码 ${code}">${code}</strong><div class="hint">输入上方 8 位放映码即可播放</div></div>
      <div class="between key-actions"><label><input type="checkbox" id="consent" ${card.confirm?'checked':''}>先确认屏幕</label>
      <button class="text" data-do="refresh">${icon('reset',16)} 重新生成</button></div><div id="targets"></div>`:
      `<div class="linked panel"><div class="screen-symbol">${icon('screen',36)}</div><h2>${esc(card.screen)}</h2>
      <p class="sub">${connected?label(card):'正在重连'}</p>
      <div class="stack">${card.pending?'<button class="solid" data-do="allow">确认在此屏幕放映</button>':
        active?'<button class="solid" data-do="return">回到遥控</button>':''}
      ${me.user&&card.painted!=null?`<button class="soft" data-do="trust">${icon('shield',18)}信任这台设备</button>`:''}
      <button class="soft warn" data-do="refresh">撤回并换屏</button></div></div>`}
      <p class="footnote">${card.screen?'仅在自己的电脑上设置信任。':card.paired?'换屏不会清除本场的批注与计时。':'链接与放映码仅可使用一次，返回文件库会撤销本次连接。'}</p>
      <button data-do="end" class="text wide">${card.paired?'结束放映':'取消本场'}</button></div>`;
    if($('#consent'))$('#consent').onchange=e=>manage('confirm',{value:e.target.checked}).then(status).catch(report);
    renderDevices();timer();
  }
  async function fetchDevices(){
    devicesAt=Date.now();
    try{devices=await api('/api/cast/devices');if(!done)renderDevices()}catch{}
  }
  function renderDevices(){
    const holder=$('#targets');
    if(!holder)return;
    if(!devices.length){holder.replaceChildren();return}
    holder.innerHTML=`<h3>信任的设备</h3><div class="panel group">${devices.map(d=>`<button class="line" data-needs-key data-do="target" data-id="${d.id}" ${d.status!=='online'||!card.link?'disabled':''}>
      ${icon('screen',18)}<span>${esc(d.label)}</span><small>${d.status==='online'?'发送':d.status==='busy'?'放映中':'请打开接收页'}</small></button>`).join('')}</div>`;
  }
  async function regenerate(){
    if(refreshing)return;
    refreshing=true;
    for(const b of $$('[data-needs-key],[data-do=refresh]',invite))b.disabled=true;
    try{
      status(await manage('refresh'));
      if(!done)toast('已换码，请重新复制放映链接');
    }finally{refreshing=false;if(!done)paintCard(true)}
  }
  async function finish(save,paired){
    if(finishing||done)return;
    finishing=true;
    try{exit(await manage('end',{save,paired}))}
    catch(e){
      finishing=false;
      if(!done)throw e;
    }
  }
  function end(){
    if(finishing)return;
    const snapshot=card;
    confirmEnd(snapshot,save=>finish(save,snapshot.paired));
  }

  function privateView(page){
    const selected=room.pages[page];if(!selected)return;
    modal('私下预览 · 第 '+(page+1)+' 页',`<div class="preview-panel">
      <img src="${pageSrc(ident,page)}" alt="第 ${page+1} 页">
      <div class="preview-text">${esc(selected.notes||'本页没有讲稿')}</div></div>
      <div class="between">${button('prev','left','预览上一页','soft')}
        <button class="text" data-do="dismiss">回到当前页</button>${button('next','right','预览下一页','soft')}</div>
      <button class="solid wide" data-do="show">${card.black?'切到此页，保持隐藏':'放映此页'}</button>`,{
        prev:()=>privateView(page-1),next:()=>privateView(page+1),
        show:()=>{if(!room.ready())return toast('请等待屏幕重新连接');room.go(page);dismiss()}
      },'private');
    $('[data-do=prev]',sheet).disabled=page===0;
    $('[data-do=next]',sheet).disabled=page===room.pages.length-1;
  }
  function pageBrowser(){
    modal('选择预览页',`<p class="sub">仅在手机浏览，点「放映此页」才会切换屏幕。</p>
      <div class="page-grid">${room.pages.map((p,i)=>`<button data-do="peek" data-index="${i}" class="${room.page===i?'selected':''}"><img alt="" loading="lazy" src="${preview(i)}"><b>${i+1}</b></button>`).join('')}</div>`,
      {peek:b=>privateView(Number(b.dataset.index))},'private');
    $('.page-grid .selected')?.scrollIntoView({block:'center'});
  }
  function settings(){
    modal('放映设置',`<div class="group"><div class="setting"><b>讲稿字号</b><div class="row">${button('smaller','minus','减小字号','soft')}<b id="font">${prefs.font}</b>${button('bigger','plus','增大字号','soft')}</div></div>
      ${[['dark','深色讲稿'],['left','左手操作'],['vibrate','轻振反馈'],['pause','隐藏画面时暂停计时']].map(([key,val])=>`<label class="setting"><b>${val}</b><input type="checkbox" role="switch" data-key="${key}" ${prefs[key]?'checked':''}></label>`).join('')}
      </div><button class="soft wide" data-do="pair">${icon('screen',18)} 连接与换屏</button>`,{
      smaller:()=>font(-2),bigger:()=>font(2),pair:openCard
    });
    function font(delta){
      prefs.font=clamp(prefs.font+delta,15,41);set('font',prefs.font);style();$('#font').textContent=prefs.font;
    }
    for(const el of $$('input[data-key]',sheet))el.onchange=()=>{set(el.dataset.key,prefs[el.dataset.key]=el.checked);style()};
  }
  function timePanel(){
    if(!clock){room.send({type:'timer',action:'start'});return}
    const running=clock.since!=null;
    modal('排练计时',`<h1 id="elapsed"></h1><p class="sub">再次回到之前的页面会累加用时。</p><div class="stack">
      <button class="solid" data-do="toggle">${icon(running?'pause':'play')}${running?'暂停计时':'继续计时'}</button><button class="soft" data-do="reset">重新计时</button></div>`,{
      toggle:()=>{room.send({type:'timer',action:running?'pause':'resume'});dismiss()},
      reset:()=>confirmAction('重新计时？','本场已累计的逐页用时将清零。','确认重置',()=>room.send({type:'timer',action:'reset'}),true)
    });timer();
  }
  function trust(){
    modal('信任此浏览器',`<p class="sub">下次电脑打开接收页时，手机可直接发送文稿。请勿信任公共电脑。</p>
      <label>设备名称<input id="name" value="${esc(card.screen)}" maxlength="32"></label>
      <button class="solid wide" data-do="save">确认信任</button>`,{
      save:async()=>{await manage('trust',{label:$('#name').value});dismiss();toast('已添加到信任的设备');fetchDevices()}
    });
  }
  async function back(){
    if(finishing||done||pace.close())return;
    if(cardVisible&&active){cardVisible=false;paintCard();return}
    if(card.paired){exit({home:true});return}
    // Revocation is conditional on the server. A concurrent screen claim
    // wins over Back, and a previously used screen never counts as unused.
    finishing=true;
    invite.inert=true;
    invite.setAttribute('aria-busy','true');
    try{exit(await manage('cancel_wait'))}
    catch(e){
      if(done)return;
      finishing=false;
      invite.inert=false;
      invite.removeAttribute('aria-busy');
      if(e.status===410)return exit({});
      toast(e.status===409?e.message:'未能撤销连接，请检查网络后再返回');
    }
  }
  function openCard(){
    dismiss();cardVisible=true;paintCard(true);if(me.user)fetchDevices();
  }
  const step=delta=>{if(!cardVisible)room.go(room.page+delta)};
  on(root,{
    prev:()=>step(-1),next:()=>step(1),end,back,pair:openCard,connection:()=>room.diagnostics(),
    notes:()=>{manual=true;mode='notes';style()},sync:()=>{manual=true;mode='sync';style()},
    black:()=>room.send({type:'black',value:!card.black,pause:prefs.pause}),
    pages:pageBrowser,ahead:()=>privateView(room.page+1),here:()=>privateView(room.page),timer:timePanel,settings
  });
  on(invite,{
    end,back,return:back,trust,copy:()=>copyText(card.link),address:()=>copyText(me.url),
    share:async()=>{
      if(native('share',{link:card.link}))return;
      if(!navigator.share)return copyText(card.link);
      try{await navigator.share({url:card.link,title:'幕间 · 打开放映'})}catch(e){if(e.name!=='AbortError')report(e)}
    },
    allow:async()=>status(await manage('allow')),
    refresh:()=>card.screen?confirmAction('撤回当前屏幕？','将关闭旧屏幕并生成新入口，页码、批注和计时保持不变。','撤回并换屏',regenerate,true):regenerate(),
    target:async b=>{b.disabled=true;try{status(await manage('target',{device:b.dataset.id}))}finally{b.disabled=false}}
  });
  tall.addEventListener('change',orientation);
  room=new Room(root,ident,{
    status,draw,tick:timer,exit,
    offline:()=>{connected=false;$('.peer-state span').textContent='正在重连';controls();paintCard()},
  });
  document.addEventListener("visibilitychange",reloadPlan);
  status(card);style();pace.load();
  return {back,step,bindNative,copied};
}
