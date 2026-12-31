import { $, $$, app, sheet, esc, api, brand, button, icon, on, id, dateText, prettySize, get, set, prefs, native, nativeApp, haptic, setTheme, modal, confirmAction, toast, dismiss, report } from './cast-base.js';
import { present, confirmEnd } from './cast-present.js';

let me,tab='library',search='',page=1,generation=0,items=[],current,refresh,selected,upload,playing=false,lookup;
const appVersion=navigator.userAgent.match(/MujianApp\/([0-9.]+)/)?.[1]||'1.0';
const appCode=Number(navigator.userAgent.match(/MujianCode\/(\d+)/)?.[1]||10000);
const hasUpdate=nativeApp&&Number(document.documentElement.dataset.androidCode)>appCode;
// Only 1.x embeds this controller. Android 2+ uses the data APIs directly.
// Do not navigate the legacy task into the desktop catalogue while upgrading.
const nativeUpgrade=nativeApp&&appCode<20000&&Number(document.documentElement.dataset.androidCode)>=20000;
function preserveControls(){
  if(!nativeApp)return;
  try{
    document.cookie='mj_android_prefs='+encodeURIComponent(JSON.stringify(prefs))+
      '; Max-Age=604800; SameSite=Strict; Path=/'+(location.protocol==='https:'?'; Secure':'');
  }catch{}
}
function upgradePanel(){
  modal('在新版幕间中打开',`<p class="sub">此功能已迁移到 Android 原生界面。更新后可直接在应用内使用，账号和文稿会保留。</p>
    <button class="solid wide" data-do="update">检查更新</button>
    <button class="soft wide" data-do="dismiss">稍后再说</button>`,{update:checkUpdate});
}
if(nativeApp){
  preserveControls();
  window.addEventListener('pagehide',preserveControls);
  document.addEventListener('click',event=>{
    const link=event.target.closest('a[href]');
    if(!link)return;
    if(link.getAttribute('href')==='/guide'){
      event.preventDefault();event.stopPropagation();help();
    }else if(nativeUpgrade&&!link.hasAttribute('download')){
      event.preventDefault();event.stopPropagation();upgradePanel();
    }
  },true);
}
const avatar=()=>`<span class="portrait">${esc(me.user?.name.slice(0,1))}${me.user?.avatar?`<img alt="" src="${esc(me.user.avatar)}">`:''}</span>`;
const navLink=(key,iconName,text)=>`<button data-do="tab" data-key="${key}" class="${key==='more'&&hasUpdate?'has-update':''}" aria-current="${tab===key?'page':'false'}">${icon(iconName,23)}${text}</button>`;
const localButton=`<button class="local-hero" data-do="local">
 <div class="hero-copy"><b>从手机选择</b><span>PPTX · PPT · PDF</span><span class="upload-pill">${icon('upload',17)} 选择文件</span></div>
 <div class="illustration" aria-hidden="true"><i></i><i></i><div class="slide-art"><span></span><b></b><b></b><b></b></div></div></button>`;
const empty=(name,label,action='')=>`<div class="empty">${icon(name,28)}<p>${esc(label)}</p>${action}</div>`;
const statusText={queued:'等待转换',processing:'正在转换',failed:'转换失败'};
function heading(){
  return `<header class="mast">${brand}<div class="row">${me.user?`<button data-do="account" class="account-btn" aria-label="个人信息">${avatar()}<span>${esc(me.user.name)}</span></button>`:'<button data-do="help" class="soft small">如何放映</button>'}</div></header>`;
}
function help(){
  modal('用手机控制放映',`<h3>只想自己练习？</h3><p class="sub">点文稿右侧的「练习」，在手机上同时看 PPT 和演讲稿，无需连接其他设备。</p>
    <button class="soft wide" data-do="tryPractice">${icon('book',18)}用示例练习</button>
    <h3>1　手机选稿</h3><p class="sub">点封面查看详情，点右侧播放键生成放映码。公共作品可以免登录试用，本地文稿需登录后上传转换。</p>
    <h3>2　电脑打开链接</h3><p class="sub">复制或分享放映链接，在电脑浏览器打开。也可以在电脑访问 <b class="wrap">${esc(me.url)}</b>，输入手机上的 8 位放映码。</p>
    <h3>3　回到手机遥控</h3><p class="sub">电脑显示第一页后即可翻页、查看讲稿。用完请点「结束」。公共电脑请勿设为信任设备。</p>
    ${nativeApp?`<h3>4　同步与练习</h3><p class="sub">在「同步」中长按移动激光笔，画笔可标记，橡皮可擦除笔迹。练习时可调节讲稿字号、自动滚动，结束后点逐页用时回看讲稿。</p>`:
      `<a class="text wide" href="/guide">查看完整使用指南 ${icon('right',17)}</a>`}
    <button class="solid wide" data-do="dismiss">知道了</button>`,{tryPractice:b=>practice({id:'forest'},'demo',b)});
}
const sourceName={library:'个人库',public:'公共作品',temp:'临时稿'};
const sameFile=(item,source)=>me.current?.doc===item.id&&me.current.source===source;
const cover=(item,source)=>source==='public'?'/gallery/'+item.id+'/cover':source==='library'?'/api/decks/'+item.id+'/cover':'';
function tile(item,source){
  const ready=item.status==='ready',pub=source==='public',temp=source==='temp';
  const image=cover(item,source),live=sameFile(item,source);
  const subtitle=pub?item.pages+' 页 · '+(item.notes?'含讲稿':'仅正文'):`${item.dual?'双文件':esc(item.ext?.toUpperCase())} · ${prettySize(item.size)}${item.pages?' · '+item.pages+' 页':''}`;
  return `<article class="file-card${live?' in-show':''}" data-source="${source}" data-key="${esc(item.id)}">
   <button class="file-main" data-do="detail" aria-label="查看文稿 · ${esc(item.title)}">
    <span class="thumb">${icon(temp?'pauseClock':pub?'gallery':'slide',25)}${ready&&image?`<img loading="lazy" alt="" src="${esc(image)}">`:''}</span>
    <span class="file-text"><b>${esc(item.title)}</b><span>${subtitle}</span>
    ${live?`<em class="now-playing">${me.current.paired?'当前放映':'等待连接'}</em>`:!ready?`<em class="${item.status==='failed'?'error':''}">${statusText[item.status]}</em>`:temp?'<em>临时稿</em>':''}</span>
   </button>
   ${ready?`<button class="practice-shortcut" data-do="practice" aria-label="练习 · ${esc(item.title)}">${icon('book',20)}练习</button>
   <button class="play" data-do="play" aria-label="${live?'继续':'播放'} · ${esc(item.title)}">${icon(live?'screen':'play',19)}</button>`:button('detail','more','文稿选项')}</article>`;
}
function fileActions(b){
  const {key,source}=b.closest('[data-source]').dataset;
  const item=(source==='temp'?me.temps:items).find(d=>d.id===key);
  if(item)return {source,item};
}
function detail(b){
  const file=fileActions(b);if(!file)return;
  showDetail(file.item,file.source);
}
function showDetail(item,source){
  const ready=item.status==='ready',image=cover(item,source),live=sameFile(item,source);
  const pub=source==='public',temp=source==='temp';
  const url='/api/gallery/'+item.id+'/public.pptx';
  modal('文稿详情',`${ready&&image?`<img class="cover-preview" alt="文稿封面" src="${esc(image)}">`:''}
    <h3 class="wrap">${esc(item.title)}</h3>
    <p class="sub">${sourceName[source]} · ${item.dual?'双文件 · ':''}${item.pages?item.pages+' 页 · ':''}${temp?'闲置或放映结束后清理':pub?(item.notes?'含讲稿':'仅含正文'):item.created_at?dateText(item.created_at):'已完成转换'}
    ${ready?'':' · '+statusText[item.status]}</p>
    ${item.error?`<p class="error">${esc(item.error)}</p>`:''}
    <div class="stack">${ready?`<button class="solid" data-do="play">${icon(live?'screen':'play',18)}${live?'继续当前放映':me.current?'切换到这份文稿':'开始放映'}</button>
      <button class="soft practice-choice" data-do="practice">${icon('book',19)}开始练习<small>同屏看稿 · 无需连接</small></button>`:''}
    ${temp?(live?'':'<button class="danger" data-do="cancel">删除临时稿</button>'):pub?`<button class="soft" data-do="download">${icon('download')}下载公开版</button>`:
      `${ready?`<a class="soft" href="/history/${item.id}">${icon('pauseClock')}放映记录</a>`:''}
      ${item.status==='failed'?'<button class="soft" data-do="retry">重新转换</button>':''}
      <a class="soft" href="/decks/${item.id}">文件详情</a>`}</div>`,{
    play:()=>start(item,source),
    practice:b=>practice(item,source,b),
    cancel:()=>confirmAction('删除临时稿？','手机原文件不会受到影响。','删除',async()=>{await api('/api/cast/temp/'+item.id,null,'DELETE');await load()},true),
    retry:async()=>{await api('/api/decks/'+item.id+'/retry',{});dismiss();await load()},
    download:()=>{
      if(!me.user)return login();
      if(!native('download',{id:item.id,name:item.title})){
        const a=document.createElement('a');a.href=url;a.download='';a.click();
      }
      dismiss();
    }
  });
}
function setting(key,name,desc=''){
  return `<label class="setting"><span><b>${name}</b>${desc?`<small>${desc}</small>`:''}</span><input type="checkbox" role="switch" data-pref="${key}" ${prefs[key]?'checked':''}></label>`;
}
async function checkUpdate(){
  if(me.current)return toast('请先结束当前放映，再更新应用');
  preserveControls();
  if(appCode>10000){
    if(!native('update'))toast('正在连接手机，请稍后再试');
    return;
  }
  // 1.0 was shipped without an installer. Keep the one-time upgrade reachable
  // even though that WebView deliberately blocks direct APK navigation.
  const info=await api('/api/android/update');
  if(info.code<=appCode)return toast('已是最新版本');
  modal('发现新版本 '+info.version,`<p class="sub">${esc(info.notes)}</p>
    <p class="sub">当前为 1.0 版。请在手机浏览器打开下面的网址，下载后直接覆盖安装一次。请勿卸载旧版，以保留登录与偏好。</p>
    <label>下载页<input id="upgrade-url" readonly value="${esc(location.origin+'/app')}"></label>
    <button class="solid wide" data-do="copy">${icon('copy',18)}复制下载页网址</button>
    <p class="sub">安装后，在「我的」里就能直接检查和安装更新。</p>`,
    {copy:async()=>{
      const field=$('#upgrade-url');
      try{await navigator.clipboard.writeText(field.value);toast('已复制，请粘贴到手机浏览器')}
      catch{field.focus();field.select();toast('长按选中的网址即可复制')}
    }});
}
function profile(){
  const u=me.user;
  return `<h1>我的</h1>${u?`<div class="panel person"><div class="row">${avatar()}<div><h2>${esc(u.name)}</h2><small>${esc(u.email)}</small></div></div>
    <progress max="${u.quota||1}" value="${u.used}"></progress><small>已使用 ${prettySize(u.used)} / ${prettySize(u.quota)}</small></div>
    <div class="panel group"><a class="line" href="/profile">${icon('user')}个人资料与密码 ${icon('right',16)}</a>
    <button class="line" data-do="devices">${icon('screen')}信任的设备 ${icon('right',16)}</button></div>`:
    `<div class="panel group"><button class="line" data-do="login">${icon('user')}登录或创建账号 ${icon('right',16)}</button></div>`}
    ${nativeApp?`<div class="panel group"><button class="line updater" data-do="update">${icon('download')}<span>检查更新<small>当前版本 ${esc(appVersion)}</small></span>${hasUpdate?`<em>新版 ${esc(document.documentElement.dataset.androidVersion)}</em>`:''}${icon('right',16)}</button></div>`:''}
    <h3 class="section">放映偏好</h3><div class="panel group">
    ${setting('confirm','先确认屏幕','屏幕打开链接后，在手机确认才显示文稿')}
    ${nativeApp?setting('volume','音量键翻页','前台遥控和练习时，上键后退，下键前进'):''}
    ${setting('vibrate','翻页振动') + setting('left','左手操作') + setting('dark','深色讲稿') + setting('pause','隐藏画面时暂停计时')}</div>
    ${u?`<button class="soft wide warn" data-do="logout">${icon('exit')}退出登录</button>`:''}
    <p class="footnote">幕间 · 手机控制器 · <a href="/guide">使用指南</a>${nativeApp?'':' · <a href="/app">手机端下载</a>'}</p>`;
}
async function deviceList(){
  const devices=await api('/api/cast/devices');
  modal('信任的设备',`<p class="sub">只在自己的电脑上添加。电脑打开接收页后，手机可以直接发送。闲置 30 天后需重新信任。</p>
    ${devices.length?devices.map(d=>`<div class="device-line" data-id="${d.id}"><div><b>${esc(d.label)}</b><small>${dateText(d.last)} 使用 · ${({online:'可接收',offline:'离线',busy:'放映中'})[d.status]}</small></div>
      ${button('rename','pen','重命名')}${button('remove','trash','移除')}</div>`).join(''):empty('screen','连接屏幕后，可在遥控页添加信任') }`,{
    rename:b=>{
      const d=devices.find(x=>x.id===b.parentNode.dataset.id);
      modal('重命名',`<label>设备名称<input id="label" maxlength="32" value="${esc(d.label)}"></label><button data-do="save" class="solid wide">保存</button>`,
        {save:async()=>{await api('/api/cast/devices',{action:'rename',id:d.id,label:$('#label').value});await deviceList()}});
    },
    remove:b=>confirmAction('移除此设备？','下次需要重新使用链接或放映码连接。','移除',async()=>{
      await api('/api/cast/devices',{action:'remove',id:b.parentNode.dataset.id});await deviceList();
    },true)
  });
}
const searchBox=()=>`<label class="search">${icon('search',18)}<input type="search" id="query" value="${esc(search)}" placeholder="搜索文稿" aria-label="搜索文稿" maxlength="180" enterkeyhint="search"></label>`;
function supports(key) {
  return me?.instance?.capabilities?.[key] !== false;
}
function home(){
  if(!me||current)return;
  clearTimeout(refresh);clearTimeout(lookup);generation++;
  items=[];
  document.body.className='library';
  setTheme(false);
  native('control',{active:false});
  if(tab==='public'&&!supports('gallery'))tab='library';
  const mine=tab==='library',logged=!!me.user;
  app.innerHTML=`<div class="home">${heading()}<div id="resume"></div>
    <div class="content">${tab==='more'?profile():mine?
    `<h1>我的文件</h1>${localButton}
      <div id="temporary"></div>
      ${logged?`<div class="section-title"><h2>个人库</h2>${searchBox()}</div>`:
      `<div class="panel sign-in"><div><h2>同步个人文件库</h2><p>登录后即可选稿和保存排练记录。</p></div><button class="solid small" data-do="login">登录</button></div>
        <div class="section-title" ${supports('gallery')?'':'hidden style="display:none"'}><h2>公共作品</h2><button class="text" data-do="explore">全部 ${icon('right',17)}</button></div>`}`:
    `<h1>公共作品</h1>${searchBox()}<p class="section-hint">可直接练习或放映，公共作品不保存记录。</p>`}
    ${tab==='more'?'':'<div id="list"><div class="skeleton"></div><div class="skeleton"></div></div>'}</div></div>
    <nav class="tabs" aria-label="主导航">${navLink('library','files','文件')}${supports('gallery')?navLink('public','gallery','公共作品'):''}${navLink('more','user','我的')}</nav>`;
  on(app,{...homeActions});
  app.onchange=e=>{
    const key=e.target.dataset.pref;
    if(key&&key in prefs){set(key,prefs[key]=e.target.checked);preserveControls()}
  };
  if($('#query')){
    $('#query').oninput=e=>{
      const value=e.target.value;
      clearTimeout(lookup);clearTimeout(refresh);generation++;
      lookup=setTimeout(()=>{search=value;page=1;list()},230);
    };
  }
  renderResume();
  if(tab!=='more')list();
}
function renderResume(){
  const active=me.current;
  if(!$('#resume'))return;
  const state=!active?.screen?'等待连接':active.pending?'待确认':!active.connected?'等待重连':active.black?'已隐藏':'第 '+(active.page+1)+' 页';
  $('#resume').innerHTML=active?`<div class="resume">
    <button class="resume-show" data-do="resume">${icon('screen')}<span><b>继续放映 · ${state}</b><small>${esc(active.title)}</small></span>${icon('right',17)}</button>
    <button class="resume-end" data-do="endCurrent">结束</button></div>`:'';
}
const inProgress=d=>d.status==='queued'||d.status==='processing';
function scheduleUpdates(){
  clearTimeout(refresh);
  if(current||!$('#list')||tab!=='library'||![...me.temps,...items].some(inProgress))return;
  refresh=setTimeout(updateRows,2700);
}
async function updateRows(){
  if(current||document.hidden)return;
  if(upload||playing||sheet.open){scheduleUpdates();return}
  const n=generation;
  // Only replace changed rows. Rebuilding the page loses the search cursor,
  // loaded pages and scroll position on small phones.
  const pending=[...me.temps,...items].filter(inProgress);
  for(const d of pending){
    if(current||n!==generation)return;
    const temp=me.temps.includes(d);
    const row=$('.file-card[data-key="'+CSS.escape(d.id)+'"]');
    if(!row)continue;
    try{
      const data=await api('/api/cast/progress/'+d.id);
      if(current||n!==generation)return;
      if(data.status===d.status)continue;
      Object.assign(d,data);
      row.outerHTML=tile(d,temp?'temp':'library');
    }catch(e){
      if(n!==generation||current)return;
      if([401,403,404,410].includes(e.status))return load();
      break;
    }
  }
  if(n===generation)scheduleUpdates();
}
const homeActions={
  tab:b=>switchTab(b.dataset.key),account:()=>switchTab('more'),explore:()=>switchTab('public'),login:()=>login(),help,
  update:checkUpdate,nextPage:()=>{page++;list(true)},retry:()=>list(),local:()=>pick(),detail,
  play:b=>{const d=fileActions(b);if(d)return start(d.item,d.source)},
  practice:b=>{const d=fileActions(b);if(d)return practice(d.item,d.source,b)},
  resume:()=>resume(),endCurrent:()=>{if(me.current&&!playing)endOrSwitch()},devices:deviceList,
  logout:()=>{
    if(me.current)return confirmAction('本场仍在放映','退出账号前，请先回到放映选择是否保存记录。','回到放映',resume);
    confirmAction('退出登录？',supports('gallery')?'退出后仍可使用公共作品。':'退出后需要重新登录。','退出登录',async()=>{
      await api('/api/auth/logout',{});selected=null;native('forget');native('cookies');switchTab('public');await load();
    },true);
  }
};
function switchTab(key){
  tab=key;page=1;search='';
  window.scrollTo(0,0);
  home();
}
async function list(append=false){
  if(current||!$('#list'))return;
  const n=++generation,source=me.user?tab:'public';
  if(source==='public'&&!supports('gallery')){ $('#list').replaceChildren();return; }
  clearTimeout(refresh);
  try{
    if(append&&$('#next-page'))$('#next-page').disabled=true;
    const data=await api('/api/cast/list?source='+source+'&q='+encodeURIComponent(search)+'&p='+page);
    if(n!==generation||current)return;
    items=append?[...items,...data.items]:data.items;
    const brief=!me.user&&tab==='library';
    const out=(brief?items.slice(0,3):items).map(item=>tile(item,source)).join('');
    $('#list').innerHTML=out?out+(data.more&&!brief?'<button id="next-page" class="text wide" data-do="nextPage">加载更多</button>':''):empty(search?'search':'slide',search?'没有找到这份文稿':source==='public'?'暂时还没有公开作品':'从手机选择一份文稿，开始第一次放映');
    if($('#temporary'))$('#temporary').innerHTML=me.temps.length?`<h3 class="section">临时稿</h3>${me.temps.map(d=>tile(d,'temp')).join('')}`:'';
    scheduleUpdates();
  }catch(e){
    if(n!==generation)return;
    if(e.status===401)return load();
    if(append){
      page--;
      if($('#next-page'))$('#next-page').disabled=false;
      toast(e.message);scheduleUpdates();
    }else $('#list').innerHTML=empty('info',e.message,'<button data-do="retry" class="text">重试</button>');
  }
}
async function load(reopen=false){
  const n=++generation;
  try{
    const info=await api('/api/cast/me');
    if(n!==generation||current)return;
    me=info;
    if(reopen&&me.current&&!queuedShare&&me.current.id!==get('parked',''))return resume();
    page=1;
    home();
    if(queuedShare)receiveShare();
  }catch(e){
    if(n!==generation||current)return;
    if(me&&$('.home')){toast(e.message);return}
    app.innerHTML=`<div class="boot">${brand}<p>暂时无法连接到幕间</p><button class="solid" data-do="retry">重试</button></div>`;
    on(app,{retry:()=>load(true)});
  }
}

function login(after=null,method='password'){
  const code=method==='code';
  const previous=$('#identifier')?.value||'';
  modal('登录幕间',`<div class="segmented">
    <button data-do="password" aria-selected="${!code}">密码登录</button>
    <button data-do="code" aria-selected="${code}">邮箱验证码</button></div>
    <form class="stack" id="login">
    <label>${code?'邮箱':'用户名或邮箱'}<input id="identifier" type="${code?'email':'text'}" autocomplete="username" value="${esc(code&&!previous.includes('@')?'':previous)}" maxlength="254" autocapitalize="off" placeholder="${code?'name@example.com':'请输入用户名或邮箱'}" required></label>
    ${code?`<label>邮箱验证码<div class="row"><input id="pass" type="text" autocomplete="one-time-code" inputmode="numeric" maxlength="6" pattern="[0-9]{6}" placeholder="6 位数字" required><button type="button" class="soft" data-do="send">获取验证码</button></div></label>`:
      `<label>密码<div class="reveal"><input id="pass" type="password" autocomplete="current-password" placeholder="输入密码" maxlength="200" required><button type="button" class="square" data-do="toggle" aria-label="显示或隐藏密码">${icon('eye')}</button></div></label>`}
    <div class="error" role="alert" id="feedback"></div><button class="solid" type="submit">登录 ${icon('arrow',18)}</button>
    <div class="between">${supports('registration')?'<a href="/register">创建账号</a>':''}${supports('mail')?'<a href="/forgot-password">忘记密码</a>':''}</div></form>`,{
    code:()=>login(after,'code'),password:()=>login(after),
    toggle:b=>{const v=$('#pass');v.type=v.type==='password'?'text':'password';b.innerHTML=icon(v.type==='password'?'eye':'hide')},
    send:async b=>{
      const field=$('#identifier');
      if(!field.reportValidity())return;
      b.disabled=true;
      try{
        const r=await api('/api/auth/login-code/request',{email:field.value.trim()});
        toast(r.message);$('#pass')?.focus();
        let time=Number(r.retry_after)||60;b.textContent=time+' 秒';
        const timer=setInterval(()=>{
          b.textContent=--time+' 秒';
          if(!b.isConnected||time<=0){clearInterval(timer);b.textContent='重新发送';b.disabled=false}
        },1000);
      }catch(e){b.disabled=false;report(e)}
    }
  },'login');
  $('#login').onsubmit=async e=>{
    e.preventDefault();
    const submit=$('#login [type="submit"]');
    if(submit.disabled)return;
    submit.disabled=true;submit.textContent='登录中…';
    const identifier=$('#identifier').value.trim(),password=$('#pass').value;
    try{
      const result=await api('/api/auth/'+(code?'login-code':'login'),{next:'/mobile',...(code?{email:identifier,code:password}:{identifier,password})});
      native('cookies');
      if(result.redirect.startsWith('/profile/setup')){
        if(nativeUpgrade)return upgradePanel();
        return location.assign(result.redirect);
      }
      if(!after)dismiss();
      await load();
      if(after&&me?.user&&sheet.open&&submit.isConnected)after();
    }catch(error){
      if($('#feedback'))$('#feedback').textContent=error.message;
      submit.disabled=false;submit.textContent='登录';
    }
  };
}
function pick(){
  if(playing)return;
  if(native('select'))return;
  const input=document.createElement('input');
  input.type='file';input.accept='.pptx,.ppt,.pdf';
  input.multiple=true;
  input.onchange=()=>{if(input.files.length)chooseParts([...input.files])};
  input.click();
}
function chooseParts(parts){
  if(parts.length===1)return choose(parts[0]);
  const pptx=parts.find(p=>/\.pptx$/i.test(p.name)),pdf=parts.find(p=>/\.pdf$/i.test(p.name));
  if(parts.length!==2||!pptx?.size||!pdf?.size)return toast('请选择一份 PPTX 和一份 PDF');
  choose({pptx,pdf,size:pptx.size+pdf.size,name:pptx.name});
}
function addPart(file){
  const input=document.createElement('input');
  input.type='file';input.accept=/\.pptx$/i.test(file.name)?'.pdf':'.pptx';
  input.onchange=()=>{if(input.files.length)chooseParts([file,input.files[0]])};
  input.click();
}
function choose(file){
  if(!file||!me)return;
  if(!/\.(pptx?|pdf)$/i.test(file.name))return toast('请选择 PPTX、PPT 或 PDF 文件');
  if(!file.size||file.size>me.max)return toast('文件为空或超出 '+prettySize(me.max)+' 上限');
  selected=file;
  const enough=!me.user||me.user.quota-me.user.used>=file.size;
  const pair=file.pdf ? '<p class="sub wrap">PDF 画面 · '+esc(file.pdf.name)+'<br>PPTX 讲稿 · 请确认两个文件页序相同。仅放映静态画面。</p><button class="soft wide" data-do="single">仅使用 PPTX</button>'
    : !file.native&&/\.(pptx|pdf)$/i.test(file.name) ? '<button class="soft wide" data-do="pair">＋ 添加'+(/\.pdf$/i.test(file.name)?' PPTX 讲稿':' PDF 画面')+' · 双文件放映</button><p class="sub">PDF 保留公式和排版，PPTX 提供讲稿。</p>' : '';
  modal('如何使用这份文件？',`<div class="import-name">${icon('slide',28)}<span><b>${esc(file.name)}</b><small>${prettySize(file.size)} · 需上传到幕间转换</small></span></div>
    ${pair}<div class="stack"><button class="choice" data-do="temp">${icon('pauseClock',24)}<span><b>临时练习或放映</b><small>不占个人库，不保存记录，闲置或放映结束后清理</small></span>${icon('right',18)}</button>
    <button class="choice" data-do="library" ${enough?'':'disabled'}>${icon('files',24)}<span><b>存入个人库</b><small>${enough?'保留文稿，结束时可保存逐页用时与批注':'个人容量不足，清理后可用'}</small></span>${icon('right',18)}</button></div>
    <p class="sub privacy">${icon('shield',17)} ${me.user?'现在尚未上传。关闭不会发送文件。':'登录后才会上传，每次选稿都需重新确认。'}</p>`,
    {pair:()=>addPart(file),single:()=>choose(file.pptx),temp:()=>beginUpload('temp'),library:()=>beginUpload('library')});
}
function beginUpload(source){
  if(!me.user){const file=selected;return login(()=>choose(file))}
  if(upload||!selected)return;
  const file=selected,op=upload={source,file,key:id()};
  modal('正在准备文稿',`<h3 class="wrap">${esc(file.name)}</h3><div class="between transfer"><span id="phase">等待上传</span><b id="pct">0%</b></div>
    <progress id="progress" max="100" value="0"></progress><p class="sub">${source==='temp'?'临时稿 · 转换完成后可选择练习或放映':'存入个人库 · 入库后可保留文稿'}<br>上传期间请保持控制器在前台。</p>
    <button data-do="cancel" class="soft wide">取消</button>`,{cancel:abortUpload,dismiss:abortUpload},'preparing');
  if(file.native){
    if(!native('upload',{mode:source,key:op.key,file:file.key}))failedUpload('请重新选择文件');
    return;
  }
  const xhr=op.xhr=new XMLHttpRequest();
  xhr.upload.onprogress=e=>updateUpload(Math.floor(e.loaded/file.size*100));
  xhr.onerror=()=>{if(upload===op)failedUpload('上传中断，请检查网络后重试')};
  xhr.onload=()=>{
    let data={};try{data=JSON.parse(xhr.responseText)}catch{}
    if(upload!==op){if(data.id&&source==='temp')api('/api/cast/temp/'+data.id,null,'DELETE').catch(()=>{});return}
    if(xhr.status===200&&data.id)watchUpload(data.id);
    else failedUpload(typeof data.detail==='string'?data.detail:'未能上传，请重试');
  };
  const path=source==='temp'?'/api/cast/temp':'/api/decks';
  const query=new URLSearchParams({filename:file.name,size:String(file.size)});
  if(file.pdf)query.set('pdf_size',String(file.pdf.size));
  xhr.open('POST',path+(file.pdf?'/paired':'')+'?'+query);
  xhr.send(file.pdf?new Blob([file.pptx,file.pdf],{type:'application/octet-stream'}):file);
}
function updateUpload(pct){
  if(!upload||!$('#phase'))return;
  $('#phase').textContent=pct===100?'正在校验文件':'正在上传';
  $('#pct').textContent=pct+'%';$('#progress').value=pct;
}
async function watchUpload(ident){
  const op=upload;
  if(!op)return;
  op.ident=ident;
  if($('#progress')){
    $('#progress').removeAttribute('value');$('#pct').textContent='';
    $('#phase').textContent='等待转换';
    if(op.source==='library')$('[data-do=cancel]',sheet).textContent='回到文件库，后台转换';
  }
  try{
    const data=await api('/api/cast/progress/'+ident);
    if(upload!==op)return;
    if(data.status==='ready'){
      upload=null;selected=null;native('forget');dismiss();
      await load();
      if(!current&&!sheet.open)showDetail({...data,id:ident,title:data.title||op.file.name},op.source);
      return;
    }
    if(data.status==='failed')return failedUpload(data.error||'转换失败');
    $('#phase').textContent=statusText[data.status];
    op.timer=setTimeout(()=>watchUpload(ident),1500);
  }catch(e){
    if(upload!==op)return;
    if(e.status===410||e.status===401||e.status===404)failedUpload(e.message);
    else {
      $('#phase').textContent='连接中断，正在重试';
      op.timer=setTimeout(()=>watchUpload(ident),3500);
    }
  }
}
function failedUpload(reason){
  const op=upload;if(!op)return;
  upload=null;
  if(op.ident&&op.source==='temp')api('/api/cast/temp/'+op.ident,null,'DELETE').catch(()=>{});
  modal('暂时无法放映',`<p class="error">${esc(reason)}</p><button data-do="select" class="solid wide">${op.ident&&op.source==='library'?'查看个人库':'重新选择用途'}</button>`,
    {select:()=>op.ident&&op.source==='library'?(dismiss(),load()):choose(op.file)});
}
function abortUpload(){
  const op=upload;if(!op)return;
  upload=null;clearTimeout(op.timer);op.xhr?.abort();
  native('cancel',{key:op.key});
  dismiss();
  if(op.ident&&op.source==='temp')api('/api/cast/temp/'+op.ident,null,'DELETE').catch(report).finally(()=>load());
  else load();
}
sheet.addEventListener('close',()=>{
  if(sheet.open)return;
  if(upload)abortUpload();
  if(selected){selected=null;native('forget')}
});
async function practice(item,source,b){
  if(playing||current||upload)return;
  playing=true;
  b.disabled=true;
  b.setAttribute('aria-busy','true');
  const panel=$('.home');
  if(panel)panel.inert=true;
  try{
    const {openPractice}=await import($('#practice-view').dataset.src);
    if(!b.isConnected)return;
    current=await openPractice(source,item.id,{
      nativeApp,native,haptic,volume:prefs.volume,left:prefs.left,dark:prefs.dark,
      cancelled:()=>!b.isConnected,error:reason=>{toast(reason);load()},
      beforeOpen:()=>{clearTimeout(refresh);clearTimeout(lookup);dismiss()},
      close:archive=>{
        current=null;
        if(archive)toast('练习已保存，可在「放映记录」里回看');
        if(queuedShare)receiveShare();
        else scheduleUpdates();
      }
    });
  }finally{
    playing=false;
    if(panel)panel.inert=false;
    b.disabled=false;
    b.removeAttribute('aria-busy');
    if(queuedShare&&!current&&!sheet.open)receiveShare();
  }
}
function start(item,source){
  if(playing||current)return;
  if(sameFile(item,source))return resume();
  if(me.current)return endOrSwitch(item,source);
  return launch(item,source);
}
async function launch(item,source,replace=null,save=false){
  if(playing||current)return;
  playing=true;
  const homePanel=$('.home');
  const play=sheet.open?$('[data-do=play]',sheet):$('.file-card[data-source="'+source+'"][data-key="'+CSS.escape(item.id)+'"] .play');
  if(homePanel)homePanel.inert=true;
  if(play){
    play.setAttribute('aria-busy','true');
    if(sheet.contains(play)){
      play.textContent='正在准备放映…';
      for(const b of $$('button',sheet))b.disabled=true;
    }
  }
  try{
    const change=replace?{replace:replace.id,paired:replace.paired,save}:{};
    const card=await api('/api/cast/start',{id:item.id,source,confirm:prefs.confirm,...change});
    if(card.doc!==item.id||card.source!==source)throw new Error('选稿已变化，请重新选择');
    me.current=card;enter();
    if(save)toast('上一场记录已保存');
  }catch(e){
    // A lost response might already have committed. Re-read ownership, but
    // never open a different show just because the server reports one.
    dismiss();
    await load();
    if(!current&&sameFile(item,source))enter();
    else if(e.status===401)login();
    else toast(e.message);
  }finally{
    playing=false;
    if(homePanel)homePanel.inert=false;
    play?.removeAttribute('aria-busy');
    if(queuedShare&&!current&&!sheet.open)receiveShare();
  }
}
function endOrSwitch(item=null,source=null){
  const previous=me.current;
  confirmEnd(previous,async save=>{
    if(playing||current)return;
    if(item)return launch(item,source,previous,save);
    playing=true;
    try{
      const info=await api('/api/cast/'+previous.id+'/control',{action:'end',paired:previous.paired,save});
      dismiss();await finished(info);
    }catch(e){
      if(e.status!==409&&e.status!==410)throw e;
      dismiss();await load();toast(e.message);
    }finally{
      playing=false;
      if(queuedShare&&!sheet.open)receiveShare();
    }
  },item?{...item,source}:null);
}
function resume(){
  if(!playing&&!current&&me.current)enter();
}
async function finished(info){
  current=null;me.current=null;set('parked','');
  await load();
  if(info.saved&&!sheet.open)modal('放映记录已保存',`<p class="sub">在回看页点某一页的用时，即可打开对应的讲稿与批注。</p>
    <div class="stack"><a href="${esc(info.archive)}" class="solid">查看本场记录 ${icon('arrow',18)}</a><button class="soft" data-do="dismiss">回到文件库</button></div>`);
  else if(!sheet.open)toast(info.cancelled?'已撤销本次连接':info.replaced?'已在另一个窗口打开':'本场已结束');
}
function enter(){
  clearTimeout(refresh);clearTimeout(lookup);generation++;dismiss();
  set('parked','');
  app.onclick=app.onchange=null;
  current=present(me,{
    home:async active=>{
      current=null;me.current=active;
      set('parked',active.id);
      await load();
    },
    finish:finished
  });
}
let queuedShare;
function receiveShare(){
  if(current||upload||!me||playing)return;
  const d=queuedShare;queuedShare=null;if(d)choose({...d,native:true});
}
window.addEventListener('mujian',e=>{
  const d=e.detail;
  if(d.type==='file'){
    queuedShare=d;
    if(current||playing)toast('返回文件库后即可选择新文稿的用途');
    else receiveShare();
  }
  if(d.type==='copied')current?.copied?.(d.link);
  if(d.type==='error')toast(d.message);
  if(d.type==='progress'&&upload?.key===d.key)updateUpload(d.pct);
  if(d.type==='failed'&&upload?.key===d.key)failedUpload(d.message);
  if(d.type==='uploaded'){
    if(upload?.key===d.key)watchUpload(d.id);
    else if(d.mode==='temp')api('/api/cast/temp/'+d.id,null,'DELETE').catch(()=>{});
  }
  if(d.type==='ready'){
    if(current)current.bindNative(true);else native('control',{active:false});
  }
  if(d.type==='back'){
    if($('#practice-wait')?.open){$('#practice-wait button').click();return}
    if(playing)return;
    if(sheet.open){if(upload)abortUpload();else dismiss()}
    else if(current)current.back().catch(report);
    else if(tab!=='library')switchTab('library');
    else native('minimize');
  }
  if(d.type==='step'&&!sheet.open&&current)current.step(d.delta);
});
document.addEventListener('visibilitychange',()=>{
  if(!document.hidden&&!current&&!sheet.open&&!upload&&!playing)load();
});
window.addEventListener('pageshow',e=>{if(e.persisted)load()});
load(true);
