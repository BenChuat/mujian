import { $, $$, id, clamp, pageSrc, button, host, toast, confirmAction, icon, modal, dismiss } from './cast-base.js';
import { hitStroke } from './player-ink.js';
import { laserOverlay } from './player-laser.js';

export const stageHTML=`<div class="stage"><div class="surface" hidden><div class="slide-image"></div><canvas class="ink"></canvas><canvas class="laser"></canvas></div>
  <div class="pending" aria-live="polite">正在准备画面…</div>
  ${host?`<div class="guide"></div><div class="guide-turn">${icon('phone',16)} 横屏可放大画布</div>`:''}</div>`;
const hints={pan:['移动','左右滑动翻页，双指缩放'],pen:['画笔','单指写画，再点画笔换色'],laser:['激光笔','按住移动，松开后渐隐'],eraser:['橡皮','划过笔迹即可擦除']};
const colors=[['#e94839','朱红'],['#ffbd27','金黄'],['#00a581','翠绿'],['#3784f8','亮蓝'],['#243335','墨黑'],['#ffffff','白色']];
export const toolsHTML=`<div class="tools">
  ${[['pan','pan','移动或翻页'],['pen','pen','画笔'],['laser','laser','激光笔'],['eraser','eraser','橡皮'],['zoom','zoom','放大或还原'],['undo','undo','撤销'],['trash','trash','清空本页']].map(t=>button(...t)).join('')}
</div>`;

const dist=(a,b)=>Math.hypot(a[0]-b[0],a[1]-b[1]), mid=(a,b)=>[(a[0]+b[0])/2,(a[1]+b[1])/2];
const normal=v=>clamp(v,0,1), round=v=>Math.round(v*1e5)/1e5;
export class Board {
  constructor(root,room,callbacks){
    this.root=root;
    this.room=room;
    this.cb=callbacks;
    this.stage=$('.stage',root);
    this.surface=$('.surface',root);
    this.image=$('.slide-image',root);
    this.canvas=$('.ink',root);
    this.status=$('.pending',root);
    this.view={cx:.5,cy:.5,zoom:1};
    this.points=new Map();
    this.drafts=new Map();
    this.images=new Map();
    this.lines=[];
    this.color='#e94839';
    this.pen=$('[data-do=pen]',root);
    this.pen.style.setProperty('--swatch',this.color);
    this.tool='pan';
    this.page=-1;
    this.laser=laserOverlay($('.laser',root),()=>this.view);
    this.resize=new ResizeObserver(()=>this.layout());
    this.resize.observe(this.stage);
    for(const name of ['pointerdown','pointermove','pointerup','pointercancel','lostpointercapture'])
      this.surface.addEventListener(name,e=>this.pointer(e));
    this.surface.oncontextmenu=e=>e.preventDefault();
    this.surface.onwheel=e=>{
      if(!this.ready()||!(e.ctrlKey||this.view.zoom>1||e.shiftKey))return;
      e.preventDefault();
      const p=this.local(e);
      this.scale(this.view.zoom*(e.deltaY>0?.87:1.15),p);
    };
    $('.tools',root).addEventListener('click',e=>{
      const key=e.target.closest('button')?.dataset.do;
      if(!key)return;
      if(key==='pen'&&this.tool==='pen')this.palette();
      else if(['pan','pen','laser','eraser'].includes(key))this.choose(key);
      else if(!this.ready())toast('请等待屏幕就绪');
      else if(key==='zoom')this.scale(this.view.zoom>1?1:2);
      else if(key==='undo')this.cb.send({type:'undo',id:id(),page:this.page});
      else if(key==='trash'){
        const page=this.page;
        confirmAction('清空本页批注？','这会同时清除手机和放映屏上的这一页笔迹。','清空',()=>{
          if(page===this.page)this.cb.send({type:'clear',id:id(),page});
        },true);
      }
    });
    this.choose('pan',false);
  }
  choose(key,hint=true){
    this.cancel();
    this.tool=key;
    this.surface.dataset.tool=key;
    for(const b of $$('.tools button',this.root)){
      if(['pan','pen','laser','eraser'].includes(b.dataset.do))b.setAttribute('aria-pressed',String(b.dataset.do===key));
    }
    const [name,tip]=hints[key];
    if(host)$('.guide',this.stage).innerHTML=`${icon(key,17)}<b>${name}</b> · ${tip}`;
    if(hint&&!this.stage.classList.contains('roomy'))toast(!host&&key==='pan'?'点击翻页，按住 Ctrl 滚动缩放':!host&&key==='pen'?'按住写画，再点画笔换色':tip);
  }
  palette(){
    modal('画笔颜色',`<div class="pen-colors">${colors.map(([code,label])=>`<button data-do="color" data-value="${code}" style="--swatch:${code}" aria-pressed="${code===this.color}" aria-label="${label}"></button>`).join('')}</div>`,
      {color:b=>{this.color=b.dataset.value;this.pen.style.setProperty('--swatch',this.color);dismiss()}});
  }
  ready(){return !this.surface.hidden&&this.cb.ready()&&this.image.firstChild}
  layout(){
    if(!this.meta||this.surface.hidden)return;
    const w=this.stage.clientWidth,h=this.stage.clientHeight;
    if(!w||!h)return;
    const scale=Math.min(w/this.meta.width,h/this.meta.height);
    if(host){
      const gap=(h-this.meta.height*scale)/2;
      this.stage.style.setProperty('--gap',gap+'px');
      this.stage.classList.toggle('roomy',gap>=55&&w>=250&&w<h);
    }
    this.surface.style.width=Math.round(this.meta.width*scale)+'px';
    this.surface.style.height=Math.round(this.meta.height*scale)+'px';
    this.paint();
  }
  paint(){
    const {zoom,cx,cy}=this.view;
    this.image.style.transform=`translate(${(.5-cx*zoom)*100}%,${(.5-cy*zoom)*100}%) scale(${zoom})`;
    const z=$('[data-do="zoom"]',this.root);
    z.classList.toggle('active',zoom>1);
    z.title=zoom>1?'还原画面':'放大两倍';
    z.setAttribute('aria-label',z.title);
    const w=this.canvas.clientWidth,h=this.canvas.clientHeight;
    if(!w||!h)return;
    const ratio=Math.min(devicePixelRatio||1,2.5,2560/Math.max(w,h));
    const W=Math.round(w*ratio), H=Math.round(h*ratio), ctx=this.canvas.getContext('2d');
    if(this.canvas.width!==W)this.canvas.width=W;
    if(this.canvas.height!==H)this.canvas.height=H;
    ctx.resetTransform();
    ctx.clearRect(0,0,W,H);
    ctx.lineCap=ctx.lineJoin='round';
    for(const line of [...this.lines,...this.drafts.values()]){
      if(this.eraser?.has(line.id)||!line.points.length)continue;
      const x=p=>((p[0]-cx)*zoom+.5)*W, y=p=>((p[1]-cy)*zoom+.5)*H;
      const pts=line.points,first=pts[0],last=pts[pts.length-1];
      ctx.strokeStyle=line.color;ctx.lineWidth=Math.max(2,line.width*W*zoom);
      ctx.beginPath();ctx.moveTo(x(first),y(first));
      if(pts.length===1)ctx.lineTo(x(first)+.01,y(first)+.01);
      for(let i=1;i<pts.length-1;i++){
        const m=mid(pts[i],pts[i+1]);
        ctx.quadraticCurveTo(x(pts[i]),y(pts[i]),x(m),y(m));
      }
      ctx.lineTo(x(last),y(last));ctx.stroke();
    }
  }
  fetchImage(index){
    let image=this.images.get(index);
    if(!image){
      image=new Image();
      image.alt='第 '+(index+1)+' 页';image.draggable=false;
      image.src=pageSrc(this.room,index);
      this.images.set(index,image);
    }
    return image;
  }
  async draw(index,pages,seq){
    if(!pages?.[index])return;
    const serial=this.serial=Symbol();
    this.cancel();
    this.page=index;
    this.meta=pages[index];
    this.lines=[];
    this.drafts.clear();this.laser.clear();
    this.status.hidden=false;
    this.status.textContent='加载中…';
    this.surface.hidden=true;
    const image=this.fetchImage(index);
    try{
      await image.decode();
      if(this.serial!==serial)return;
      this.image.replaceChildren(image);
      this.surface.hidden=false;
      this.status.hidden=true;
      this.layout();
      for(const key of this.images.keys())if(Math.abs(key-index)>1)this.images.delete(key);
      if(index+1<pages.length)this.fetchImage(index+1);
      requestAnimationFrame(()=>requestAnimationFrame(()=>{
        if(this.serial===serial&&!document.hidden)this.cb.painted(index,seq);
      }));
    }catch{
      if(this.serial!==serial)return;
      this.images.delete(index);
      this.status.innerHTML='<button class="soft">画面加载失败 · 点此重试</button>';
      this.status.firstChild.onclick=()=>{this.page=-1;this.cb.send({type:'sync'})};
      this.cb.failed();
    }
  }
  frame(f,pages){
    if(f.page!==this.page)this.draw(f.page,pages,f.seq);
    if(!this.pinch&&!this.pan&&!this.viewFrame)this.view={zoom:f.zoom,cx:f.cx,cy:f.cy};
    if(f.lines){
      this.lines=f.lines;
      for(const item of f.lines)this.drafts.delete(item.id);
      this.eraser=null;
    }
    this.paint();
  }
  packet(m){
    if(m.page!==this.page||document.hidden)return;
    if(m.type==='laser')this.laser.append(m.gesture,m.points,m.released);
    if(m.type==='draft'){
      let d=this.drafts.get(m.stroke_id);
      if(!d){
        if(this.drafts.size>=12)this.drafts.delete(this.drafts.keys().next().value);
        this.drafts.set(m.stroke_id,d={...m.stroke,points:[]});
      }
      if(d.points.length<8192)d.points.push(...m.stroke.points);
      this.expire(d);
      this.paint();
    }
    if(m.type==='cancel'){this.drafts.delete(m.stroke_id);this.paint()}
  }
  expire(d){
    clearTimeout(d.timer);
    d.timer=setTimeout(()=>{if(this.drafts.delete(d.id))this.paint()},6000);
  }
  local(e){
    const r=this.surface.getBoundingClientRect();
    return [normal((e.clientX-r.left)/r.width),normal((e.clientY-r.top)/r.height)];
  }
  coord(p,v=this.view){return [round(normal((p[0]-.5)/v.zoom+v.cx)),round(normal((p[1]-.5)/v.zoom+v.cy))]}
  scale(z,anchor=[.5,.5],start=anchor,base=this.view){
    const zoom=clamp(z,1,8), edge=.5/zoom, origin=this.coord(start,base);
    const center=i=>clamp(origin[i]-(anchor[i]-.5)/zoom,edge,1-edge);
    this.view={zoom,cx:center(0),cy:center(1)};
    this.paint();
    if(!this.viewFrame)this.viewFrame=requestAnimationFrame(()=>{
      this.viewFrame=null;
      this.cb.send({type:'view',id:id(),...this.view});
    });
  }
  start(p){
    this.begin=p;
    this.base=this.view;
    const at=this.coord(p);
    this.last=at;
    if(this.tool==='pen'||this.tool==='laser'){
      const d=this.current={id:id(),color:this.color,width:.0045,points:[at]};
      this.queue=[at];
      if(this.tool==='pen'){this.drafts.set(d.id,d);this.paint()}
      else {
        this.laser.append(d.id,[at]);
        this.held=setInterval(()=>{if(this.current){this.queue.push(this.last);this.flush(false)}},330);
      }
      this.flush(false);
    }else if(this.tool==='eraser'){
      this.eraser=new Set();this.erase(at);
    }else this.pan=true;
  }
  erase(at){
    for(const line of this.lines){
      if(hitStroke(line,this.last,at,this.surface.clientWidth*this.view.zoom,this.surface.clientHeight*this.view.zoom,13))this.eraser.add(line.id);
    }
    this.paint();
  }
  move(p){
    const at=this.coord(p),d=this.current;
    if(this.pan){
      if(this.base.zoom>1)this.scale(this.base.zoom,p,this.begin,this.base);
    }else if(d){
      if(dist(this.last,at)<.0003||d.points.length>=8192)return;
      if(this.tool==='laser')this.laser.append(d.id,[at]);
      else {d.points.push(at);this.paint()}
      this.queue.push(at);
      if(this.queue.length>=16)this.flush(false);
      else if(!this.raf)this.raf=requestAnimationFrame(()=>this.flush(false));
    }else if(this.eraser)this.erase(at);
    this.last=at;
  }
  flush(released){
    cancelAnimationFrame(this.raf);this.raf=null;
    const d=this.current;
    if(!d)return;
    if(this.tool==='laser'){
      const packet=this.queue.splice(0);
      if(!packet.length)packet.push(this.last);
      this.laser.append(d.id,[this.last],released);
      this.cb.send({type:'laser',gesture:d.id,packet:id(),points:packet,page:this.page,released});
    }else if(!released&&this.queue.length){
      this.cb.send({type:'draft',stroke_id:d.id,points:this.queue.splice(0),color:d.color,width:d.width,page:this.page});
    }
  }
  finish(p,mouse){
    const d=this.current;
    if(d){
      this.flush(true);
      if(this.tool==='pen'){
        this.cb.send({type:'ink',id:id(),page:this.page,stroke:d});
        this.expire(d);
      }
    }else if(this.eraser?.size){
      this.cb.send({type:'erase',id:id(),page:this.page,ids:[...this.eraser]});
    }else if(this.pan&&this.view.zoom===1){
      const dx=p[0]-this.begin[0],dy=p[1]-this.begin[1];
      if(Math.abs(dx)>.09&&Math.abs(dx)>Math.abs(dy))this.cb.step(dx<0?1:-1);
      else if(!host&&mouse&&Math.abs(dx)+Math.abs(dy)<.02)this.cb.step(1);
    }
    this.current=this.pan=this.eraser=null;
    clearInterval(this.held);
  }
  pointer(e){
    if(e.type==='pointerdown'){
      if(e.button!==0||!this.ready()||this.points.size>=2)return;
      e.preventDefault();
      this.surface.setPointerCapture(e.pointerId);
      const p=this.local(e);
      this.points.set(e.pointerId,p);
      if(this.points.size===2){
        this.cancel(true);
        const [a,b]=this.points.values();
        this.pinch={v:this.view,mid:mid(a,b),distance:Math.max(.001,dist(a,b))};
      }else if(!this.pinch)this.start(p);
    }else if(this.points.has(e.pointerId)){
      const p=this.local(e);
      if(e.type==='pointermove'){
        this.points.set(e.pointerId,p);
        if(this.pinch){
          if(this.points.size===2){
            const [a,b]=this.points.values(),s=this.pinch;
            this.scale(s.v.zoom*dist(a,b)/s.distance,mid(a,b),s.mid,s.v);
          }
        }else this.move(p);
      }else{
        this.points.delete(e.pointerId);
        if(this.pinch){if(!this.points.size)this.pinch=null}
        else if(e.type==='pointerup'){this.move(p);this.finish(p,e.pointerType==='mouse')}
        else this.cancel();
      }
    }
  }
  cancel(keep=false){
    if(this.current){
      if(this.tool==='laser')this.flush(true);
      else {
        this.drafts.delete(this.current.id);
        this.cb.send({type:'cancel',page:this.page,stroke_id:this.current.id});
      }
    }
    clearInterval(this.held);
    cancelAnimationFrame(this.raf);cancelAnimationFrame(this.viewFrame);
    this.raf=this.viewFrame=null;
    this.current=this.pan=this.eraser=this.pinch=null;
    if(!keep)this.points.clear();
    this.paint();
  }
  blank(){
    this.serial=null;
    this.cancel();
    this.images.clear();this.image.replaceChildren();
    this.drafts.clear();this.lines=[];
    this.laser.clear();
    this.surface.hidden=true;this.status.hidden=true;this.page=-1;
  }
  destroy(){this.blank();this.resize.disconnect()}
}
