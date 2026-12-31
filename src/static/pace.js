import {formatDuration} from './rehearsal.js';

const sum = values => values.reduce((total,v) => total + (v || 0), 0);
const clock = ms => formatDuration(Math.ceil(Math.abs(ms)/1000)*1000);
const cueTime = ms => ms<0 ? (ms>-1000?'< 1 秒':formatDuration(-ms)) : clock(ms);
const spent = ms => ms == null ? '未讲' : ms > 0 && ms < 1000 ? '不足 1 秒' : formatDuration(ms);
const label = value => (value>0?'多用 ':value<0?'少用 ':'持平')+(value ? spent(Math.abs(value)) : '');
const date = row => new Date(row.created*1000).toLocaleString('zh-CN',{
  month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',second:'2-digit',hour12:false
})+' · '+(row.practice?'练习':'放映')+' · '+spent(row.total);

// Give every slide at least a second. Cumulative rounding preserves the exact
// deadline, even with very short budgets or skipped pages in a reference.
export function distribute(seconds, count, reference) {
  if (!Number.isInteger(seconds) || seconds<count || seconds>86400 || !count) return [];
  const measured = reference?.filter(t=>t>0) || [];
  const mean = measured.length ? sum(measured)/measured.length : 1;
  const weights = Array.from({length:count}, (_,i)=>reference?.[i] ?? mean);
  const total = sum(weights);
  if (!total) return distribute(seconds,count);
  let weight = 0, previous = 0;
  return weights.map(w=>{
    weight += w;
    const end = Math.round((seconds-count)*weight/total);
    const value = end-previous+1;
    previous = end;
    return value*1000;
  });
}

export function comparison(actual, reference) {
  let matched = 0, delta = 0, largest = -1;
  const differences = actual.map((ms,i) => {
    if (ms==null || reference?.[i]==null) return null;
    const diff = ms - reference[i];
    delta += diff;
    matched++;
    if (diff > 0 && (largest<0 || diff>actual[largest]-reference[largest])) largest=i;
    return diff;
  });
  return {matched,delta,largest,differences};
}

// A skipped page never creates artificial time credit. Credit for the current
// page is earned only on leaving it. A revisit uses the entire page subtotal.
export function paceStatus(targets, pages, page, extra=0, indices=null) {
  if (!targets?.[page]) return null;
  const goal = targets[page], budget = sum(targets);
  let elapsed=0, drift=0, current=0;
  targets.forEach((target,i)=>{
    const value = pages?.[indices ? indices[i] : i];
    if (value==null && i!==page) return;
    if (i===page) {
      current=(value||0)+extra;
      drift+=Math.max(0,current-target);
      elapsed+=current;
    } else {
      drift+=value-target;
      elapsed+=value;
    }
  });
  const left = goal-current, remaining = budget-elapsed;
  const state = remaining<=0 || left<=0 || drift>=5000 ? 'over' : left<=goal*.2 ? 'near' : 'ok';
  return {current,goal,budget,drift,left,remaining,state,
    pageText:(left<0?'本页超 ':'本页余 ')+cueTime(left),
    totalText:(remaining<0?'总超 ':'总余 ')+cueTime(remaining),
    trend:Math.abs(drift)<5000?'总体平稳':(drift>0?'落后 ':'提前 ')+formatDuration(Math.abs(drift))};
}

async function call(url, body) {
  const controller=new AbortController();
  const deadline=setTimeout(()=>controller.abort(),8000);
  try {
    const response = await fetch(url,{cache:'no-store',signal:controller.signal,
      ...(body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})});
    const data = await response.json().catch(()=>({}));
    if (!response.ok || !Array.isArray(data.targets))
      throw Error(typeof data.detail==='string'?data.detail:'当前服务暂时无法同步节奏计划');
    return data;
  } finally {clearTimeout(deadline)}
}
const field = (node,value) => { if (node.textContent!==value) node.textContent=value; };

export class Pace {
  constructor({count,deck,room,button,indices,refresh=()=>{},beforeEdit=()=>{},local=[]}) {
    this.count=count;
    this.indices=indices;
    this.refresh=refresh;
    this.beforeEdit=beforeEdit;
    this.path=deck ? '/api/practice/library/'+encodeURIComponent(deck)+'/pace' : '';
    this.source=this.path || (room?'/api/rooms/'+encodeURIComponent(room)+'/pace':'');
    this.targets=local;
    this.button=button;
    this.version=0;
    if (button) {
      button.hidden=false;
      button.classList.add('pace-cue');
      button.innerHTML='<span></span><span></span><span></span><i aria-hidden="true"></i>';
      button.onclick=()=>this.edit();
      this.paint();
    }
  }
  async load(){
    if(!this.source || this.localOnly || this.dialog?.open)return;
    // Foreground and transport events can arrive together after a reconnect.
    if(this.requestedAt!=null&&performance.now()-this.requestedAt<1000)return;
    this.requestedAt=performance.now();
    const version=++this.version;
    try {
      const data=await call(this.source);
      if(this.version===version && (!data.targets.length || data.targets.length===this.count)){
        this.targets=data.targets;
        this.refresh();
      }
    }catch{} // A plan never blocks playback, including on the portable host.
  }
  paint(pages={},page=0,extra=0,stationary=""){
    const el=this.button;
    if (!el) return;
    const cue=paceStatus(this.targets,pages,page,extra,this.indices);
    const status=cue?.state || 'off';
    if (el.dataset.pace!==status) el.dataset.pace=status;
    const parts=el.children;
    field(parts[0],cue?.pageText||'设置演讲节奏');
    const trend=cue?(stationary||cue.trend):'';
    field(parts[1],trend);
    field(parts[2],cue?.totalText||'');
    const fill=cue?Math.min(100,Math.floor(cue.current*100/cue.goal))+'%':'0%';
    if (parts[3].style.width!==fill) parts[3].style.width=fill;
    const title=cue?'本页目标 '+clock(cue.goal)+' · 全程 '+clock(cue.budget)+' · 点击调整':'设置总时长和逐页目标';
    if (el.title!==title) el.title=title;
    const label=cue?[cue.pageText,trend,cue.totalText,'调整演讲节奏'].join('，'):'设置演讲节奏';
    if(el.getAttribute('aria-label')!==label)el.setAttribute('aria-label',label);
  }
  async put(values) {
    if (!this.path) return {targets:values.targets||[]};
    return await call(this.path,values);
  }
  async history(current='',compare=''){
    if (!this.path) return {options:[],targets:this.targets};
    return call(this.path+'?'+new URLSearchParams({history:1,current,compare}));
  }
  close(){
    if(!this.dialog?.open)return false;
    this.dialog.close();
    return true;
  }
  edit(){
    if(this.dialog?.open)return;
    this.beforeEdit();
    const dialog=document.createElement('dialog');
    this.dialog=dialog;
    const count=this.count;
    dialog.className='pace-editor';
    if (this.button?.closest('.pr-night,[data-theme=dark],.dark') || document.body.classList.contains('dark'))
      dialog.classList.add('pace-dark');
    dialog.setAttribute('aria-label','演讲节奏');
    dialog.innerHTML='<form><header><h2>演讲节奏</h2><button type="button" data-close aria-label="关闭节奏设置">×</button></header>'+
      '<div class="pace-form"><p class="pace-hint"></p><div class="pace-total"><label>总时长 <input required type="number" inputmode="numeric" min="0" max="1440" aria-label="目标分钟"> 分</label>'+
      '<label><input required type="number" inputmode="numeric" min="0" max="59" aria-label="目标秒数"> 秒</label></div>'+
      '<div class="pace-presets"><button type="button">5 分钟</button><button type="button">10 分钟</button><button type="button">15 分钟</button><button type="button">20 分钟</button></div>'+
      '<div class="pace-source"><span>分配方式</span><select aria-label="分配方式"><option value="">各页均分</option><option value="custom" disabled>逐页自定义</option></select></div>'+
      '<details><summary>逐页调整 <small></small></summary><div class="pace-page-fields"></div></details>'+
      '<p class="pace-help">绿条表示本页用时，最后 20% 变为琥珀色。提前或落后只计算讲过的页面。</p></div>'+
      '<p class="pace-error" role="alert"></p><footer><button type="button" data-off>关闭提示</button><button type="submit">应用计划</button></footer></form>';
    const get=s=>dialog.querySelector(s);
    const [minutes,seconds]=dialog.querySelectorAll('input');
    const select=get('select'), fields=get('.pace-page-fields'), error=get('.pace-error');
    const total=()=>Number(minutes.value)*60+Number(seconds.value);
    const setTotal=n=>{minutes.value=Math.floor(n/60);seconds.value=n%60};
    const status=get('.pace-hint');
    const localHint='仅本次使用，节奏提示仅在讲稿区显示。';
    status.textContent=this.path?'同步到此版本的练习和演讲者视图，观众不可见。':localHint;
    let plan=this.targets.slice(), weights, localMode=!this.path, changed=false, saving=false;
    const inputs=[];
    function syncSummary(){
      get('summary small').textContent=plan.length?count+' 页 · 平均 '+Math.round(sum(plan)/1000/count)+' 秒':'每页至少 1 秒';
      inputs.forEach((el,i)=>{if(plan[i])el.value=plan[i]/1000});
    }
    function allocate(){
      if(select.value==='custom')select.value='';
      plan=distribute(total(),count,select.value?weights:null);
      syncSummary();
      error.textContent=plan.length?'':'总时长至少 '+count+' 秒，最长 24 小时。';
    }
    function initial(values) {
      plan=values?.length ? values.slice() : distribute(600,count);
      setTotal(sum(plan)/1000);
      select.value=values?.length?'custom':'';
      get('[data-off]').hidden=!values?.length;
      syncSummary();
    }
    initial(plan);
    get('details').ontoggle=()=>{
      if(!get('details').open || inputs.length)return;
      const group=document.createDocumentFragment();
      for(let i=0;i<count;i++){
        const row=document.createElement('label');
        const input=document.createElement('input');
        input.type='number';input.inputMode='numeric';input.min='1';input.max='86400';input.required=true;
        input.value=(plan[i]||1000)/1000;
        input.oninput=()=>{
          changed=true;select.value='custom';
          plan=inputs.map(el=>Number(el.value)*1000);
          setTotal(sum(plan)/1000);
          error.textContent=plan.every(ms=>ms>=1000)&&sum(plan)<=86400000?'':'每页至少 1 秒，合计不超过 24 小时。';
          get('summary small').textContent=count+' 页 · 合计 '+formatDuration(sum(plan));
        };
        inputs.push(input);
        row.append('第 '+(i+1)+' 页',input,'秒');
        group.append(row);
      }
      fields.append(group);
    };
    minutes.oninput=seconds.oninput=()=>{changed=true;allocate()};
    for(const b of dialog.querySelectorAll('.pace-presets button')){
      const value=parseInt(b.textContent,10)*60;
      b.disabled=value<count;
      b.onclick=()=>{changed=true;setTotal(value);allocate()};
    }
    select.onchange=async()=>{
      changed=true;
      if (!select.value)return allocate();
      const id=select.value;
      select.disabled=get('[type=submit]').disabled=true;
      try {
        const data=await this.history('',id);
        weights=data.reference.times;
        allocate();
      } catch {error.textContent='无法读取该场排练，请重新选择。';select.value='custom'}
      finally {select.disabled=get('[type=submit]').disabled=false}
    };
    if(this.path)this.history().then(data=>{
      if(!dialog.open||saving)return;
      if(!changed&&!this.localOnly)initial(data.targets);
      for(const record of data.options) select.add(new Option((data.baseline===record.id?'基准':'按比例')+' · '+date(record),record.id));
    }).catch(()=>{
      if(!dialog.open||saving)return;
      localMode=true;
      status.textContent='暂时无法同步。'+localHint;
    });
    const submit=async off=>{
      if(saving)return;
      if(!off&&(plan.length!==count||plan.some(ms=>!Number.isInteger(ms/1000)||ms<1000)||sum(plan)>86400000)){
        error.textContent='请检查每页用时，合计不超过 24 小时。';return;
      }
      saving=true;error.textContent='';
      const targets=off?[]:plan;
      get('form').inert=true;
      try {
        const data=localMode?{targets}:await this.put({targets});
        this.version++;
        this.requestedAt=null;
        this.localOnly=localMode;
        this.targets=data.targets;
        this.refresh();
        dialog.close();
      }catch(e){
        error.textContent=e.message || '同步失败，请重试';
      }finally{saving=false;get('form').inert=false}
    };
    get('form').onsubmit=e=>{e.preventDefault();submit(false)};
    get('[data-off]').onclick=()=>submit(true);
    get('[data-close]').onclick=()=>dialog.close();
    dialog.onclick=e=>{if(e.target===dialog&&!saving)dialog.close()};
    dialog.oncancel=e=>{if(saving)e.preventDefault()};
    dialog.onclose=()=>dialog.remove();
    dialog.onkeydown=e=>e.stopPropagation();
    document.body.append(dialog);
    dialog.showModal();
  }
}

function confirmBaseline(pinned) {
  const d=document.createElement('dialog');
  d.className='pace-editor pace-confirm';
  d.setAttribute('aria-labelledby','pace-confirm-title');
  d.setAttribute('aria-describedby','pace-confirm-note');
  d.innerHTML='<form method="dialog"><header><h2 id="pace-confirm-title"></h2></header>'+
    '<div class="pace-form"><p id="pace-confirm-note"></p></div>'+
    '<footer><button type="button" autofocus>返回</button><button type="submit" value="apply"></button></footer></form>';
  d.querySelector('h2').textContent=pinned?'取消本场基准':'设为排练基准';
  d.querySelector('p').textContent=pinned?'之后默认对比最近的练习，已设置的逐页计划会保留。':
    '将本场设为对比基准，并将这个版本的逐页目标替换为本次用时。未讲页按已讲页的平均用时安排。';
  d.querySelector('[type=submit]').textContent=pinned?'取消基准':'设为基准并应用';
  d.querySelector('[type=button]').onclick=()=>d.close();
  d.onclick=e=>{if(e.target===d)d.close()};
  document.body.append(d);
  return new Promise(resolve=>{
    d.onclose=()=>{d.remove();resolve(d.returnValue==='apply')};
    d.showModal();
  });
}

export async function recap({pace,box,times,current='',previous,rows,select=''}){
  const generation=String((Number(box.dataset.request)||0)+1);
  box.dataset.request=generation;
  const valid=()=>box.isConnected&&generation===box.dataset.request;
  const local=select==='last'||select==='plan';
  let data;
  try {data=await pace.history(current,local?'':select)}
  catch {
    if(!valid())return;
    data={options:[],targets:pace.targets};
    if(current || !previous && !pace.targets.length){
      for (const chip of box.parentElement.querySelectorAll(".pace-diff"))chip.remove();
      box.hidden=false;
      box.textContent='暂时无法读取对比数据，已保留本次计时。';
      return;
    }
  }
  if(!valid())return;
  const actual=times||data.current.times;
  const plan=data.targets;
  const picked=(select==='last'&&previous || select==='plan'&&plan.length || select&&select===data.reference?.id);
  const active=picked?select:(previous?'last':data.reference?.id || (plan.length?'plan':''));
  const reference=active==='last'?previous:active==='plan'?plan:data.reference?.times;
  box.replaceChildren();
  box.hidden=!(active || current && data.current.total);
  const controls=document.createElement('div');
  controls.className='pace-choose';
  box.append(controls);
  if(active) {
    const selectBox=document.createElement('select');
    selectBox.setAttribute('aria-label','选择对比记录');
    if(previous)selectBox.add(new Option('上一轮练习','last'));
    if(plan.length)selectBox.add(new Option('节奏计划 · '+clock(sum(plan)),'plan'));
    for (const other of data.options)
      selectBox.add(new Option((other.id===data.baseline?'基准 · ':'')+date(other),other.id));
    selectBox.value=active;
    selectBox.onchange=()=>{
      selectBox.disabled=true;
      recap({pace,box,times,current,previous,rows,select:selectBox.value});
    };
    const choice=document.createElement('label');
    choice.append('对比',selectBox);
    controls.append(choice);
    const {matched,delta,largest,differences}=comparison(actual,reference);
    const note=document.createElement('p');
    const same=matched===actual.length;
    note.textContent=matched ? (same?'全程':matched+' 页可比')+' · '+label(delta) : '两次没有共同计时的页面';
    if(largest>=0 && differences[largest]>=1000)note.append('　用时增加最多 · 第 '+(current?data.numbers[largest]:largest+1)+' 页');
    note.title='仅比较两次都计时的页面。';
    note.dataset.sign=String(Math.sign(delta));
    box.append(note);
    for (const [i,row] of rows(data.numbers)) {
      if (i<0 || !row)continue;
      row.querySelector('.pace-diff')?.remove();
      const chip=document.createElement('small');
      chip.className='pace-diff';
      const diff=differences[i];
      chip.dataset.sign=diff==null?'':String(Math.sign(diff));
      chip.textContent=diff==null ? (reference[i]==null?'参照未讲':'对比 '+spent(reference[i])) : label(diff);
      chip.title='本次 '+spent(actual[i])+' · 对比 '+spent(reference[i]);
      chip.setAttribute('aria-label',chip.title+' · '+chip.textContent);
      row.append(chip);
    }
  }
  if(current && data.current.total) {
    const pin=document.createElement('button');
    const pinned=data.baseline===current;
    pin.type='button';
    pin.textContent=pinned?'取消本场基准':'用本场设置节奏';
    pin.setAttribute('aria-pressed',String(pinned));
    pin.onclick=async()=>{
      if(!await confirmBaseline(pinned)||!valid())return;
      pin.disabled=true;
      try {
        const saved=await pace.put(pinned?{baseline:''}:{baseline:current,adopt:true});
        pace.targets=saved.targets;
        await recap({pace,box,times,current,previous,rows,select:active});
      } catch(e){
        pin.disabled=false;
        const error=document.createElement('p');
        error.textContent=e.message||'设置失败，请重试';
        box.append(error);
      }
    };
    controls.append(pin);
    if (pinned){
      const tag=document.createElement('strong');tag.textContent='本场为对比基准';
      controls.prepend(tag);
    }
  }
}

if(typeof document!=='undefined'){
  const box=document.querySelector('[data-pace-archive]');
  if(box){
    const pace=new Pace({deck:box.dataset.deck,count:Number(box.dataset.count)});
    recap({pace,box,current:box.dataset.paceArchive,rows:numbers=>
      Array.from(document.querySelectorAll('.timing-list tbody tr'),row=>[
        numbers.indexOf(Number(row.id.slice(1))),row.querySelector('.elapsed')
      ])});
  }
  const action=document.querySelector('[data-pace-deck]');
  if(action) {
    const pace=new Pace({count:Number(action.dataset.count),deck:action.dataset.paceDeck,
      refresh:()=>{action.textContent=pace.targets.length?'节奏 · '+clock(sum(pace.targets)):'设置节奏'}});
    action.onclick=()=>pace.edit();
    pace.load();
    window.addEventListener('focus',()=>{if(!pace.dialog?.open)pace.load()});
  }
}
