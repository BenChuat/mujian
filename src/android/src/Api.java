package cn.benchuat.mujian;

import android.content.Context;
import android.content.SharedPreferences;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.net.Uri;
import android.os.Handler;
import android.os.Looper;
import android.util.LruCache;
import org.json.*;
import okhttp3.*;
import java.io.*;
import java.util.*;
import java.util.concurrent.*;
import java.util.function.Consumer;

/** The Android client accepts data, never a page or a navigation target. */
final class Api implements CookieJar {
    interface Failure {void fail(int code, String message);}
    static final MediaType JSON=MediaType.get("application/json; charset=utf-8");
    final String origin;
    private final HttpUrl ORIGIN;
    private static final String[] NAMES={"ppt_session","ppt_profile_setup","mj_cast_host"};
    private final SharedPreferences prefs;
    private final Handler main=new Handler(Looper.getMainLooper());
    private final OkHttpClient http, reads, socket;
    private final ExecutorService images=Executors.newFixedThreadPool(3);
    private final Map<String,List<Consumer<Bitmap>>> pending=new HashMap<>();
    private final LruCache<String,Bitmap> cache=new LruCache<String,Bitmap>(
            (int)Math.min(32000000,Runtime.getRuntime().maxMemory()/6)){
        @Override protected int sizeOf(String key,Bitmap bmp){return bmp.getAllocationByteCount();}
    };
    private final Context context;
    private volatile int epoch;
    private volatile boolean closed;

    Api(Context c,String address){
        if(!address.equals(SiteAddress.parse(address,false)))throw new IllegalArgumentException("Invalid site");
        origin=address;ORIGIN=HttpUrl.get(origin);
        context=c.getApplicationContext();
        prefs=context.getSharedPreferences(SiteAddress.key("native_session",origin),Context.MODE_PRIVATE);
        if(Build.ORIGIN.equals(origin))migrate();
        http=new OkHttpClient.Builder().cookieJar(this).followRedirects(false).followSslRedirects(false)
                .connectionPool(new ConnectionPool(4,3,TimeUnit.SECONDS))
                .connectTimeout(10,TimeUnit.SECONDS).readTimeout(30,TimeUnit.SECONDS)
                .callTimeout(45,TimeUnit.SECONDS).retryOnConnectionFailure(false).build();
        // A pooled connection may have expired while Android was suspended.
        // Retry idempotent reads only. Never repeat a form, upload or click.
        reads=http.newBuilder().retryOnConnectionFailure(true).build();
        socket=http.newBuilder().pingInterval(12,TimeUnit.SECONDS).build();
    }
    // Only upgrades from 1.x have a legacy cookie store. Never initialize a
    // rendering surface. A missing system provider must not stop the app.
    private void migrate(){
        if(prefs.getBoolean("migrated",false))return;
        SharedPreferences.Editor changes=prefs.edit().putBoolean("migrated",true);
        if(new File(context.getDataDir(),"app_webview").exists()){
            try{
                android.webkit.CookieManager legacy=android.webkit.CookieManager.getInstance();
                String previous=legacy.getCookie(Build.ORIGIN+"/");
                if(previous!=null)for(String field:previous.split(";")){
                    int split=field.indexOf('=');
                    if(split<1)continue;
                    String name=field.substring(0,split).trim(), value=field.substring(split+1).trim();
                    if(name.equals("mj_android_prefs"))importPreferences(Uri.decode(value));
                    if(Arrays.asList(NAMES).contains(name)&&value.matches("[a-zA-Z0-9_-]{32,96}")){
                        // Server-side session expiry always takes precedence.
                        long life=name.equals(NAMES[0])?604800L:name.equals(NAMES[1])?1800L:86400L;
                        changes.putString(name,value).putLong(name+"Until",System.currentTimeMillis()+1000*life);
                    }
                }
                changes.apply();
                legacy.removeAllCookies(null);
                return;
            }catch(RuntimeException|LinkageError ignored){}
        }
        changes.apply();
    }
    private void importPreferences(String json){
        try{
            JSONObject p=new JSONObject(json);
            SharedPreferences.Editor e=context.getSharedPreferences("controls",0).edit();
            for(String k:new String[]{"confirm","volume","vibrate","left","dark","pause"}){
                if(p.opt(k) instanceof Boolean)e.putBoolean(k,p.getBoolean(k));
            }
            e.putInt("font",Math.max(15,Math.min(41,p.optInt("font",21)))).apply();
        }catch(JSONException ignored){}
    }
    static JSONObject obj(Object... fields){
        JSONObject data=new JSONObject();
        try{
            for(int i=0;i<fields.length;i+=2)data.put((String)fields[i],fields[i+1]);
        }catch(JSONException e){throw new IllegalArgumentException(e);}
        return data;
    }
    static String uid(){return UUID.randomUUID().toString().replace("-","");}
    boolean has(String name){return prefs.getLong(name+"Until",0)>System.currentTimeMillis();}
    @Override public synchronized List<Cookie> loadForRequest(HttpUrl url){
        ArrayList<Cookie> values=new ArrayList<>();
        if(url.host().equals(ORIGIN.host())&&url.port()==ORIGIN.port()&&url.scheme().equals(ORIGIN.scheme())){
            for(String name:NAMES)if(has(name)){
                Cookie.Builder b=new Cookie.Builder().name(name).value(prefs.getString(name,""))
                        .hostOnlyDomain(url.host()).path("/").httpOnly();
                if(url.isHttps())b.secure();
                values.add(b.build());
            }
        }
        return values;
    }
    @Override public synchronized void saveFromResponse(HttpUrl url,List<Cookie> cookies){
        if(!url.host().equals(ORIGIN.host())||url.port()!=ORIGIN.port()||!url.scheme().equals(ORIGIN.scheme())||closed)return;
        SharedPreferences.Editor changes=prefs.edit();
        for(Cookie c:cookies)if(Arrays.asList(NAMES).contains(c.name())){
            if(c.expiresAt()<=System.currentTimeMillis()||c.value().isEmpty())
                changes.remove(c.name()).remove(c.name()+"Until");
            else changes.putString(c.name(),c.value()).putLong(c.name()+"Until",c.expiresAt());
        }
        changes.apply();
    }
    String cookies(){
        StringBuilder b=new StringBuilder();
        for(Cookie c:loadForRequest(ORIGIN)){
            if(b.length()>0)b.append("; ");
            b.append(c.name()).append('=').append(c.value());
        }
        return b.toString();
    }
    private Request.Builder request(String path){
        if(!path.startsWith("/")||path.startsWith("//")||path.contains("\\"))
            throw new IllegalArgumentException("Unexpected resource path");
        return new Request.Builder().url(origin+path).header("Origin",origin)
                .header("User-Agent","MujianAndroid/"+Build.VERSION);
    }
    WebSocket connect(String id,WebSocketListener listener){
        return socket.newWebSocket(request("/ws/cast/"+id+"/host").build(),listener);
    }
    void get(String path,Consumer<JSONObject> ok,Failure fail){call("GET",path,null,ok,fail);}
    void post(String path,JSONObject data,Consumer<JSONObject> ok,Failure fail){call("POST",path,data,ok,fail);}
    void delete(String path,Consumer<JSONObject> ok,Failure fail){call("DELETE",path,null,ok,fail);}
    private void call(String method,String path,JSONObject data,Consumer<JSONObject> ok,Failure fail){
        if(closed)return;
        if(path==null||!path.startsWith("/")||path.startsWith("//")||path.contains("\\")){
            fail.fail(0,"站点返回了无效的资源地址");return;
        }
        int run=epoch;
        String json=data==null?null:data.toString();
        // Android's JSON writer escapes / as \/ . Light avatars can contain
        // 80k such Base64 characters, pushing a 128px image over 96 KiB.
        // Only compact the Base64 field. Leave other form fields untouched.
        JSONObject avatar=data==null?null:data.optJSONObject("avatar");
        if(avatar!=null){
            String field=JSONObject.quote(avatar.optString("data"));
            json=json.replace(field,field.replace("\\/","/"));
        }
        RequestBody body=json==null?null:RequestBody.create(json,JSON);
        Request req=request(path).header("Accept","application/json").method(method,body).build();
        ("GET".equals(method)?reads:http).newCall(req).enqueue(new Callback(){
            void error(int code,String text){
                main.post(()->{if(!closed&&run==epoch)fail.fail(code,text);});
            }
            @Override public void onFailure(Call call,IOException ex){
                error(0,"连接不到幕间，请检查网络后重试");
            }
            @Override public void onResponse(Call call,Response response){
                try(Response r=response){
                    ResponseBody raw=r.body();
                    if(raw==null||raw.contentType()==null||!"json".equals(raw.contentType().subtype())){
                        error(r.code(),"服务暂时不可用，请稍后重试");return;
                    }
                    if(raw.contentLength()>8388608L||raw.source().request(8388609L)){
                        error(0,"返回内容过大，请与站点管理员联系");return;
                    }
                    String text=raw.string().trim();
                    JSONObject result=text.startsWith("[")?obj("items",new JSONArray(text)):new JSONObject(text);
                    if(!r.isSuccessful()){
                        Object detail=result.opt("detail");
                        error(r.code(),detail instanceof String?(String)detail:"未能完成操作，请稍后重试");
                    }else main.post(()->{if(!closed&&run==epoch)ok.accept(result);});
                }catch(Exception e){error(0,"暂时无法读取数据，请重试");}
            }
        });
    }

    // Bounded memory only. Requests for the same slide share a decode and
    // callbacks from the previous account are discarded, including cache hits.
    void bitmap(String path,Consumer<Bitmap> receive){
        if(closed||path==null||path.isEmpty())return;
        Bitmap hit=cache.get(path);
        if(hit!=null){receive.accept(hit);return;}
        List<Consumer<Bitmap>> callbacks=pending.get(path);
        if(callbacks!=null){callbacks.add(receive);return;}
        callbacks=new ArrayList<>();
        callbacks.add(receive);pending.put(path,callbacks);
        int run=epoch;
        images.execute(()->{
            if(closed||run!=epoch)return;
            Bitmap picture=null;
            try{
                if(path.startsWith("demo/")){
                    int index=Integer.parseInt(path.substring(5));
                    picture=BitmapFactory.decodeResource(context.getResources(),
                            new int[]{R.drawable.forest1,R.drawable.forest2,R.drawable.forest3}[index-1]);
                }else{
                    try(Response r=reads.newCall(request(path).header("Accept","image/*").build()).execute()){
                        ResponseBody raw=r.body();
                        if(r.isSuccessful()&&raw!=null&&raw.contentType()!=null&&"image".equals(raw.contentType().type())){
                            picture=BitmapFactory.decodeStream(raw.byteStream());
                        }
                    }
                }
            }catch(Exception|OutOfMemoryError ignored){}
            Bitmap image=picture;
            main.post(()->{
                if(closed||run!=epoch)return;
                if(image!=null)cache.put(path,image);
                List<Consumer<Bitmap>> list=pending.remove(path);
                if(list!=null)for(Consumer<Bitmap> cb:list)cb.accept(image);
            });
        });
    }
    void trim(){cache.evictAll();}
    void invalidate(){
        epoch++;
        pending.clear();trim();
        http.dispatcher().cancelAll();
    }
    void logout(){
        invalidate();
        prefs.edit().clear().putBoolean("migrated",true).apply();
    }
    void close(){
        closed=true;invalidate();images.shutdownNow();http.connectionPool().evictAll();
    }
}
