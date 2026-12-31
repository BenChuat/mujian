package cn.benchuat.mujian;

import android.graphics.*;
import android.os.SystemClock;
import android.view.*;
import android.widget.*;
import org.json.*;
import java.util.Locale;
import java.util.function.IntConsumer;
import static cn.benchuat.mujian.R.drawable.*;

/** Shared reading controls for practice, review and live casting. */
abstract class Lectern extends Page {
    JSONArray slides;
    int index;
    Stage stage;
    Pace pace;
    void pacePanel(LinearLayout parent){}
    TextView name,count,perPage,script,auto,speedButton,prev,next;
    ImageView visibility;
    ScrollView scriptPane;
    LinearLayout notes;
    private boolean scrolling,hidden;
    private int font,speed;
    private float y;
    private long lastScroll;
    Lectern(Controller a){
        super(a);font=a.prefs.getInt("font",21);speed=a.prefs.getInt("speed",2);
    }
    @Override boolean dark(){return a.pref("dark");}
    @Override boolean awake(){return true;}
    int fg(){return dark()?WHITE:INK;}
    int hint(){return dark()?SOFT:MUTED;}
    int soft(){return dark()?NIGHT:WHITE;}
    int accent(){return dark()?LIME:GREEN;}
    int tint(){return dark()?NIGHT:PALE;}
    int base(){return dark()?DARK:PAPER;}
    int total(){return slides==null?0:slides.length();}
    JSONObject slide(){return slides.optJSONObject(index);}
    abstract void go(int target);
    abstract String preview(int target,boolean small);
    abstract String elapsed(int target);
    void turn(int delta){go(index+delta);}
    boolean valid(int target){
        if(target<0||target>=total()){
            a.message(target<0?"已经是第一页":"已经是最后一页");return false;
        }
        return true;
    }
    @Override boolean volume(int delta){if(total()==0)return false;turn(delta);return true;}
    void forget(){
        if(pace!=null)pace.detach();
        haltScroll();
        if(stage!=null){stage.release();stage=null;}
    }
    @Override void close(){forget();super.close();}
    @Override void hide(){haltScroll();}
    @Override void background(){haltScroll();}
    void style(){
        haltScroll();a.prefs.edit().putBoolean("dark",!dark()).apply();layout();
    }
    TextView small(String title,int icon,Runnable click){
        TextView button=btn(title,icon,accent(),tint(),click);
        button.setMinHeight(dp(42));pad(button,10,6);button.setTextSize(14);return button;
    }
    void updateControls(){
        if(prev==null||next==null||count==null)return;
        count.setText((index+1)+" / "+total());enable(prev,index>0);enable(next,index<total()-1);
        if(perPage!=null)perPage.setText(elapsed(index));
    }
    LinearLayout controls(Runnable choose){
        LinearLayout bar=pad(row(),9,7,9,9);
        LinearLayout indexButton=pad(row(),6,6);
        add(indexButton,glyph(ic_grid,accent(),18),22,26);gap(indexButton,4);
        count=add(indexButton,text("",14,fg(),true),AUTO,AUTO);
        indexButton.setContentDescription("选择页面");
        tap(indexButton,CLEAR,12,choose);
        prev=btn("上一页",0,fg(),soft(),()->turn(-1));
        next=btn("下一页",0,dark()?INK:WHITE,dark()?LIME:GREEN,()->turn(1));
        int padding=width()<355?5:9;
        pad(prev,padding,9);pad(next,padding,9);
        if(a.pref("left")){
            add(bar,next,0,AUTO,1.25f);gap(bar,7);grow(bar,prev);gap(bar,5);
            add(bar,indexButton,AUTO,46);
        }else{
            add(bar,indexButton,AUTO,46);gap(bar,6);grow(bar,prev);gap(bar,7);
            add(bar,next,0,AUTO,1.25f);
        }
        updateControls();return bar;
    }
    LinearLayout reading(){
        notes=pad(col(),13,0,13,0);notes.setBackground(bg(soft(),18));
        LinearLayout bar=add(notes,row());
        LinearLayout label=grow(bar,col());
        name=add(label,text("演讲稿",15,fg(),true));
        perPage=add(label,limit(text(elapsed(index),12,hint(),false),1));
        for(int dir:new int[]{-1,1}){
            TextView size=add(bar,btn(dir<0?"A−":"A+",0,fg(),CLEAR,()->font(2*dir)),43,45);
            pad(size,0,0);size.setTextSize(dir<0?15:19);size.setContentDescription(dir<0?"减小字号":"增大字号");
        }
        visibility=add(bar,action(hidden?"显示讲稿":"隐藏讲稿",hidden?ic_hide:ic_eye,hint(),CLEAR,()->{
            hidden=!hidden;haltScroll();updateScript(false);
        }),42,45);
        if(!dark())line(notes);
        pacePanel(notes);
        scriptPane=grow(notes,new ScrollView(a));scriptPane.setVerticalScrollBarEnabled(true);
        script=pad(text("",font,fg(),false),1,10,1,16);script.setTextIsSelectable(true);
        script.setLineSpacing(dp(7),1.14f);scriptPane.addView(script);
        scriptPane.setOnTouchListener((v,e)->{if(e.getAction()==MotionEvent.ACTION_DOWN)haltScroll();return false;});
        LinearLayout tools=add(notes,row());
        auto=add(tools,small("自动滚动",ic_down,this::autoscroll),AUTO,41);auto.setBackground(ripple(CLEAR,12));
        speedButton=add(tools,pad(small(rate(),0,()->{
            speed=speed%4+1;a.prefs.edit().putInt("speed",speed).apply();speedButton.setText(rate());
        }),7,3),60,41);speedButton.setBackground(ripple(CLEAR,12));
        grow(tools,new Space(a));
        if(stage!=null)add(tools,action("缩放画面",ic_zoom,hint(),CLEAR,()->stage.toggleZoom()),43,41);
        updateScript(true);return notes;
    }
    private String rate(){return speed%2==0?(speed/2)+"×":(speed*.5f)+"×";}
    void updateScript(boolean reset){
        if(script==null||slides==null)return;
        haltScroll();
        String content=slide().optString("notes","").trim();
        boolean empty=hidden||content.isEmpty();
        script.setText(hidden?"讲稿已隐藏":empty?"本页没有演讲稿备注":content);
        script.setTextSize(empty?16:font);script.setTextColor(empty?hint():fg());
        visibility.setContentDescription(hidden?"显示讲稿":"隐藏讲稿");
        visibility.setImageDrawable(icon(hidden?ic_hide:ic_eye,hint(),21));
        enable(auto,!empty);enable(speedButton,!empty);
        perPage.setText(elapsed(index));perPage.setVisibility(elapsed(index).isEmpty()?View.GONE:View.VISIBLE);
        if(reset)scriptPane.scrollTo(0,0);
    }
    private void font(int delta){
        font=Math.min(41,Math.max(15,font+delta));
        a.prefs.edit().putInt("font",font).apply();
        haltScroll();if(!hidden)script.setTextSize(font);
    }
    void haltScroll(){
        scrolling=false;if(auto!=null)auto.setText("自动滚动");
        if(scriptPane!=null)scriptPane.removeCallbacks(scrollFrame);
    }
    private void autoscroll(){
        if(scrolling){haltScroll();return;}
        if(!scriptPane.canScrollVertically(1)){
            if(scriptPane.getScrollY()==0){a.message("这一页已完整显示");return;}
            scriptPane.scrollTo(0,0);
        }
        scrolling=true;auto.setText("暂停滚动");lastScroll=SystemClock.elapsedRealtime();
        y=scriptPane.getScrollY();scriptPane.postOnAnimation(scrollFrame);
    }
    private final Runnable scrollFrame=new Runnable(){
        @Override public void run(){
            if(!scrolling||!here())return;
            long now=SystemClock.elapsedRealtime();
            y+=Math.min(now-lastScroll,100)*speed*.5f*script.getTextSize()/1300;
            lastScroll=now;scriptPane.scrollTo(0,Math.round(y));
            if(scriptPane.canScrollVertically(1))scriptPane.postOnAnimation(this);else haltScroll();
        }
    };

    void choose(String title,IntConsumer pick){
        haltScroll();
        Sheet sheet=new Sheet(title);
        GridView grid=add(sheet.body,new GridView(a),ALL,Math.max(128,Math.min(445,height()-180)));
        grid.setNumColumns(2);grid.setStretchMode(GridView.STRETCH_COLUMN_WIDTH);
        grid.setHorizontalSpacing(dp(10));grid.setVerticalSpacing(dp(10));
        grid.setOnTouchListener((v,e)->{v.getParent().requestDisallowInterceptTouchEvent(true);return false;});
        grid.setAdapter(new BaseAdapter(){
            @Override public int getCount(){return total();}
            @Override public Object getItem(int i){return slides.opt(i);}
            @Override public long getItemId(int i){return i;}
            @Override public View getView(int i,View old,ViewGroup parent){
                LinearLayout cell=old==null?pad(col(),7,7):(LinearLayout)old;
                if(old==null){
                    ImageView image=add(cell,new ImageView(a),ALL,82);
                    image.setScaleType(ImageView.ScaleType.FIT_CENTER);image.setBackground(bg(PAPER,8));
                    add(cell,pad(align(sub("")),0,6,0,0));
                }
                cell.setBackground(bg(i==index?LIME:WHITE,14));
                ImageView image=(ImageView)cell.getChildAt(0);
                image.setImageDrawable(null);photo(image,preview(i,true));
                ((TextView)cell.getChildAt(1)).setText("第 "+(i+1)+" 页"+(i==index?" · 当前":""));
                return cell;
            }
        });
        grid.setOnItemClickListener((parent,view,pos,id)->{sheet.dismiss();pick.accept(pos);});
        sheet.show();grid.setSelection(index);
    }
    void progress(LinearLayout p){
        ProgressBar bar=add(p,new ProgressBar(a,null,android.R.attr.progressBarStyleHorizontal),ALL,4);
        bar.setMax(total());bar.setProgress(index+1);
        bar.setProgressTintList(android.content.res.ColorStateList.valueOf(accent()));
    }
}
