import { $,id,host,toast,socketURL,modal,dismiss,haptic } from './cast-base.js';
import { Board } from './cast-board.js';

// No replay queue: page changes are fenced by the sequence of the last slide
// drawn on the screen. Only a fresh snapshot re-enables inputs after recovery.
export class Room {
  constructor(root,room,cb){
    this.root=root; this.id=room; this.cb=cb;
    this.pages=[]; this.seq=-1; this.page=-1;
    this.delay=450;this.last=Date.now();this.frame=null;
    this.board=new Board(root,room,{
      ready:()=>this.ready(),send:m=>this.send(m),step:d=>this.go(this.page+d),
      painted:(page,seq)=>this.painted(page,seq),failed:()=>this.send({type:'failed'})
    });
    this.abort=new AbortController();
    const signal=this.abort.signal;
    this.health=setInterval(()=>this.monitor(),1000);
    document.addEventListener('visibilitychange',()=>{
      if(document.hidden){
        this.board.cancel();this.board.laser.clear();
        if(!host)this.send({type:'away'});
      }else{
        if(!this.online||Date.now()-this.last>10000)this.connect();
        else{this.send({type:'sync'});this.ping()}
      }
    },{signal});
    window.addEventListener('online',()=>this.connect(),{signal});
    window.addEventListener('offline',()=>{this.ws?.close();this.disconnected()},{signal});
    window.addEventListener('pagehide',()=>{
      this.suspended=true;clearTimeout(this.retry);this.ws?.close();this.disconnected();
      if(!host){this.board.blank();this.cb.cover('stale')}
    },{signal});
    window.addEventListener('pageshow',e=>{if(e.persisted){this.suspended=false;this.connect()}},{signal});
    this.connect();
  }
  connect(){
    if(this.dead||this.suspended)return;
    clearTimeout(this.retry);
    const old=this.ws;
    this.online=false;this.awaiting=null;this.waitingPong=false;this.nextPing=0;
    this.ws=new WebSocket(socketURL('/ws/cast/'+this.id+'/'+(host?'host':'screen')));
    const socket=this.ws;
    old?.close();
    // An accepted socket is not proof that the screen is still authorised.
    const timeout=setTimeout(()=>socket.close(),8500);
    socket.onclose=e=>{
      clearTimeout(timeout);
      if(this.ws!==socket||this.dead||this.suspended)return;
      if(e.code===4003||e.code===4002||e.code===4001){
        this.stop();this.cb.exit({replaced:e.code===4002});return;
      }
      this.disconnected();
      this.retry=setTimeout(()=>this.connect(),this.delay+Math.random()*200);
      this.delay=Math.min(4500,this.delay*1.7);
    };
    socket.onmessage=e=>{
      if(socket!==this.ws||this.dead||this.suspended)return;
      const m=JSON.parse(e.data);
      this.last=Date.now();this.delay=450;
      if(m.type==='exit'){this.stop();this.cb.exit(m);return}
      if(m.type==='trusted'){this.cb.trusted?.();return}
      if(m.type==='echo'||m.type==='pong'){
        if(m.id!==this.pingKey)return;
        const ms=Math.round(performance.now()-this.sent);
        if(m.type==='pong'){this.nas=ms;this.waitingPong=false}
        else this.remote=ms;
        this.meter();return;
      }
      if(m.type==='ping'){this.send({type:'echo',id:m.id});return}
      if(m.type==='error'){
        this.awaiting=null;
        this.board.cancel();
        this.board.drafts.clear();
        this.send({type:'sync'});
        this.cb.error?.(m.detail);toast(m.detail);return;
      }
      if(['frame','waiting','black'].includes(m.type)){
        clearTimeout(timeout);
        this.online=true;
        this.seq=m.seq;
        if(!this.nextPing)this.ping();
      }
      if(m.type==='status'){this.updateCard(m.card);return}
      if(m.type==='waiting'||m.type==='black'){
        this.board.blank();this.frame=null;this.page=-1;
        this.cb.cover(m.type);return;
      }
      if(m.type!=='frame'){this.board.packet(m);return}
      if(!host){
        if(m.pages&&document.hidden)this.send({type:'away'});
        this.cb.cover(null);
      }
      if(m.pages)this.pages=m.pages;
      if(m.pages||m.ack===this.awaiting||m.seq!==this.frame?.seq)this.awaiting=null;
      if(m.card)this.updateCard(m.card);
      const repaint=this.board.page===m.page&&m.pages;
      this.frame=m;this.page=m.page;
      this.board.frame(m,this.pages);
      this.cb.draw(m);
      if(this.missed!=null){
        if(this.missed!==m.page)toast('连接已恢复，当前为第 '+(m.page+1)+' 页');
        this.missed=null;
      }
      if(repaint&&!this.board.surface.hidden)requestAnimationFrame(()=>requestAnimationFrame(()=>this.painted(m.page,m.seq)));
    };
  }
  updateCard(card){
    const first=!this.card?.connected||this.card.painted==null;
    this.card=card;
    if(card.painted!=null&&card.painted!==this.ackPage){
      if(!document.hidden)haptic();
      this.ackPage=card.painted;
    }else if(first&&card.painted==null)this.ackPage=null;
    this.cb.status?.(card);
  }
  ready(){
    return this.online&&this.frame&&!this.awaiting&&(!host||this.card?.black||
      (this.card?.connected&&this.card.painted===this.page&&!this.card.pending));
  }
  go(page){
    if(!this.ready()){
      if(!this.awaiting)toast(this.online?'等待屏幕显示当前页':'正在重连，请稍候');
      return;
    }
    if(page===this.page)return;
    if(page<0||page>=this.pages.length){toast(page<0?'已经是第一页':'已经是最后一页');return}
    const key=id();
    if(this.send({type:'navigate',id:key,to:page})){
      this.awaiting=key;
      // A command ACK is independent of image decoding. If none arrives,
      // obtain authoritative state promptly without issuing another step.
      const deadline=Math.min(4200,Math.max(1500,(this.nas||120)*4));
      setTimeout(()=>{
        if(this.dead||this.suspended||this.awaiting!==key)return;
        this.missed=page;
        this.disconnected();this.connect();
      },deadline);
    }
  }
  painted(page,seq){
    if(host||seq!==this.seq||page!==this.page||document.hidden)return;
    this.send({type:'paint',page});
  }
  send(m){
    if(this.dead||!this.online||this.ws?.readyState!==1)return false;
    if(this.ws.bufferedAmount>96000&&['laser','view','draft'].includes(m.type))return false;
    this.ws.send(JSON.stringify({seq:this.seq,...m}));
    return true;
  }
  disconnected(){
    this.online=false;this.nextPing=0;this.awaiting=null;
    this.remote=this.nas=null;
    this.board.cancel();this.board.laser.clear();
    this.meter();this.cb.offline?.();
  }
  monitor(){
    if(this.dead||this.suspended)return;
    const age=Date.now()-this.last;
    if(age>30000&&!host){this.board.blank();this.cb.cover('stale')}
    // After a Wi-Fi / cellular handoff, incoming traffic from the other
    // participant can continue on a socket whose outbound path has died.
    // Only the NAS can acknowledge this socket's own ping. Do not replay
    // a gesture sent on the old path.
    if(this.online&&(age>12500||(!document.hidden&&this.waitingPong&&performance.now()-this.sent>5000))){
      this.disconnected();this.connect();return;
    }
    if(this.online&&!this.waitingPong&&Date.now()>this.nextPing)this.ping();
    if(this.online&&this.sent&&performance.now()-this.sent>2600&&this.remote==null)this.meter();
    this.cb.tick?.();
  }
  ping(){
    this.pingKey=id();this.sent=performance.now();
    this.nextPing=Date.now()+4000;
    this.remote=null;
    this.waitingPong=this.send({type:'ping',id:this.pingKey});
  }
  meter(){
    const el=$('[data-meter]',this.root);if(!el)return;
    const value=this.remote??this.nas;
    if(this.remote!=null||!host||!this.card?.connected){
      if(value>=250){this.alarm=true;this.low=0}
      else if(value!=null&&value<180&&this.measured!==this.pingKey){this.low=(this.low||0)+1;if(this.low>=2)this.alarm=false}
      else if(value>=180)this.low=0;
      this.measured=this.pingKey;
    }
    el.classList.toggle('alarm',!this.online||!!this.alarm);
    $('span',el).textContent=!this.online?'重连中':value==null?'测量中':(this.remote==null?'NAS ':'')+value+' ms';
    el.title='手机与屏幕往返 '+(this.remote??'—')+' ms · 到 NAS '+(this.nas??'—')+' ms';
  }
  diagnostics(){
    modal('连接状态',`<div class="metric"><span>到 NAS 往返</span><b>${this.nas??'—'} ms</b></div><div class="metric"><span>手机与屏幕往返</span><b>${this.remote??'—'} ms</b></div>
      <p class="sub">每 4 秒测量一次。达到 250 ms 会提示延迟偏高，连续两次低于 180 ms 恢复。翻页后以屏幕实际显示的页码为准。</p>`);
  }
  stop(){
    if(this.dead)return;
    this.dead=true;
    this.abort.abort();clearTimeout(this.retry);clearInterval(this.health);this.ws?.close();
    this.board.destroy();dismiss();
  }
}
