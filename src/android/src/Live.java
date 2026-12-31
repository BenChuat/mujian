package cn.benchuat.mujian;

import android.graphics.*;
import android.view.*;
import android.widget.*;
import java.util.*;
import org.json.*;
import static cn.benchuat.mujian.R.drawable.*;
import static cn.benchuat.mujian.Api.obj;
import static cn.benchuat.mujian.CastConnection.now;

/** Native pairing, notes and synchronized canvas. Only the receiving
 * computer needs a browser. The one-time capability is never navigated to. */
final class Live extends Lectern implements Stage.Link{
    private final String id;
    private final CastConnection channel;
    private JSONObject card,frame,timing;
    private long expires,serverNow,localNow;
    private long[] pageTimes;
    private boolean remote,manual,sync,exited;
    private int shown=-1,tool;
    private String pen="#E14042",pairKey;
    private TextView badge,countdown,stamp,state,blackout;
    private ImageView currentImage,nextImage;
    private LinearLayout devices;
    private final ArrayList<View> needsKey=new ArrayList<>();
    private final ArrayList<ImageView> tools=new ArrayList<>();
    Live(Controller a,JSONObject card){
        super(a);this.card=card;id=card.optString("id");
        expires=now()+card.optLong("left")*1000;channel=new CastConnection(this,id);
    }
    @Override boolean dark(){return remote&&super.dark();}
    @Override boolean awake(){return true;}
    @Override boolean volume(int delta){return remote&&super.volume(delta);}
    @Override void show(boolean first){channel.resume();main.removeCallbacks(loop);main.post(loop);}
    @Override void close(){exited=true;channel.stop();super.close();}
    @Override void background(){super.background();channel.pause();main.removeCallbacks(loop);}
    @Override void foreground(){
        channel.resume();main.removeCallbacks(loop);main.post(loop);
        if(pace!=null&&a.sheet==null)pace.load();
    }
    private final Runnable loop=new Runnable(){
        @Override public void run(){
            if(!here()||exited)return;
            channel.tick();tick();main.postDelayed(this,340);
        }
    };
    private boolean black(){return card.optBoolean("black");}
    boolean connected(){return card.optBoolean("connected");}
    private boolean paired(){return card.optBoolean("paired");}
    private boolean pending(){return card.optBoolean("pending");}
    private boolean displayed(){return connected()&&!pending()&&!card.optBoolean("away")&&card.optInt("painted",-1)==index;}
    private boolean canShow(){return slides!=null&&channel.online&&(black()||displayed());}
    @Override public boolean ready(){return remote&&canShow()&&!channel.busy()&&!saving;}
    @Override public boolean send(JSONObject packet){return channel.send(packet);}
    @Override void go(int to){
        if(!ready()){a.message(channel.online?"请等屏幕显示当前页":"正在恢复连接");return;}
        if(!valid(to)||index==to)return;
        if(channel.turn(to)){a.pulse();updateControls();}
    }
    private void status(JSONObject nextCard){
        if(nextCard==null||!id.equals(nextCard.optString("id"))||nextCard.optInt("order")<card.optInt("order"))return;
        card=nextCard;a.updateCard(card);expires=now()+card.optLong("left")*1000;
    }
    void receive(JSONObject data){
        if(exited||!here())return;
        switch(data.optString("type")){
            case "exit":exit(data);return;
            case "error":
                a.message(data.optString("detail","操作未完成"));
                if(stage!=null)stage.resetDrafts();return;
            case "status":status(data.optJSONObject("card"));break;
            case "frame":
                status(data.optJSONObject("card"));
                if(data.has("pages"))slides=data.optJSONArray("pages");
                if(slides==null||data.optInt("page")>=total()){channel.send(obj("type","sync"));return;}
                index=data.optInt("page");timing=data.optJSONObject("timing");
                serverNow=data.optLong("server_ms");localNow=now();
                if(pace==null&&total()>0){
                    pace=new Pace(this,"library".equals(card.optString("source"))?card.optString("doc"):null,total(),this::updatePace);
                    pace.load();
                }
                if(pageTimes==null||pageTimes.length!=total())pageTimes=new long[total()];
                Arrays.fill(pageTimes,-1);
                JSONObject durations=timing==null?null:timing.optJSONObject("pages");
                if(durations!=null)for(Iterator<String> it=durations.keys();it.hasNext();){
                    String key=it.next();
                    try{int p=Integer.parseInt(key);if(p>=0&&p<pageTimes.length)pageTimes[p]=durations.optLong(key,-1);}
                    catch(NumberFormatException ignored){}
                }
                if(!data.has("lines")&&frame!=null&&frame.optInt("page")==index){
                    try{data.put("lines",frame.optJSONArray("lines"));}catch(JSONException ignored){}
                }
                frame=data;break;
            default:
                if(stage!=null)stage.packet(data);
                return;
        }
        update();
    }
    void disconnected(){
        if(stage!=null)stage.resetDrafts();
        meter();tick();updateControls();
    }
    void unavailable(String message){
        if(!here())return;
        a.message(message);exit(obj());
    }
    private void update(){
        if(!here())return;
        if(remote&&(pending()||card.optString("screen").isEmpty()&&!black())){
            remote=false;manual=false;redraw();
        }else if(!remote&&!manual&&canShow()){
            if(a.sheet!=null)a.sheet.dismiss();
            remote=true;redraw();
        }else if(!remote&&!pairState().equals(pairKey))redraw();
        else if(remote)drawSlide();
        meter();tick();updateControls();
    }
    private String pairState(){
        return card.optString("link")+"/"+card.optString("screen")+"/"+connected()+"/"+pending()+"/"+
                card.optBoolean("confirm")+"/"+canShow();
    }
    private String description(){
        if(!channel.online)return "正在连接幕间";
        if(pending())return "等待手机确认";
        if(card.optString("screen").isEmpty())return "等待屏幕接入";
        if(!connected())return "等待屏幕重连";
        if(black())return "画面已隐藏";
        if(card.optBoolean("away"))return "屏幕在后台";
        if(!displayed())return "屏幕加载中";
        return "已显示第 "+(index+1)+" 页";
    }
    private String detail(){
        return description()+"\n手机到 NAS   "+(channel.nas<0?"测量中":channel.nas+" ms")+
                "\n手机到屏幕   "+(channel.remote<0?"等待回执":channel.remote+" ms");
    }
    void meter(){
        if(badge==null)return;
        int ms=channel.remote>=0?channel.remote:channel.nas;
        int color=!channel.online||channel.alarm?(dark()?0xffffa99a:RED):accent();
        badge.setTextColor(color);
        badge.setText(!channel.online?"连接中":ms<0?"测量中":(channel.remote<0?"NAS ":"")+ms+" ms");
        badge.setCompoundDrawablesRelative(icon(ic_network,color,15),null,null,null);
    }
    private void diagnostics(){
        Sheet s=new Sheet("连接状态");
        s.describe(detail());s.describe("每 4 秒测量一次往返延迟。达到 250 ms 时显示红色，连续两次低于 180 ms 后恢复。");
        s.apply("知道了",ic_check,()->{});s.show();
    }
    private long clockMs(int page){
        if(timing==null)return 0;
        JSONObject pages=timing.optJSONObject("pages");long value=0;
        if(pages!=null){
            if(page>=0)value=pages.optLong(String.valueOf(page));
            else for(Iterator<String> i=pages.keys();i.hasNext();)value+=pages.optLong(i.next());
        }
        if((page<0||page==index)&&!timing.isNull("since"))
            value+=Math.max(0,serverNow+(now()-localNow)-timing.optLong("since"));
        return value;
    }
    @Override String elapsed(int i){return timing==null?"":"本页 "+time(clockMs(i));}
    @Override void pacePanel(LinearLayout parent){
        if(pace!=null)pace.attach(parent,this::haltScroll);
    }
    private void updatePace(){
        if(pace!=null&&remote&&!sync&&pageTimes!=null)
            pace.paint(pageTimes,index,timing==null||timing.isNull("since")?0:
                    Math.max(0,serverNow+(now()-localNow)-timing.optLong("since")),
                    timing==null?"待计时":timing.isNull("since")?"已暂停":"");
    }
    private void tick(){
        if(remote){
            updatePace();
            if(stamp!=null)stamp.setText(timing==null?"计时":time(clockMs(-1)));
            if(perPage!=null){perPage.setText(elapsed(index));perPage.setVisibility(timing==null?View.GONE:View.VISIBLE);}
            if(blackout!=null)blackout.setText(black()?"恢复":"隐藏");
        }else if(countdown!=null){
            long left=Math.max(0,expires-now());
            boolean valid=left>0&&channel.online;
            countdown.setText(left>0?"剩余 "+time(left+999)+"  ·  仅可使用一次":"已过期，请重新生成");
            for(View button:needsKey)enable(button,valid);
        }
        if(state!=null)state.setText(description());
    }
    @Override void updateControls(){
        if(!remote)return;
        super.updateControls();
        if(prev!=null&&next!=null){
            enable(prev,ready()&&index>0);enable(next,ready()&&index<total()-1);
        }
    }
    @Override String preview(int target,boolean small){
        return "/api/cast/"+id+"/host/page/"+target+(small?"?thumb=1":"");
    }
    @Override View build(){
        forget();shown=-1;countdown=null;devices=null;stamp=null;perPage=null;script=null;
        state=null;prev=next=null;blackout=null;currentImage=nextImage=null;
        needsKey.clear();tools.clear();
        LinearLayout outer=col();outer.setBackgroundColor(base());
        LinearLayout header=add(outer,pad(row(),6,3));
        add(header,action("返回",ic_left,fg(),CLEAR,this::back),41,44);
        grow(header,limit(text(remote?card.optString("title"):"连接屏幕",16,fg(),true),1));
        badge=add(header,pad(btn("",ic_network,accent(),CLEAR,this::diagnostics),6,4),AUTO,43);
        badge.setTextSize(13);badge.setContentDescription("查看连接延迟");badge.setCompoundDrawablePadding(dp(4));
        TextView end=add(header,pad(btn("结束",0,dark()?0xffffb3a7:RED,soft(),this::end),12,7),AUTO,42);
        end.setContentDescription("结束放映");
        if(remote)remote(outer);else pair(outer);
        meter();tick();return outer;
    }

    private void pair(LinearLayout outer){
        pairKey=pairState();
        LinearLayout body=pad(col(),edge(),9,edge(),25);grow(outer,scroll(body));
        LinearLayout info=add(body,pad(row(),14,13));info.setBackground(bg(WHITE,19));
        ImageView cover=add(info,new ImageView(a),78,50);photo(cover,preview(0,true));gap(info,12);
        LinearLayout labels=grow(info,col());
        add(labels,limit(text(card.optString("title"),16,INK,true),2));gap(labels,4);
        add(labels,sub(card.optInt("count")+" 页"+(card.optBoolean("degraded")?" · 静态放映":"")));
        gap(body,14);
        if(!card.optString("screen").isEmpty()){
            LinearLayout group=add(body,card(17));
            add(group,text(card.optString("screen"),20,INK,true));gap(group,6);
            state=add(group,sub(description()));gap(group,17);
            if(pending()){
                add(group,primary("确认在此屏幕放映",ic_check,()->manage(obj("action","allow"))));
                gap(group,10);
            }else if(canShow()){
                add(group,primary("返回遥控",ic_phone,()->{manual=false;remote=true;redraw();}));gap(group,10);
                if(a.user()!=null)add(group,soft("信任这台设备",ic_shield,this::trust));
            }
            add(group,link(pending()?"拒绝并换码":"更换屏幕",this::refresh));
        }else{
            LinearLayout cardBox=add(body,pad(center(col()),15,18));
            cardBox.setBackground(bg(GREEN,24));
            add(cardBox,align(text("在电脑接收页输入放映码",14,WHITE,false)));gap(cardBox,7);
            String code=card.optString("code");
            if(code.length()==8)code=code.substring(0,4)+" "+code.substring(4);
            TextView digits=add(cardBox,align(text(code.isEmpty()?"— — — —":code,38,LIME,true)));
            digits.setLetterSpacing(.055f);digits.setContentDescription("放映码 "+card.optString("code"));
            countdown=add(cardBox,align(text("",13,0xffd0e6d8,false)));gap(cardBox,18);
            LinearLayout actions=add(cardBox,row());
            needsKey.add(grow(actions,btn("复制链接",ic_copy,GREEN,LIME,()->a.share(card.optString("link"),true))));
            gap(actions,9);
            needsKey.add(grow(actions,btn("分享链接",ic_share,WHITE,0xff35765e,()->a.share(card.optString("link"),false))));
            gap(cardBox,9);add(cardBox,align(text("电脑打开本场链接后自动连接",12,0xffc9e2d4,false)));
            gap(body,14);
            LinearLayout address=add(body,card(3));
            menu(address,ic_copy,"复制固定接收网址",a.tv(),()->a.share(a.tv(),true));
            toggle(address,"先确认屏幕","手机确认后才显示文稿",card.optBoolean("confirm"),
                    checked->manage(obj("action","confirm","value",checked)));
            add(body,link("重新生成放映码和链接",this::refresh));
            if(a.user()!=null){
                devices=add(body,col());loadDevices(devices);
            }
        }
        if(paired())add(body,link("保留本场，返回文稿",this::park));
        else add(body,link("取消连接",this::back));
    }
    private void loadDevices(LinearLayout p){
        a.api.get("/api/cast/devices",data->{
            if(!here()||devices!=p)return;
            JSONArray rows=data.optJSONArray("items");
            if(rows==null||rows.length()==0)return;
            section(p,"信任的设备");LinearLayout group=add(p,card(2));
            for(int i=0;i<rows.length();i++){
                JSONObject row=rows.optJSONObject(i);String status=row.optString("status");
                boolean on="online".equals(status);
                LinearLayout item=menu(group,ic_screen,row.optString("label"),on?"点按发送":"busy".equals(status)?"忙碌中":"离线",
                        on?()->manage(obj("action","target","device",row.optString("id"))):null);
                if(on)needsKey.add(item);
            }
            add(p,link("刷新设备",()->{p.removeAllViews();loadDevices(p);}));
        },(c,m)->{});
    }
    private void trust(){
        prompt("信任这台设备","只信任自己的电脑。以后打开接收页即可从手机直接发送文稿，闲置 30 天后失效。",
                "我的电脑","确认信任",label->manage(obj("action","trust","label",label)));
    }
    private void refresh(){
        Runnable renew=()->manage(obj("action","refresh"));
        if(paired()||expires>now())
            confirm("重新生成连接入口","原来的链接和放映码将失效，已连接的屏幕会断开。","重新生成",false,renew);
        else renew.run();
    }
    private void manage(JSONObject data){
        if(saving||exited)return;
        saving=true;updateControls();
        a.api.post("/api/cast/"+id+"/control",data,result->{
            saving=false;
            if(exited||!here())return;
            if(result.has("saved")){exit(result);return;}
            status(result);update();
            if("trust".equals(data.optString("action")))a.message("已加入信任设备");
        },(code,msg)->{
            saving=false;
            if(exited||!here())return;
            if(code==410||code==401){unavailable(msg);return;}
            channel.resume();updateControls();if(!remote)redraw();
            if(code==0&&"cancel_wait".equals(data.optString("action"))&&!paired()){
                confirm("未能撤销放映入口","手机暂时无法连接幕间。已发出的链接和放映码可能仍然有效。可以先返回文稿列表，联网后再确认。","先返回",false,
                        ()->{if(here()&&!exited&&!paired())a.pop();});
            }else a.message(msg);
        });
    }
    private void end(){
        if(saving||exited)return;
        final boolean paired=paired(),allow=paired&&"library".equals(card.optString("source"));
        if(!paired){back();return;}
        Sheet s=new Sheet("结束放映？");
        s.describe(allow?"可将本场逐页用时和批注保存到个人库。":
                "temp".equals(card.optString("source"))?"屏幕将断开，临时稿会自动清理。":"屏幕将断开，公共作品不保存放映记录。");
        if(allow){
            s.apply("保存记录并结束",ic_check,()->manage(obj("action","end","paired",true,"save",true)));
            gap(s.body,9);
        }
        s.choose(allow?"不保存，结束放映":"结束放映",ic_exit,()->manage(obj("action","end","paired",paired,"save",false)));
        add(s.body,link("继续放映",s::dismiss));s.show();
    }
    private void exit(JSONObject info){
        if(exited||!here())return;
        exited=true;channel.stop();a.updateCard(null);
        boolean archive=info.optBoolean("saved");
        if("temp".equals(card.optString("source"))&&!info.optBoolean("cancelled")){a.reset(0);a.refresh();}
        else a.pop();
        if(archive){
            Sheet s=new Sheet("已保存本场记录");s.describe("可在文稿的「放映与练习记录」中再次打开。");
            s.choose("查看本场记录",ic_clock,()->Reader.archive(a,id));s.apply("完成",ic_check,()->{});s.show();
        }
    }
    private void park(){
        if(saving||exited)return;
        a.updateCard(card);a.pop();a.message("已保留本场，点「继续放映」即可返回");
    }
    @Override void back(){
        if(saving||exited)return;
        if(manual&&canShow()){manual=false;remote=true;redraw();return;}
        if(!paired()){manage(obj("action","cancel_wait"));return;}
        park();
    }

    private void remote(LinearLayout outer){
        LinearLayout tabs=add(outer,pad(row(),10,0,10,6));
        TextView mode=grow(tabs,small(sync?"讲稿":"同步",sync?ic_notes:ic_pen,()->{
            sync=!sync;redraw();
        }));
        mode.setContentDescription(sync?"切换讲稿":"同步画面");
        gap(tabs,6);
        stamp=grow(tabs,small("计时",ic_clock,this::timerMenu));stamp.setContentDescription("放映计时");
        gap(tabs,6);
        blackout=grow(tabs,small("隐藏",ic_hide,()->{
            if(channel.online)send(obj("type","black","value",!black(),"pause",a.pref("pause")));
        }));
        blackout.setContentDescription("隐藏或恢复屏幕");
        add(tabs,action("放映设置",ic_more,fg(),CLEAR,this::options),42,42);
        if(width()<=370){
            for(TextView v:new TextView[]{mode,stamp,blackout}){
                v.setCompoundDrawables(null,null,null,null);pad(v,3,6);
            }
        }
        boolean across=wide();
        if(sync){
            LinearLayout wrap=grow(outer,pad(across?row():col(),8,0));
            stage=new Stage(a,this::turn,this);stage.tool=tool;stage.ink=pen;
            stage.setBackground(bg(0xff10201e,15));stage.setClipToOutline(true);
            if(across)add(wrap,stage,0,ALL,1);else grow(wrap,stage);
            LinearLayout tray=across?col():row();
            if(across){
                ScrollView sc=add(wrap,scroll(tray),53,ALL);sc.setVerticalScrollBarEnabled(false);
            }else add(wrap,tray,ALL,51);
            String[] names={"移动或翻页","激光笔","画笔","橡皮","缩放","撤销","清空本页"};
            int[] icons={ic_pan,ic_laser,ic_pen,ic_eraser,ic_zoom,ic_undo,ic_trash};
            for(int i=0;i<names.length;i++){
                int key=i;
                ImageView b=action(names[i],icons[i],fg(),CLEAR,()->tool(key));
                if(across)add(tray,b,49,44);else add(tray,b,0,45,1);
                tools.add(b);
            }
            markTool();
        }else{
            LinearLayout panes=grow(outer,pad(across?row():col(),9,0));
            LinearLayout previews=across?col():row();
            if(across)add(panes,previews,0,ALL,.34f);else add(panes,previews,ALL,Math.max(74,Math.min(137,height()/6)));
            currentImage=thumb(previews,across,true);
            gap(previews,8);nextImage=thumb(previews,across,false);
            gap(panes,9);
            if(across)add(panes,reading(),0,ALL,.66f);else grow(panes,reading());
        }
        state=add(outer,pad(align(text(description(),12,hint(),false)),2,3));
        tap(state,CLEAR,6,()->{manual=true;remote=false;redraw();});
        add(outer,controls(()->choose("私下预览",this::peek)));
        drawSlide();
    }
    private ImageView thumb(LinearLayout p,boolean across,boolean here){
        FrameLayout box=new FrameLayout(a);
        if(across)add(p,box,ALL,0,1);else add(p,box,0,ALL,1);
        box.setClipToOutline(true);box.setBackground(bg(0xff10201e,14));
        ImageView image=layer(box,new ImageView(a),ALL,ALL,Gravity.CENTER);
        image.setScaleType(ImageView.ScaleType.FIT_CENTER);
        layer(box,badge(here?"当前页":"下一页",WHITE,0xa810231d),AUTO,AUTO,Gravity.BOTTOM|Gravity.START);
        box.setContentDescription(here?"私下预览当前页":"私下预览下一页");
        box.setOnClickListener(v->{if(valid(index+(here?0:1)))peek(index+(here?0:1));});
        return image;
    }
    private void drawSlide(){
        if(frame==null||!remote)return;
        if(shown!=index){
            shown=index;
            if(sync)stage.load(preview(index,false),index,null);
            else{
                updateScript(true);
                currentImage.setImageDrawable(null);photo(currentImage,preview(index,true));
                nextImage.setImageDrawable(null);nextImage.setTag(null);
                FrameLayout parent=(FrameLayout)nextImage.getParent();
                parent.setAlpha(index+1<total()?1:.4f);
                if(index+1<total())photo(nextImage,preview(index+1,true));
            }
        }
        if(sync&&stage!=null)stage.sync(frame);
    }
    private void peek(int target){
        if(!here()||!valid(target))return;
        Sheet s=new Sheet("私下预览 · 第 "+(target+1)+" 页");
        ImageView image=add(s.body,new ImageView(a),ALL,Math.min(236,(width()-50)*9/16));
        image.setBackground(bg(WHITE,12));photo(image,preview(target,false));gap(s.body,12);
        if(target!=index)s.apply("在屏幕显示这一页",ic_screen,()->go(target));
        gap(s.body,11);
        String notes=slides.optJSONObject(target).optString("notes","").trim();
        add(s.body,text(notes.isEmpty()?"本页没有演讲稿备注":notes,17,INK,false));
        s.show();
    }
    private void timerMenu(){
        if(!channel.online)return;
        if(timing==null){send(obj("type","timer","action","start"));return;}
        Sheet s=new Sheet("放映计时");
        s.describe("本场 "+time(clockMs(-1))+"     本页 "+time(clockMs(index)));
        boolean running=!timing.isNull("since");
        s.choose(running?"暂停计时":"继续计时",running?ic_pause:ic_play,()->
                send(obj("type","timer","action",running?"pause":"resume")));
        s.choose("重新计时",ic_reset,()->confirm("重新计时","本场已累计的逐页用时将清零。","确认重置",true,
                ()->send(obj("type","timer","action","reset"))));
        s.show();
    }
    private void options(){
        haltScroll();
        Sheet s=new Sheet("放映设置");LinearLayout group=add(s.body,card(2));
        menu(group,ic_screen,"连接与设备",description(),()->{
            s.dismiss();manual=true;remote=false;redraw();
        });
        if(a.user()!=null&&connected()&&!pending()&&!black())
            menu(group,ic_shield,"信任此屏幕",null,()->{s.dismiss();trust();});
        option(group,"left","左手操作",null);
        option(group,"dark","深色讲稿",null);
        option(group,"volume","音量键翻页",null);
        option(group,"vibrate","翻页振动",null);
        option(group,"pause","隐藏画面时暂停计时",null);
        add(s.body,link("保留本场，返回文稿",this::park));
        s.cancel=()->{if(here()&&!exited&&remote)redraw();};s.show();
    }
    private void markTool(){
        for(int i=0;i<4;i++){
            ImageView b=tools.get(i);b.setSelected(i==tool);
            b.setBackground(ripple(i==tool?LIME:CLEAR,14));
            b.getDrawable().setTint(i==tool?(i==2?Color.parseColor(pen):GREEN):fg());
        }
    }
    private void tool(int key){
        if(stage==null)return;
        if(key==2&&tool==2){
            Sheet s=new Sheet("画笔颜色");LinearLayout colors=add(s.body,row());
            String[] names={"朱红","蓝色","青绿","橙黄","墨黑"};
            String[] values={"#E14042","#275FE4","#068460","#EF9A16","#202423"};
            for(int i=0;i<values.length;i++){
                String choice=values[i];
                ImageView dot=action(names[i],pen.equals(choice)?ic_check:ic_pen,WHITE,Color.parseColor(choice),()->{
                    s.dismiss();pen=choice;if(stage!=null){stage.ink=pen;markTool();}
                });
                if(i>0)gap(colors,8);add(colors,dot,0,46,1);
            }
            s.show();return;
        }
        if(key<4){
            stage.cancel();stage.tool=tool=key;markTool();
            a.message(new String[]{"滑动翻页，双指缩放","按住移动，松开后渐隐","单指写画，再点画笔换色","划过笔迹即可擦除"}[key]);return;
        }
        if(!ready())return;
        if(key==4)stage.toggleZoom();
        else if(key==5)send(obj("type","undo","page",index,"id",Api.uid()));
        else{
            int page=index;
            confirm("清空本页批注","将移除这一页上的全部笔迹。","清空",true,()->{
                if(ready()&&index==page)send(obj("type","clear","page",page,"id",Api.uid()));
            });
        }
    }
}
