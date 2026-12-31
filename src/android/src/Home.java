package cn.benchuat.mujian;

import android.graphics.*;
import android.text.InputType;
import android.view.*;
import android.view.inputmethod.EditorInfo;
import android.widget.*;
import org.json.*;
import java.util.ArrayList;
import static cn.benchuat.mujian.R.drawable.*;
import static cn.benchuat.mujian.Api.obj;

/** Three native tabs. Detail, local practice and cast are separate actions. */
final class Home extends Page {
    int tab;
    private final String[] queries={"",""};
    private final int[] positions=new int[3];
    private final ArrayList<JSONObject> items=new ArrayList<>();
    private int request,page;
    private boolean loading,more,waiting,loaded,gallery;
    private ScrollView sc;
    private LinearLayout content,list;
    private EditText search;
    private View updateDot,updateTag;
    private String error;
    private final Runnable poll=()->{if(here()&&a.foreground)a.refresh();};
    Home(Controller a,int tab){super(a);this.tab=tab;}
    @Override View build(){
        LinearLayout p=col();
        content=pad(col(),edge(),16,edge(),22);
        sc=grow(p,scroll(content));sc.setFillViewport(true);
        LinearLayout nav=add(p,pad(center(row()),Math.max(10,edge()-8),6,Math.max(10,edge()-8),7));
        nav.setBackgroundColor(WHITE);
        gallery=a.capable("gallery");if(!gallery&&tab==1)tab=0;
        String[] names={"文件","公共作品","我的"};int[] marks={ic_files,ic_gallery,ic_user};
        for(int i=0;i<3;i++){
            if(i==1&&!gallery)continue;
            final int index=i;boolean on=tab==i;
            LinearLayout b=center(col());
            FrameLayout holder=add(b,new FrameLayout(a),62,31);
            ImageView icon=layer(holder,glyph(marks[i],on?GREEN:MUTED,22),62,31,Gravity.CENTER);
            if(on)icon.setBackground(bg(LIME,16));
            if(i==2){
                updateDot=layer(holder,new View(a),8,8,Gravity.END|Gravity.TOP);
                updateDot.setBackground(bg(RED,4));
                updateDot.setContentDescription("有可用更新");
                updateDot.setTranslationX(-dp(9));updateDot.setTranslationY(dp(2));
                updateHint();
            }
            gap(b,2);add(b,align(text(names[i],12,on?GREEN:MUTED,on)));
            b.setContentDescription(names[i]);b.setSelected(on);
            grow(nav,tap(b,CLEAR,18,()->go(index)));
        }
        fill();return p;
    }
    private void savePosition(){if(sc!=null)positions[tab]=sc.getScrollY();}
    void updateHint(){
        int visibility=a.updates.newer?View.VISIBLE:View.GONE;
        if(updateDot!=null)updateDot.setVisibility(visibility);
        if(updateTag!=null)updateTag.setVisibility(visibility);
    }
    void go(int t){
        if(tab==t){sc.smoothScrollTo(0,0);a.refresh();return;}
        savePosition();a.keyboardOff();request++;tab=t;page=0;items.clear();loaded=loading=false;
        main.removeCallbacks(poll);redraw();
        content.setAlpha(.6f);content.animate().alpha(1).setDuration(160).start();
        if(!a.ready||error!=null)a.refresh();
    }
    @Override void show(boolean first){if(!first)a.refresh();}
    @Override void foreground(){if(a.ready)a.refresh();}
    @Override void hide(){savePosition();main.removeCallbacks(poll);}
    @Override void layout(){savePosition();redraw();}
    @Override void back(){
        if(search!=null&&search.hasFocus()){search.clearFocus();a.keyboardOff();return;}

        a.moveTaskToBack(true);
    }
    void refreshed(String reason){
        error=reason;
        if(gallery!=a.capable("gallery")){items.clear();loaded=false;redraw();return;}
        if(search!=null&&search.hasFocus()&&!waiting&&a.ready&&loaded)return;
        savePosition();fill();
    }
    private void fill(){
        request++;content.removeAllViews();waiting=false;loading=false;search=null;updateTag=null;
        main.removeCallbacks(poll);
        if(tab==2){account();restore();return;}
        LinearLayout header=add(content,row());
        grow(header,title(tab==1?"公共作品":"我的文稿"));
        add(header,action("使用指南",ic_book,GREEN,WHITE,()->a.push(new Guide(a))),44,44);
        if(!a.sites.official()){
            TextView name=limit(text(a.sites.name()+"  ·  "+a.api.origin.substring(a.api.origin.indexOf("://")+3),13,GREEN,true),2);
            name.setContentDescription("切换服务器，当前 "+a.api.origin);add(content,tap(pad(name,2,7),CLEAR,8,a::servers));
        }
        gap(content,15);
        if(a.cast()!=null){
            JSONObject current=a.cast();
            LinearLayout banner=card(0);add(content,banner);
            menu(banner,ic_screen,current.optBoolean("paired")?"继续放映":"等待连接",current.optString("title"),
                    GREEN,()->{if(a.cast()!=null)a.push(new Live(a,a.cast()));});
            gap(content,12);
        }
        if(tab==0){
            hero();
            if(a.user()==null&&a.ready){
                gap(content,18);
                LinearLayout welcome=add(content,card(18));
                add(welcome,text("登录后同步个人库",18,INK,true));gap(welcome,7);
                add(welcome,sub("保存文稿、查看逐页用时和批注，也可以先用示例熟悉操作。"));gap(welcome,16);
                add(welcome,primary(a.loginLabel(),ic_user,a::login));gap(welcome,8);
                add(welcome,soft("用示例练习",ic_book,()->Reader.demo(a)));
                if(gallery)add(content,link("浏览公共作品",()->go(1)));restore();return;
            }
        }else{
            add(content,sub("选择一份作品，直接练习或连接屏幕。"));gap(content,6);
        }
        if(error!=null){
            empty(content,ic_network,"无法同步文稿",error,"重新连接",a::refresh);
            add(content,soft("离线示例练习",ic_book,()->Reader.demo(a)));
            add(content,link("切换服务器",a::servers));return;
        }
        if(!a.ready){busy(content,"正在同步文稿");return;}
        if(tab==0){
            JSONArray temps=a.temps();
            if(temps!=null&&temps.length()>0){
                section(content,"临时稿");
                for(int i=0;i<temps.length();i++)tile(content,temps.optJSONObject(i),"temp");
            }
            section(content,"个人库");
        }else gap(content,12);
        LinearLayout find=add(content,pad(row(),10,0,5,0));find.setBackground(bg(WHITE,16));
        add(find,glyph(ic_search,MUTED,19),24,28);
        search=grow(find,field(tab==0?"搜索个人文稿":"搜索公共作品",InputType.TYPE_CLASS_TEXT));
        search.setText(queries[tab]);pad(search,9,9);search.setMinHeight(dp(47));
        search.setOnFocusChangeListener(null);search.setBackgroundColor(CLEAR);
        done(search,this::search);search.setImeOptions(EditorInfo.IME_ACTION_SEARCH|EditorInfo.IME_FLAG_NO_EXTRACT_UI);
        if(!queries[tab].isEmpty())add(find,action("清空搜索",ic_close,MUTED,CLEAR,()->{search.setText("");search();}),42,42);
        add(find,pad(link("搜索",this::search),9,4),AUTO,44);
        gap(content,12);list=add(content,col());
        if(!items.isEmpty())render();
        fetch(1);
    }
    private void restore(){
        int t=tab;sc.post(()->{if(t==tab&&here())sc.scrollTo(0,positions[t]);});
    }
    private void search(){
        if(search==null)return;
        queries[tab]=val(search);positions[tab]=0;
        search.clearFocus();a.keyboardOff();items.clear();page=0;fill();
    }
    private void fetch(int number){
        if(loading)return;
        loading=true;int run=++request;
        String source=tab==1?"public":"library",query=android.net.Uri.encode(queries[tab]);
        if(items.isEmpty()){list.removeAllViews();busy(list,"正在载入");}
        a.api.get("/api/cast/list?source="+source+"&p="+number+"&q="+query,data->{
            if(!here()||run!=request)return;
            loading=false;loaded=true;page=number;more=data.optBoolean("more");
            JSONArray rows=data.optJSONArray("items");
            if(number==1)items.clear();else savePosition();
            if(rows!=null)for(int i=0;i<rows.length();i++)items.add(rows.optJSONObject(i));
            render();restore();
        },(code,msg)->{
            if(!here()||run!=request)return;
            loading=false;
            if(code==401)fail(code,msg);
            else error(list,msg,()->fetch(number));
        });
    }
    private void render(){
        list.removeAllViews();
        for(JSONObject item:items)tile(list,item,tab==1?"public":"library");
        if(items.isEmpty()){
            if(!queries[tab].isEmpty())empty(list,ic_search,"没有找到文稿","换一个关键词再试试。","清空搜索",()->{search.setText("");search();});
            else if(tab==0)empty(list,ic_files,"从第一份文稿开始","从手机选择文件，或先试试示例练习。","示例练习",()->Reader.demo(a));
            else empty(list,ic_gallery,"还没有公共作品","已通过审核的作品会出现在这里。","用示例练习",()->Reader.demo(a));
        }
        if(more)add(list,soft("加载更多",ic_down,()->fetch(page+1)));
        if(waiting&&a.foreground){main.removeCallbacks(poll);main.postDelayed(poll,3000);}
    }
    private void tile(LinearLayout p,JSONObject item,String source){
        boolean ready="ready".equals(item.optString("status")), live=a.same(item,source);
        boolean failed="failed".equals(item.optString("status"));
        if(!ready&&!failed)waiting=true;
        LinearLayout card=add(p,pad(col(),12,12,12,10));
        card.setBackground(bg(live?0xffe0efdc:WHITE,20));
        LinearLayout top=add(card,row());
        Library.cover(this,top,item,source,82,53);
        gap(top,12);
        LinearLayout title=grow(top,col());
        add(title,limit(text(item.optString("title"),16,INK,true),2));gap(title,4);
        add(title,limit(sub(Library.meta(item,source)),1));
        add(top,glyph(ic_right,MUTED,16),20,24);
        top.setContentDescription("查看文稿 · "+item.optString("title"));
        tap(top,CLEAR,12,()->a.push(new Library.Detail(a,item,source)));
        if(ready){
            gap(card,11);LinearLayout controls=add(card,row());
            TextView practice=grow(controls,soft("练习",ic_book,()->Reader.open(a,item,source)));
            practice.setContentDescription("练习 · "+item.optString("title"));
            gap(controls,9);
            TextView play=grow(controls,primary(live?"继续放映":"放映",live?ic_screen:ic_play,()->a.launch(item,source)));
            play.setContentDescription((live?"继续放映":"放映")+" · "+item.optString("title"));
            for(TextView v:new TextView[]{practice,play}){v.setMinHeight(dp(43));pad(v,16,7);}
        }else{
            gap(card,9);add(card,badge(failed?"转换失败 · 点击查看":"正在转换…",failed?RED:GREEN,PALE),AUTO,AUTO);
        }
        gap(p,11);
    }
    private void hero(){
        LinearLayout hero=add(content,pad(row(),18,18,13,18));
        LinearLayout labels=grow(hero,col());
        add(labels,text("从手机选择",20,WHITE,true));gap(labels,6);
        add(labels,text("PPTX  ·  PPT  ·  PDF  ·  双文件",13,0xffc0dace,false));gap(labels,12);
        LinearLayout btn=add(labels,pad(row(),11,7),AUTO,AUTO);btn.setBackground(bg(LIME,13));
        add(btn,glyph(ic_plus,GREEN,16),17,17);gap(btn,4);add(btn,text("添加文稿",14,GREEN,true),AUTO,AUTO);
        add(hero,new Artwork(a),width()<355?90:116,94);
        hero.setContentDescription("从手机选择文稿");
        tap(hero,GREEN,24,()->a.choose(null));
    }
    static final class Artwork extends View{
        Artwork(Controller c){super(c);}
        @Override protected void onDraw(Canvas canvas){
            Paint p=new Paint(Paint.ANTI_ALIAS_FLAG);canvas.scale(getWidth()/122f,getHeight()/100f);
            for(int i=0;i<3;i++){
                canvas.save();canvas.rotate(i*8-17,67,70);
                p.setColor(new int[]{0xff4d9074,LIME,0xfff2f9dd}[i]);
                canvas.drawRoundRect(14+i*6,8+i*8,101+i*6,67+i*8,8,8,p);
                canvas.restore();
            }
            p.setColor(0xffd6eccc);canvas.drawCircle(90,44,11,p);
            Path path=new Path();path.moveTo(27,72);path.lineTo(57,42);
            path.lineTo(75,60);path.lineTo(86,49);path.lineTo(112,72);path.close();
            p.setColor(0xff529375);canvas.drawPath(path,p);
            path.reset();path.moveTo(43,72);path.lineTo(73,50);path.lineTo(101,72);path.close();
            p.setColor(GREEN);canvas.drawPath(path,p);
            p.setColor(0xffffca7d);canvas.drawCircle(43,42,6,p);
        }
    }
    private void account(){
        add(content,title("我的"));gap(content,16);
        JSONObject user=a.user();
        if(user!=null){
            LinearLayout account=add(content,card(17));
            LinearLayout heading=add(account,row());
            String name=user.optString("name");
            add(heading,avatar(name,user.optString("avatar"),54),54,54);gap(heading,13);
            LinearLayout detail=grow(heading,col());
            add(detail,limit(text(name,20,INK,true),1));gap(detail,4);
            add(detail,limit(sub(user.optString("email")),1));gap(account,17);
            long quota=user.optLong("quota"),used=user.optLong("used");
            LinearLayout meter=add(account,row());grow(meter,sub("个人空间"));
            add(meter,sub(bytes(used)+" / "+bytes(quota)),AUTO,AUTO);gap(account,7);
            ProgressBar bar=add(account,new ProgressBar(a,null,android.R.attr.progressBarStyleHorizontal),ALL,7);
            bar.setMax(1000);bar.setProgress((int)(1000*used/Math.max(1,quota)));gap(content,12);
            LinearLayout g=add(content,card(3));
            menu(g,ic_user,"个人资料与密码",null,()->a.push(new Account.Profile(a,false)));
            menu(g,ic_screen,"信任的设备",null,()->a.push(new Account.Devices(a)));
            gap(content,12);
        }else{
            add(content,primary(a.loginLabel(),ic_user,a::login));gap(content,12);
        }
        LinearLayout help=add(content,card(3));
        menu(help,ic_network,"服务器",a.sites.name()+" · "+a.api.origin,a::servers);
        menu(help,ic_book,"使用指南","连接屏幕、练习与常见问题",()->a.push(new Guide(a)));
        LinearLayout update=menu(help,ic_download,"检查更新","当前版本 "+Build.VERSION,()->{
            if(a.cast()!=null){a.message("请先结束放映，再更新应用");return;}
            if(a.sites.official())a.updates.check();
            else confirm("从幕间官方站检查更新","将访问 "+Build.ORIGIN+"，仅查询 Android 安装包版本，不发送本站账号和文稿。","继续检查",false,a.updates::check);
        });
        updateTag=badge("有新版",GREEN,LIME);
        update.addView(updateTag,update.getChildCount()-1,new LinearLayout.LayoutParams(AUTO,AUTO));
        updateHint();
        section(content,"放映偏好");
        LinearLayout settings=add(content,card(3));
        option(settings,"confirm","先确认屏幕","在手机确认后，电脑才会显示文稿");
        option(settings,"volume","音量键翻页","上键后退，下键前进");
        option(settings,"vibrate","翻页振动",null);
        option(settings,"left","左手操作",null);
        option(settings,"dark","深色讲稿",null);
        option(settings,"pause","隐藏画面时暂停计时",null);
        if(user!=null){
            gap(content,15);add(content,btn("退出登录",ic_exit,RED,WHITE,()->{
                if(a.cast()!=null){a.message("请先结束当前放映");return;}
                confirm("退出登录","下次使用个人库需要重新登录。","退出",true,
                        ()->perform(null,"/api/auth/logout",obj(),data->a.clearAccount()));
            }));
        }
        add(content,link("关于与许可",()->a.push(new Guide.About(a))));
    }
}
