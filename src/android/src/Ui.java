package cn.benchuat.mujian;

import android.app.Dialog;
import android.content.res.ColorStateList;
import android.graphics.*;
import android.graphics.drawable.*;
import android.os.Handler;
import android.os.Looper;
import android.text.*;
import android.view.*;
import android.view.inputmethod.*;
import android.widget.*;
import org.json.*;
import java.text.SimpleDateFormat;
import java.util.*;
import java.util.function.Consumer;
import static android.view.ViewGroup.LayoutParams.*;
import static cn.benchuat.mujian.R.drawable.*;

/** Shared Android view primitives. All layout sizes below are in dp. */
class Ui {
    static final int PAPER=0xfff5f6f0, INK=0xff152f2a, GREEN=0xff185c48, LIME=0xffd7f99e,
            MUTED=0xff61726c, PALE=0xffe5eee3, LINE=0xffe0e6dc, WHITE=0xffffffff,
            DARK=0xff10221e, NIGHT=0xff1c342e, SOFT=0xffb3c7be, RED=0xffb03b36,
            CLEAR=Color.TRANSPARENT, AUTO=WRAP_CONTENT, ALL=MATCH_PARENT;
    final Controller a;
    final Handler main=new Handler(Looper.getMainLooper());
    Ui(Controller activity){a=activity;}
    int dp(float v){return Math.round(a.getResources().getDisplayMetrics().density*v);}
    int size(int v){return v<0?v:dp(v);}
    int width(){return a.getResources().getConfiguration().screenWidthDp;}
    int height(){return a.getResources().getConfiguration().screenHeightDp;}
    boolean wide(){return width()>=700||width()>height();}
    int edge(){return Math.max(width()>=380?20:16,(width()-640)/2);}
    int narrow(){return Math.max(20,(width()-480)/2);}
    <V extends View> V pad(V view,int h,int v){return pad(view,h,v,h,v);}
    <V extends View> V pad(V v,int l,int t,int r,int b){
        v.setPadding(dp(l),dp(t),dp(r),dp(b));return v;
    }
    <V extends View> V add(LinearLayout p,V v,int w,int h,float weight){
        p.addView(v,new LinearLayout.LayoutParams(size(w),size(h),weight));return v;
    }
    <V extends View> V add(LinearLayout p,V v,int w,int h){return add(p,v,w,h,0);}
    <V extends View> V add(LinearLayout p,V v){return add(p,v,ALL,AUTO);}
    <V extends View> V grow(LinearLayout p,V v){
        return p.getOrientation()==LinearLayout.HORIZONTAL?add(p,v,0,AUTO,1):add(p,v,ALL,0,1);
    }
    <V extends View> V layer(FrameLayout p,V v,int w,int h,int gravity){
        p.addView(v,new FrameLayout.LayoutParams(size(w),size(h),gravity));return v;
    }
    LinearLayout col(){
        LinearLayout p=new LinearLayout(a);p.setOrientation(LinearLayout.VERTICAL);return p;
    }
    LinearLayout row(){
        LinearLayout p=new LinearLayout(a);p.setGravity(Gravity.CENTER_VERTICAL);return p;
    }
    LinearLayout center(LinearLayout p){p.setGravity(Gravity.CENTER);return p;}
    void gap(LinearLayout p,int amount){
        boolean across=p.getOrientation()==LinearLayout.HORIZONTAL;
        add(p,new Space(a),across?amount:1,across?1:amount);
    }
    void line(LinearLayout p){View v=add(p,new View(a),ALL,1);v.setBackgroundColor(LINE);}
    ScrollView scroll(LinearLayout body){
        ScrollView sc=new ScrollView(a);
        sc.setVerticalScrollBarEnabled(false);sc.setOverScrollMode(View.OVER_SCROLL_IF_CONTENT_SCROLLS);
        sc.addView(body,new FrameLayout.LayoutParams(ALL,AUTO));return sc;
    }
    GradientDrawable bg(int color,int r){
        GradientDrawable d=new GradientDrawable();d.setColor(color);d.setCornerRadius(dp(r));return d;
    }
    Drawable ripple(int color,int r){
        int tint=(color==GREEN||color==DARK||color==NIGHT)?0x36ffffff:0x241b634d;
        return new RippleDrawable(ColorStateList.valueOf(tint),bg(color,r),bg(WHITE,r));
    }
    <V extends View> V tap(V v,int color,int radius,Runnable fn){
        v.setBackground(ripple(color,radius));v.setFocusable(true);v.setClickable(true);
        v.setOnClickListener(b->fn.run());return v;
    }
    void enable(View v,boolean value){v.setEnabled(value);v.setAlpha(value?1f:.43f);}
    LinearLayout card(int n){
        LinearLayout p=pad(col(),n,n);p.setBackground(bg(WHITE,21));return p;
    }
    TextView text(String s,float sp,int color,boolean bold){
        TextView v=new TextView(a);v.setText(s);v.setTextSize(sp);v.setTextColor(color);
        v.setIncludeFontPadding(false);v.setLineSpacing(dp(sp>18?3:2),1.04f);
        if(bold)v.setTypeface(Typeface.create("sans-serif-medium",Typeface.NORMAL),Typeface.BOLD);
        return v;
    }
    TextView title(String s){return text(s,27,INK,true);}
    TextView sub(String s){return text(s,13,MUTED,false);}
    TextView limit(TextView v,int lines){
        v.setMaxLines(lines);v.setEllipsize(TextUtils.TruncateAt.END);return v;
    }
    TextView align(TextView v){v.setGravity(Gravity.CENTER);return v;}
    TextView badge(String s,int color,int fill){
        TextView v=pad(text(s,12,color,true),10,5);v.setBackground(bg(fill,10));return v;
    }
    TextView section(LinearLayout p,String label){
        return add(p,pad(text(label,15,MUTED,true),4,22,0,10));
    }
    Drawable icon(int resource,int tint,int side){
        Drawable d=a.getDrawable(resource).mutate();d.setTint(tint);
        d.setBounds(0,0,dp(side),dp(side));return d;
    }
    ImageView glyph(int resource,int tint,int side){
        ImageView img=new ImageView(a){
            @Override protected void onDraw(Canvas c){
                Drawable d=getDrawable();
                if(d==null)return;
                int s=Math.min(dp(side),Math.min(getWidth(),getHeight()));
                int x=(getWidth()-s)/2,y=(getHeight()-s)/2;
                d.setBounds(x,y,x+s,y+s);d.draw(c);
            }
        };
        img.setImageDrawable(icon(resource,tint,side));
        return img;
    }
    ImageView action(String label,int id,int tint,int fill,Runnable onClick){
        ImageView v=glyph(id,tint,21);v.setContentDescription(label);
        v.setMinimumWidth(dp(44));v.setMinimumHeight(dp(44));return tap(v,fill,16,onClick);
    }
    TextView btn(String label,int drawable,int color,int fill,Runnable onClick){
        TextView b=pad(align(text(label,15,color,true)),12,10);
        b.setMinHeight(dp(49));b.setGravity(Gravity.CENTER);
        if(drawable!=0){
            b.setCompoundDrawablesRelative(icon(drawable,color,19),null,null,null);
            b.setCompoundDrawablePadding(dp(7));
        }
        return tap(b,fill,16,onClick);
    }
    TextView primary(String label,int id,Runnable fn){return btn(label,id,WHITE,GREEN,fn);}
    TextView soft(String label,int id,Runnable fn){return btn(label,id,GREEN,PALE,fn);}
    TextView link(String label,Runnable fn){return btn(label,0,GREEN,CLEAR,fn);}
    LinearLayout bar(String title,Runnable back){
        LinearLayout p=pad(row(),Math.max(8,(width()-860)/2),5);
        if(back!=null)add(p,action("返回",ic_left,INK,CLEAR,back),44,44);
        else gap(p,10);
        grow(p,limit(text(title,18,INK,true),1));return p;
    }
    LinearLayout menu(LinearLayout parent,int id,String label,String desc,int color,Runnable fn){
        LinearLayout item=pad(row(),14,12);item.setMinimumHeight(dp(56));
        if(id>0){add(item,glyph(id,color,21),26,26);gap(item,12);}
        LinearLayout names=grow(item,col());add(names,text(label,16,color,true));
        if(desc!=null&&!desc.isEmpty()){gap(names,3);add(names,sub(desc));}
        if(fn!=null){
            gap(item,6);add(item,glyph(ic_right,MUTED,16),18,22);
            tap(item,CLEAR,18,fn);
        }
        return add(parent,item);
    }
    LinearLayout menu(LinearLayout p,int id,String label,String desc,Runnable fn){
        return menu(p,id,label,desc,INK,fn);
    }
    Switch toggle(LinearLayout parent,String label,String desc,boolean value,Consumer<Boolean> set){
        LinearLayout item=menu(parent,0,label,desc,null);
        Switch toggle=new Switch(a);toggle.setChecked(value);toggle.setContentDescription(label);
        toggle.setOnCheckedChangeListener((v,b)->set.accept(b));
        gap(item,6);add(item,toggle,AUTO,AUTO);tap(item,CLEAR,16,toggle::toggle);return toggle;
    }
    void option(LinearLayout p,String key,String label,String desc){
        toggle(p,label,desc,a.pref(key),v->a.prefs.edit().putBoolean(key,v).apply());
    }
    EditText field(String hint,int type){
        EditText t=pad(new EditText(a),15,12);t.setTextSize(16);
        t.setMinHeight(dp(52));t.setHint(hint);t.setContentDescription(hint);
        t.setTextColor(INK);t.setHintTextColor(MUTED);
        t.setBackground(bg(WHITE,15));t.setSingleLine(true);
        t.setInputType(type);t.setImeOptions(EditorInfo.IME_FLAG_NO_EXTRACT_UI|EditorInfo.IME_ACTION_NEXT);
        t.setOnFocusChangeListener((v,f)->{
            GradientDrawable d=bg(WHITE,15);
            d.setStroke(f?dp(1.5f):dp(.7f),f?GREEN:LINE);v.setBackground(d);
        });
        t.setOnEditorActionListener((v,act,e)->false);
        return t;
    }
    EditText input(LinearLayout p,String label,String hint,int type){
        add(p,pad(text(label,14,INK,true),2,15,0,8));return add(p,field(hint,type));
    }
    void done(EditText field,Runnable task){
        field.setImeOptions(EditorInfo.IME_ACTION_DONE|EditorInfo.IME_FLAG_NO_EXTRACT_UI);
        field.setOnEditorActionListener((v,action,event)->{
            if(action==EditorInfo.IME_ACTION_DONE||action==EditorInfo.IME_ACTION_SEARCH||
                    (event!=null&&event.getAction()==KeyEvent.ACTION_DOWN&&event.getKeyCode()==KeyEvent.KEYCODE_ENTER)){
                task.run();return true;
            }
            return false;
        });
    }
    String val(EditText t){return t.getText().toString().trim();}
    void keyboard(View v){v.requestFocus();v.postDelayed(()->a.getSystemService(InputMethodManager.class).showSoftInput(v,0),130);}
    void busy(LinearLayout p,String status){
        LinearLayout row=add(p,pad(center(row()),12,24));add(row,new ProgressBar(a),22,22);
        gap(row,12);add(row,sub(status),AUTO,AUTO);
    }
    void empty(LinearLayout p,int id,String title,String caption,String cta,Runnable click){
        LinearLayout v=add(p,pad(center(col()),16,26));ImageView mark=add(v,glyph(id,GREEN,28),60,60);
        mark.setBackground(bg(PALE,22));gap(v,14);add(v,align(text(title,18,INK,true)));
        gap(v,7);add(v,align(sub(caption)));
        if(click!=null){gap(v,16);add(v,soft(cta,0,click),AUTO,AUTO);}
    }
    void error(LinearLayout p,String reason,Runnable retry){
        p.removeAllViews();empty(p,ic_network,"暂时无法打开",reason,"重试",retry);
    }
    void photo(ImageView v,String path){
        v.setTag(path);
        if(path!=null&&!path.isEmpty())loadPhoto(v,path,true);
    }
    private void loadPhoto(ImageView v,String path,boolean retry){
        a.api.bitmap(path,b->{
            if(!path.equals(v.getTag()))return;
            if(b!=null){v.setPadding(0,0,0,0);v.setImageBitmap(b);return;}
            if(retry){
                main.postDelayed(()->{
                    if(path.equals(v.getTag())&&v.isAttachedToWindow())loadPhoto(v,path,false);
                },550);
            }else if(path.startsWith("/api/cast/")){
                v.setPadding(0,dp(18),0,dp(18));v.setImageDrawable(icon(ic_reset,SOFT,23));
                v.setContentDescription("预览未加载，点按查看大图");
            }
        });
    }
    FrameLayout avatar(String name,String url,int side){
        FrameLayout box=new FrameLayout(a);box.setBackground(bg(GREEN,side));
        box.setClipToOutline(true);
        String first=name.isEmpty()?"幕":name.substring(0,name.offsetByCodePoints(0,1));
        layer(box,align(text(first,side*.37f,LIME,true)),ALL,ALL,Gravity.CENTER);
        ImageView img=layer(box,new ImageView(a),ALL,ALL,Gravity.CENTER);
        img.setScaleType(ImageView.ScaleType.CENTER_CROP);photo(img,url);return box;
    }
    static String bytes(long n){
        if(n>=1000000000)return String.format(Locale.CHINA,"%.2f GB",n/1e9);
        if(n<1000000&&n>0)return Math.max(1,n/1000)+" KB";
        return String.format(Locale.CHINA,"%.1f MB",n/1e6);
    }
    static String date(long seconds){
        return new SimpleDateFormat("yyyy.MM.dd  HH:mm",Locale.CHINA).format(new Date(seconds*1000));
    }
    static String time(long ms){
        long s=Math.max(0,ms/1000);
        return s>=3600?String.format(Locale.US,"%d:%02d:%02d",s/3600,(s/60)%60,s%60)
                :String.format(Locale.US,"%02d:%02d",s/60,s%60);
    }
    static String duration(long ms){return ms>0&&ms<1000?"< 1 秒":time(ms);}
    static String raw(Controller a,int id){
        try(java.util.Scanner s=new java.util.Scanner(a.getResources().openRawResource(id),"UTF-8").useDelimiter("\\A")){
            return s.hasNext()?s.next():"";
        }
    }
    final class Sheet{
        final Dialog dialog;
        final LinearLayout body;
        Runnable cancel=()->{};
        Sheet(String label){
            dialog=new Dialog(a,android.R.style.Theme_Material_Light_Dialog_NoActionBar);
            dialog.requestWindowFeature(Window.FEATURE_NO_TITLE);
            body=pad(col(),20,8,20,20);
            LinearLayout header=add(body,row());
            grow(header,text(label,20,INK,true));
            add(header,action("关闭",ic_close,MUTED,CLEAR,this::dismiss),44,44);gap(body,6);
            dialog.setContentView(scroll(body));
            dialog.getWindow().setBackgroundDrawable(bg(PAPER,24));
            dialog.getWindow().setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
            dialog.setCanceledOnTouchOutside(true);
            dialog.setOnDismissListener(d->{
                if(a.sheet==this)a.sheet=null;
                cancel.run();
            });
        }
        Sheet show(){
            if(a.sheet!=null)a.sheet.dismiss();
            a.sheet=this;
            Window w=dialog.getWindow();
            w.setGravity(Gravity.BOTTOM|Gravity.CENTER_HORIZONTAL);
            w.setDimAmount(.37f);dialog.show();
            w.setLayout(Math.min(dp(520),dp(width()-12)),AUTO);
            return this;
        }
        void dismiss(){dialog.dismiss();}
        void describe(String s){add(body,text(s,15,MUTED,false));gap(body,14);}
        void choose(String name,int id,Runnable fn){
            add(body,soft(name,id,()->{dismiss();fn.run();}));gap(body,9);
        }
        TextView apply(String name,int id,Runnable fn){
            return add(body,primary(name,id,()->{dismiss();fn.run();}));
        }
    }
    void confirm(String title,String detail,String action,boolean danger,Runnable yes){
        Sheet s=new Sheet(title);s.describe(detail);
        LinearLayout buttons=add(s.body,row());
        grow(buttons,soft("取消",0,s::dismiss));gap(buttons,10);
        grow(buttons,btn(action,0,WHITE,danger?RED:GREEN,()->{s.dismiss();yes.run();}));
        s.show();
    }
    void prompt(String title,String detail,String initial,String action,Consumer<String> fn){
        Sheet s=new Sheet(title);if(detail!=null)s.describe(detail);
        EditText field=add(s.body,field(title,InputType.TYPE_CLASS_TEXT));field.setText(initial);
        field.setSelection(field.length());gap(s.body,16);
        Runnable go=()->{
            if(val(field).isEmpty()){field.setError("请填写内容");return;}
            s.dismiss();fn.accept(val(field));
        };
        done(field,go);add(s.body,primary(action,ic_check,go));s.show();keyboard(field);
    }
}

abstract class Page extends Ui {
    View root;
    boolean saving, disposed;
    Page(Controller a){super(a);}
    abstract View build();
    boolean here(){return !disposed&&this==a.current();}
    boolean dark(){return false;}
    boolean awake(){return false;}
    boolean volume(int delta){return false;}
    void show(boolean first){}
    void hide(){}
    void background(){}
    void foreground(){}
    void close(){disposed=true;main.removeCallbacksAndMessages(null);}
    void layout(){redraw();}
    void redraw(){if(here())a.redraw(this);}
    void back(){if(!saving)a.pop();else a.message("正在处理，请稍候");}
    void fail(int status,String message){
        if(!here())return;
        if(status==401&&a.user()!=null)a.expired();
        else a.message(message);
    }
    void perform(TextView button,String path,JSONObject body,Consumer<JSONObject> success){
        if(saving)return;
        a.keyboardOff();saving=true;
        CharSequence label=button==null?null:button.getText();
        if(button!=null){enable(button,false);button.setText("请稍候…");}
        Runnable release=()->{
            saving=false;
            if(button!=null){enable(button,true);button.setText(label);}
        };
        Consumer<JSONObject> ok=data->{release.run();if(here())success.accept(data);};
        Api.Failure error=(code,msg)->{release.run();fail(code,msg);};
        if(body==null)a.api.delete(path,ok,error);else a.api.post(path,body,ok,error);
    }
    LinearLayout page(String title,LinearLayout content){
        LinearLayout outer=col();add(outer,bar(title,this::back));grow(outer,scroll(content));return outer;
    }
    void preserve(Runnable action,ScrollView scroll){
        int offset=scroll.getScrollY();action.run();
        scroll.post(()->scroll.scrollTo(0,offset));
    }
}
