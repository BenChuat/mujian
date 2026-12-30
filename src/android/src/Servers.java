package cn.benchuat.mujian;

import android.text.InputType;
import android.view.View;
import android.widget.*;
import java.io.IOException;
import java.util.List;
import java.util.concurrent.TimeUnit;
import org.json.JSONObject;
import okhttp3.*;
import static cn.benchuat.mujian.R.drawable.*;

/** A scan only fills in an address. No network request until the user accepts the address. */
final class Servers extends Page {
    private final boolean first;
    private final OkHttpClient publicClient=new OkHttpClient.Builder()
            .cookieJar(CookieJar.NO_COOKIES).followRedirects(false).followSslRedirects(false)
            .connectTimeout(5,TimeUnit.SECONDS).callTimeout(9,TimeUnit.SECONDS)
            .retryOnConnectionFailure(false).build();
    private Call checking;
    private EditText address;
    private TextView feedback,verify;
    private String typed="";
    Servers(Controller a,boolean first){super(a);this.first=first;}

    @Override View build(){
        LinearLayout body=pad(col(),narrow(),first?30:10,narrow(),28);
        if(first){
            LinearLayout heading=add(body,row());
            ImageView logo=add(heading,new ImageView(a),50,50);
            logo.setBackground(bg(GREEN,16));logo.setImageResource(mark);gap(heading,13);
            grow(heading,text("幕间",24,INK,true));add(heading,badge("Android  "+Build.VERSION,GREEN,PALE),AUTO,AUTO);
            gap(body,24);add(body,title("选择服务器"));gap(body,6);
            add(body,sub("你可以使用幕间官方站，也可以连接学校、团队或自己部署的站点。"));gap(body,17);
        }
        LinearLayout official=add(body,pad(col(),17,17));official.setBackground(bg(GREEN,24));
        LinearLayout head=add(official,row());grow(head,text("幕间官方站",19,WHITE,true));
        if(a.sites.official())add(head,badge("使用中",GREEN,LIME),AUTO,AUTO);
        gap(official,5);add(official,text(Build.ORIGIN,14,0xffcef0dc,false));
        if(!a.sites.official()){
            gap(official,16);add(official,btn(first?"使用官方站":"切换到官方站",ic_go,GREEN,LIME,
                    ()->{if(first)a.switchSite(Build.ORIGIN,null);else confirmSite(Build.ORIGIN,null);}));
        }
        List<String> saved=a.sites.saved();
        if(!saved.isEmpty()){
            section(body,"已连接过的站点");
            LinearLayout list=add(body,card(4));
            for(String url:saved){
                boolean on=url.equals(a.api.origin);
                LinearLayout line=menu(list,on?ic_check:ic_network,(on?"使用中 · ":"")+a.sites.name(url),
                        url,on?GREEN:INK,on?null:()->confirmSite(url,null));
                if(!on)add(line,action("移除此站点",ic_trash,MUTED,CLEAR,()->confirm("移除站点",
                        "将删除本机保存的 "+url+" 登录信息和偏好。站点里的账号与文稿会保留。",
                        "移除",true,()->{a.sites.forget(url);typed=val(address);redraw();})),44,44);
            }
        }
        section(body,first?"自建服务器":"连接其他服务器");
        LinearLayout panel=add(body,card(16));
        add(panel,sub("在网站「手机连接码」页面扫码，也可粘贴站点地址。"));gap(panel,12);
        add(panel,soft("扫码连接",ic_camera,a::scan));gap(panel,10);
        address=add(panel,field("https://slides.example.org",InputType.TYPE_CLASS_TEXT|
                InputType.TYPE_TEXT_VARIATION_URI|InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS));
        address.setContentDescription("服务器地址");address.setText(typed);
        address.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
        address.setFilters(new android.text.InputFilter[]{new android.text.InputFilter.LengthFilter(320)});
        done(address,this::inspect);gap(panel,10);
        verify=add(panel,primary("检查地址",ic_network,this::inspect));
        feedback=add(panel,pad(sub(""),1,10,1,0));feedback.setVisibility(View.GONE);
        if(checking!=null)progress(true);
        gap(body,14);
        add(body,pad(sub("各站点的账号、文稿与记录相互独立。请只在信任的站点登录。"),4,0));
        if(first){
            gap(body,10);add(body,link("暂不连接，试用离线练习",()->Reader.demo(a)));
            return scroll(body);
        }
        return page("服务器",body);
    }
    private void message(String text,boolean error){
        feedback.setVisibility(View.VISIBLE);feedback.setText(text);feedback.setTextColor(error?RED:GREEN);
        feedback.post(()->feedback.requestRectangleOnScreen(new android.graphics.Rect(0,0,feedback.getWidth(),feedback.getHeight())));
    }
    private void progress(boolean on){
        enable(address,!on);enable(verify,!on);verify.setText(on?"正在检查…":"检查地址");
        feedback.setVisibility(View.GONE);
    }
    void scanned(String raw){
        String url=SiteAddress.parse(raw,true);
        if(url==null){message("请使用站点「手机连接码」页面的二维码。",true);return;}
        cancel();typed=url;address.setText(url);
        message("已识别地址。请先核对域名，再点「检查地址」。",false);
    }
    private void cancel(){
        if(checking!=null){checking.cancel();checking=null;progress(false);}
    }
    private void inspect(){
        if(checking!=null)return;
        a.keyboardOff();
        String url=SiteAddress.parse(val(address),false);
        if(url==null){message("请输入完整的 HTTPS 站点地址，不要包含账号、参数或文件路径。",true);return;}
        if(a.sites.selected()&&url.equals(a.api.origin)){message("正在使用这个站点。",false);return;}
        if(Build.ORIGIN.equals(url)){confirmSite(url,null);return;}
        typed=url;address.setText(url);progress(true);
        try{
            Request req=new Request.Builder().url(url+"/api/instance").header("Accept","application/json").build();
            checking=publicClient.newCall(req);
            checking.enqueue(new Callback(){
                private void finish(Call call,JSONObject meta,String error){
                    main.post(()->{
                        if(call!=checking||!here())return;
                        checking=null;progress(false);
                        if(meta==null)message(error,true);
                        else if(a.foreground)confirmSite(url,meta);
                        else message("站点可连接，请重新检查并确认。",false);
                    });
                }
                @Override public void onFailure(Call c,IOException e){
                    finish(c,null,"连接失败。请检查网络、端口和 HTTPS 证书。");
                }
                @Override public void onResponse(Call c,Response response){
                    String error="这个地址没有返回兼容的幕间服务，请核对网址与站点版本。";
                    try(Response r=response){
                        ResponseBody b=r.body();
                        if(r.code()!=200||b==null||b.contentType()==null||!"json".equals(b.contentType().subtype())
                                ||b.contentLength()>16384||b.source().request(16385)){finish(c,null,error);return;}
                        JSONObject raw=new JSONObject(b.string());
                        if(!url.equals(raw.optString("origin")))error="站点公布的地址不同，请联系管理员核对站点公开网址。";
                        finish(c,SiteBook.validate(url,raw),error);
                    }catch(Exception e){finish(c,null,error);}
                }
            });
        }catch(IllegalArgumentException invalid){
            checking=null;progress(false);message("无法识别这个网址。",true);
        }
    }
    private void confirmSite(String url,JSONObject info){
        String name=info==null?a.sites.name(url):info.optString("name");
        Sheet s=new Sheet(Build.ORIGIN.equals(url)?"使用官方站":"连接自建服务器");
        add(s.body,text(name,18,INK,true));gap(s.body,6);
        TextView host=add(s.body,pad(text(url,15,GREEN,true),12,12));host.setBackground(bg(PALE,14));host.setTextIsSelectable(true);
        gap(s.body,12);s.describe("请核对上方域名。登录和上传的内容仅发送到所选站点，已有账号与文稿不会迁移。");
        s.apply("确认连接",ic_check,()->a.switchSite(url,info));s.show();
    }
    @Override void layout(){typed=val(address);super.layout();}
    @Override void hide(){cancel();}
    @Override void close(){cancel();publicClient.connectionPool().evictAll();super.close();}
}
