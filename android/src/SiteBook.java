package cn.benchuat.mujian;

import android.content.Context;
import android.content.SharedPreferences;
import java.io.File;
import java.util.ArrayList;
import java.util.Iterator;
import org.json.*;
import static cn.benchuat.mujian.Api.obj;

/** Only public site names, origins and feature flags. No credentials in this file. */
final class SiteBook {
    private final Context context;
    private final SharedPreferences store;
    private final JSONObject sites;
    private final String current;
    SiteBook(Context c){
        context=c.getApplicationContext();store=context.getSharedPreferences("servers",0);
        // The 1.x/2.0 clients were exclusively bound to the official instance.
        if(!store.contains("initialized")){
            boolean upgrade=context.getSharedPreferences("native_session",0).contains("migrated")||
                    new File(context.getDataDir(),"app_webview").isDirectory();
            SharedPreferences.Editor e=store.edit().putBoolean("initialized",true);
            if(upgrade)e.putString("current",Build.ORIGIN);
            e.apply();
        }
        JSONObject parsed;
        try{parsed=new JSONObject(store.getString("saved","{}"));}
        catch(JSONException e){parsed=obj();}
        sites=parsed;
        String url=SiteAddress.parse(store.getString("current",""),false);
        current=(url!=null&&(Build.ORIGIN.equals(url)||sites.has(url)))?url:null;
    }
    boolean selected(){return current!=null;}
    boolean official(){return Build.ORIGIN.equals(current);}
    String origin(){return current==null?Build.ORIGIN:current;}
    String name(){return name(origin());}
    String name(String url){
        if(Build.ORIGIN.equals(url))return "幕间官方站";
        JSONObject info=sites.optJSONObject(url);
        return info==null?"自建服务器":info.optString("name","自建服务器");
    }
    boolean capable(String key){
        JSONObject site=sites.optJSONObject(origin());
        JSONObject caps=site==null?null:site.optJSONObject("capabilities");
        return caps==null?official():caps.optBoolean(key,official());
    }
    static JSONObject validate(String url,JSONObject data){
        if(!"mujian".equals(data.optString("product"))||data.optInt("protocol",-1)!=1
                ||!url.equals(data.optString("origin")))return null;
        String name=data.optString("name","").trim();
        JSONObject caps=data.optJSONObject("capabilities");
        if(name.isEmpty()||name.codePointCount(0,name.length())>32||name.matches("(?s).*[\\p{Cntrl}\\p{Cf}].*")
                ||caps==null||!caps.optBoolean("native")||!caps.optBoolean("cast"))return null;
        return obj("name",name,"capabilities",obj("gallery",caps.optBoolean("gallery"),
                "mail",caps.optBoolean("mail"),"registration",caps.optBoolean("registration")&&caps.optBoolean("mail")));
    }
    private void put(String url,JSONObject info){
        try{sites.put(url,info);}catch(JSONException e){throw new AssertionError(e);}
    }
    void refresh(JSONObject description){
        if(!selected()||description==null)return;
        JSONObject next=validate(origin(),description);
        if(next==null||next.toString().equals(sites.optString(origin())))return;
        put(origin(),next);
        store.edit().putString("saved",sites.toString()).apply();
    }
    boolean select(String url,JSONObject info){
        if(url==null||!url.equals(SiteAddress.parse(url,false)))return false;
        if(!Build.ORIGIN.equals(url)&&info==null&&!sites.has(url))return false;
        if(info!=null)put(url,info);
        return store.edit().putString("saved",sites.toString()).putString("current",url).commit();
    }
    ArrayList<String> saved(){
        ArrayList<String> names=new ArrayList<>();
        for(Iterator<String> it=sites.keys();it.hasNext();){
            String url=it.next();
            if(!Build.ORIGIN.equals(url)&&url.equals(SiteAddress.parse(url,false)))names.add(url);
        }
        return names;
    }
    void forget(String url){
        if(url.equals(current)||!saved().contains(url))return;
        sites.remove(url);
        for(String key:new String[]{"native_session","controls"})context.deleteSharedPreferences(SiteAddress.key(key,url));
        store.edit().putString("saved",sites.toString()).apply();
    }
}
