package cn.benchuat.mujian;

import android.os.SystemClock;
import android.view.*;
import android.widget.*;
import org.json.*;
import static cn.benchuat.mujian.Api.obj;
import static cn.benchuat.mujian.R.drawable.*;

/** Offline demo, single-device rehearsal and immutable archive reader. */
final class Reader extends Lectern {
    private String doc,title,source,room;
    private final boolean review;
    private LinearLayout waiting;
    private TextView clock,timer;
    private long[] times,previous;
    private long opened,since,loadedAt,firstOpened;
    private boolean summary,returnToSummary,finished,timed;
    private int summaryPosition;
    private String key=Api.uid();
    private ProgressBar progress;
    private ScrollView recap;
    private float split;
    static void open(Controller a,JSONObject item,String source){
        a.push(new Reader(a,item.optString("id"),source,null));
    }
    static void demo(Controller a){a.push(new Reader(a,"forest","demo",null));}
    static void archive(Controller a,String room){
        if(room!=null&&room.matches("[A-Za-z0-9_-]{6,100}"))a.push(new Reader(a,"","library",room));
    }
    Reader(Controller a,String doc,String source,String room){
        super(a);this.doc=doc;this.source=source;this.room=room;review=room!=null;summary=review;
    }
    static String path(String source,String id,JSONObject slide,boolean small){
        int n=slide.optInt("n");
        if("demo".equals(source))return "demo/"+n;
        String suffix=small&&slide.optBoolean("thumb")?"?thumbnail=1":"";
        switch(source){
            case "public":return "/gallery/"+id+"/pages/"+n+".png"+suffix;
            case "temp":return "/api/practice/temp/"+id+"/page/"+n+suffix;
            default:return "/api/decks/"+id+"/preview/"+n+suffix;
        }
    }
    @Override String preview(int at,boolean small){return path(source,doc,slides.optJSONObject(at),small);}
    @Override String elapsed(int at){
        if(times==null)return "";
        long ms=spent(at);
        if(ms<0&&!review&&!summary&&!returnToSummary&&at==index)ms=0;
        return "本页 "+(ms<0?(timed?"未讲":"未记录"):time(ms));
    }
    @Override void show(boolean first){if(first)load();}
    private void load(){
        waiting.removeAllViews();busy(waiting,"准备文稿");
        if("demo".equals(source)){
            try{ready(new JSONObject(raw(a,R.raw.forest)));}
            catch(JSONException e){a.message("示例读取失败");a.pop();}
            return;
        }
        a.api.get(review?"/api/native/archive/"+room:"/api/practice/"+source+"/"+doc,this::ready,(code,msg)->{
            if(!here())return;
            if(code==401||code==410){fail(code,msg);if(here())a.pop();}
            else error(waiting,msg,this::load);
        });
    }
    private void ready(JSONObject data){
        if(!here())return;
        slides=data.optJSONArray("pages");
        if(total()==0){a.message("暂时没有可读页面");a.pop();return;}
        title=data.optString("title");opened=firstOpened=data.optLong("opened");loadedAt=SystemClock.elapsedRealtime();
        if(review)doc=data.optString("deck");
        timed=!review||data.optBoolean("timed");
        times=new long[total()];
        java.util.Arrays.fill(times,-1);
        pace=new Pace(this,"library".equals(source)?doc:null,total(),this::updatePace);
        if(!review)pace.load();
        if(review)for(int i=0;i<total();i++)times[i]=slides.optJSONObject(i).optLong("ms",-1);
        redraw();
        if("temp".equals(source))main.postDelayed(keep,300000);
    }
    private final Runnable keep=new Runnable(){
        @Override public void run(){
            if(!here()||!a.foreground)return;
            a.api.post("/api/practice/temp/"+doc+"/keep",obj(),r->{},(c,m)->{
                if(here()&&(c==410||c==401)){fail(c,m);if(here())a.pop();}
            });
            main.postDelayed(this,300000);
        }
    };
    @Override void background(){
        super.background();pause();main.removeCallbacks(keep);
    }
    @Override void foreground(){
        if(pace!=null&&!review&&!summary&&!returnToSummary&&a.sheet==null)pace.load();
        if("temp".equals(source)&&total()>0){main.removeCallbacks(keep);main.post(keep);}
    }
    @Override boolean dark(){return !summary&&total()>0&&super.dark();}
    @Override boolean awake(){return !summary&&total()>0;}
    @Override boolean volume(int delta){return !summary&&super.volume(delta);}
    @Override View build(){
        if(total()==0){waiting=pad(col(),edge(),25);return page(review?"回看记录":"练习模式",waiting);}
        forget();
        if(summary)return summaryView();
        LinearLayout root=col();root.setBackgroundColor(base());
        LinearLayout bar=add(root,pad(row(),9,4));
        if(review||returnToSummary){
            add(bar,action("返回逐页用时",ic_left,fg(),CLEAR,this::back),42,43);
            grow(bar,limit(text(title,16,fg(),true),1));
        }else{
            grow(bar,limit(text("练习模式",16,fg(),true),1));
            clock=add(bar,align(text(time(sum()),16,fg(),true)),AUTO,43);
            gap(bar,7);
            timer=add(bar,small(timerName(),0,this::toggle),AUTO,41);
        }
        add(bar,action("切换讲稿主题",ic_moon,accent(),CLEAR,this::style),43,43);
        TextView end=add(bar,small(review?"目录":"结束",0,review?this::recap:this::finish),AUTO,41);
        end.setContentDescription(review?"回看目录":"结束练习");
        boolean landscape=wide();
        LinearLayout panes=grow(root,pad(landscape?row():col(),9,2));
        stage=new Stage(a,this::turn,null);stage.setBackground(bg(0xff10201e,15));stage.setClipToOutline(true);
        split=a.prefs.getFloat(landscape?"across":"down",landscape?.55f:.40f);
        add(panes,stage,landscape?0:ALL,landscape?ALL:0,split);
        FrameLayout handle=add(panes,new FrameLayout(a),landscape?24:ALL,landscape?ALL:24);
        View marker=layer(handle,new View(a),landscape?4:40,landscape?40:4,Gravity.CENTER);
        marker.setBackground(bg(dark()?0xff668279:0xffbdccc1,3));
        handle.setContentDescription("拖动调整画面与讲稿比例");
        LinearLayout scriptBox=reading();
        add(panes,scriptBox,landscape?0:ALL,landscape?ALL:0,1-split);
        handle.setOnTouchListener((v,e)->{
            if(e.getActionMasked()==MotionEvent.ACTION_MOVE){
                int[] pos=new int[2];panes.getLocationOnScreen(pos);
                float fraction=landscape?(e.getRawX()-pos[0])/panes.getWidth():(e.getRawY()-pos[1])/panes.getHeight();
                split=Math.max(.22f,Math.min(landscape?.65f:.66f,fraction));
                ((LinearLayout.LayoutParams)stage.getLayoutParams()).weight=split;
                ((LinearLayout.LayoutParams)scriptBox.getLayoutParams()).weight=1-split;
                panes.requestLayout();
            }
            if(e.getActionMasked()==MotionEvent.ACTION_UP)a.prefs.edit().putFloat(landscape?"across":"down",split).apply();
            return true;
        });
        add(root,controls(()->choose("选择页面",this::go)));
        progress=add(root,new ProgressBar(a,null,android.R.attr.progressBarStyleHorizontal),ALL,4);
        progress.setMax(total());progress.setProgressTintList(android.content.res.ColorStateList.valueOf(accent()));
        showPage();return root;
    }
    @Override void pacePanel(LinearLayout parent){
        if(!review&&!returnToSummary)pace.attach(parent,()->{pause();haltScroll();});
    }
    private void updatePace(){
        if(pace!=null&&!review&&!summary&&!returnToSummary)
            pace.paint(times,index,since>0?Math.max(0,SystemClock.elapsedRealtime()-since):0,
                    since>0?"":sum()>0?"已暂停":"待计时");
    }
    private void showPage(){
        progress.setProgress(index+1);updateControls();updateScript(true);updatePace();
        stage.load(preview(index,false),index,slide().optJSONArray("lines"));
        if(index+1<total())a.api.bitmap(preview(index+1,false),b->{});
    }
    @Override void go(int to){
        if(!valid(to)||to==index||summary)return;
        accrue();index=to;
        if(since>0&&times[index]<0)times[index]=0;
        a.pulse();showPage();
    }

    private long spent(int i){
        return times[i]+(i==index&&since>0?Math.max(0,SystemClock.elapsedRealtime()-since):0);
    }
    private long sum(){
        long total=0;
        for(int i=0;i<times.length;i++)total+=Math.max(0,spent(i));
        return total;
    }
    private void accrue(){
        if(since==0)return;
        long t=SystemClock.elapsedRealtime();times[index]+=t-since;since=t;
    }
    private String timerName(){return since>0?"暂停":sum()>0?"继续":"开始计时";}
    private void toggle(){
        if(since>0){pause();return;}
        if(review||finished||summary)return;
        if(times[index]<0)times[index]=0;
        since=SystemClock.elapsedRealtime();timer.setText(timerName());main.post(tick);
    }
    private final Runnable tick=new Runnable(){
        @Override public void run(){
            if(!here()||since==0||summary)return;
            clock.setText(time(sum()));perPage.setText(elapsed(index));updatePace();main.postDelayed(this,250);
        }
    };
    private void pause(){
        main.removeCallbacks(tick);
        if(since==0)return;
        accrue();since=0;
        if(timer!=null)timer.setText(timerName());
        if(clock!=null)clock.setText(time(sum()));
        if(perPage!=null)perPage.setText(elapsed(index));
        updatePace();
    }
    private void finish(){
        pause();haltScroll();
        if(returnToSummary){recap();return;}
        summaryPosition=0;recap();
    }
    private void recap(){summary=true;returnToSummary=false;redraw();}
    private void viewAt(int i){
        if(saving)return;
        summaryPosition=recap.getScrollY();
        index=i;returnToSummary=true;summary=false;redraw();
    }
    @Override void back(){
        if(saving)return;
        if(total()==0||summary||finished&&!returnToSummary){a.pop();return;}
        if(returnToSummary){recap();return;}
        if(sum()==0&&!review){a.pop();return;}
        finish();
    }
    private void restart(){
        if(saving)return;
        previous=sum()>0?times.clone():null;pace.resetComparison();
        times=new long[total()];java.util.Arrays.fill(times,-1);
        opened=firstOpened+(SystemClock.elapsedRealtime()-loadedAt)/1000;
        key=Api.uid();room=null;index=0;summaryPosition=0;
        summary=returnToSummary=finished=false;redraw();toggle();
    }
    private void save(TextView b){
        if(review||!"library".equals(source)||finished||saving)return;
        JSONObject pages=obj();
        try{for(int i=0;i<times.length;i++)if(times[i]>=0)pages.put(Integer.toString(i),times[i]);}
        catch(JSONException e){a.message("计时数据异常，请重试");return;}
        perform(b,"/api/practice/library/"+doc+"/record",obj("key",key,"opened",opened,"page",index,"pages",pages),
            r->{
                String archive=r.optString("archive","");
                if(archive.matches("/archive/[A-Za-z0-9_-]+[?]view=timing"))
                    room=archive.substring(9,archive.indexOf('?'));
                finished=true;summaryPosition=0;redraw();a.message("已保存到这份文稿的记录中");
            });
    }
    private View summaryView(){
        LinearLayout root=col();
        LinearLayout bar=add(root,bar(review?"回看记录":"练习小结",this::back));
        if(review)add(bar,action("导出批注 PDF",ic_download,GREEN,CLEAR,
                ()->a.save("/api/rooms/"+room+"/export.pdf",title+"-批注","pdf")),44,44);
        LinearLayout body=pad(col(),edge(),5,edge(),25);
        recap=grow(root,scroll(body));
        LinearLayout top=add(body,card(18));top.setBackground(bg(GREEN,23));
        add(top,limit(text(title,17,WHITE,true),2));gap(top,14);
        int visited=0;long longest=1;
        for(long t:times){if(t>=0)visited++;longest=Math.max(t,longest);}
        add(top,text(timed?duration(sum()):"未记录用时",32,LIME,true));gap(top,5);
        add(top,text((timed?"已计时 "+visited+" / "+total()+" 页":"共 "+total()+" 页")+
                (finished?"   ·   已保存":""),14,WHITE,false));
        LinearLayout comparison=add(body,col());
        TextView[] differences=new TextView[total()];
        if(!review){
            gap(body,14);
            if("library".equals(source)&&!finished&&sum()>0){
                TextView b=add(body,primary("保存练习记录",ic_check,()->{}));
                b.setOnClickListener(v->save(b));gap(body,9);
            }else if(!finished){
                add(body,sub("library".equals(source)?"开始计时后可保存练习记录。":"本次练习仅在手机上查看，退出后不保留记录。"));
                gap(body,9);
            }
            LinearLayout row=add(body,row());
            if(!finished){
                grow(row,soft("继续练习",0,()->{if(!saving){summary=false;redraw();}}));gap(row,8);
            }
            grow(row,soft("重新练习",ic_reset,()->{
                if(sum()>0&&!finished)confirm("重新练习","将从第一页重新计时，本轮用时保留作对比，退出后清除。","重新开始",false,this::restart);
                else restart();
            }));
            add(body,link(finished?"完成":"不保存，退出练习",this::back));
        }
        section(body,"逐页用时 · 点击查看讲稿");
        LinearLayout rows=add(body,card(3));
        for(int i=0;i<total();i++){
            final int page=i;JSONObject data=slides.optJSONObject(i);
            LinearLayout item=add(rows,pad(row(),11,13));
            TextView num=add(item,align(text(""+(i+1),15,GREEN,true)),36,36);num.setBackground(bg(PALE,12));
            gap(item,12);
            LinearLayout labels=grow(item,col());
            String copy=data.optString("notes","").trim().replace('\n',' ');
            boolean marked=data.optJSONArray("lines")!=null&&data.optJSONArray("lines").length()>0;
            add(labels,limit(text((marked?"有批注 · ":"")+(copy.isEmpty()?"本页无讲稿":copy),14,INK,false),1));
            gap(labels,6);
            ProgressBar meter=add(labels,new ProgressBar(a,null,android.R.attr.progressBarStyleHorizontal),ALL,6);
            meter.setMax(1000);meter.setProgress((int)(Math.max(0,times[i])*1000/longest));
            gap(item,10);
            LinearLayout timeColumn=add(item,col(),AUTO,AUTO);
            timeColumn.setGravity(Gravity.END);
            add(timeColumn,text(times[i]<0?(timed?"未讲":"未记录"):duration(times[i]),13,
                    times[i]>=0?GREEN:MUTED,true),AUTO,AUTO);
            differences[i]=add(timeColumn,text("",12,MUTED,false),AUTO,AUTO);
            differences[i].setVisibility(View.GONE);
            add(item,glyph(ic_right,MUTED,16),20,24);
            item.setContentDescription("第 "+(page+1)+" 页 · "+elapsed(page));
            tap(item,CLEAR,14,()->viewAt(page));
        }
        if(timed&&sum()>0)pace.compare(comparison,differences,times,previous,room==null?"":room);
        recap.post(()->{if(recap!=null)recap.scrollTo(0,summaryPosition);});return root;
    }
}
