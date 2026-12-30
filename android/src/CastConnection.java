package cn.benchuat.mujian;

import android.os.SystemClock;
import java.util.concurrent.ThreadLocalRandom;
import okhttp3.*;
import org.json.*;
import static cn.benchuat.mujian.Api.obj;

/** One socket per foreground remote. Never replay an ambiguous page turn. */
final class CastConnection {
    private final Live ui;
    private final String id;
    private WebSocket socket;
    private int failures,seq,low;
    private String ping,awaiting;
    private long sent,opened,lastPong,ackBy,received;
    private boolean waiting;
    boolean online,alarm;
    int nas=-1,remote=-1;
    CastConnection(Live ui,String id){this.ui=ui;this.id=id;}
    static long now(){return SystemClock.elapsedRealtime();}
    void resume(){
        ui.main.removeCallbacks(suspend);
        if(socket==null)connect();
        else if(online){send(obj("type","sync"));measure();}
    }
    void pause(){ui.main.removeCallbacks(suspend);ui.main.postDelayed(suspend,15000);}
    private final Runnable suspend=this::stopIfHidden;
    private void stopIfHidden(){if(!ui.a.foreground)stop();}
    private final Runnable retry=this::connect;
    private void connect(){
        ui.main.removeCallbacks(retry);
        if(socket!=null||!ui.here()||!ui.a.foreground)return;
        opened=now();received=opened;
        socket=ui.a.api.connect(id,new WebSocketListener(){
            @Override public void onMessage(WebSocket ws,String message){
                try{
                    JSONObject m=new JSONObject(message);
                    ui.main.post(()->{if(ws==socket&&ui.here())accept(m);});
                }catch(JSONException e){lost(ws,0);}
            }
            @Override public void onFailure(WebSocket ws,Throwable t,Response response){lost(ws,0);}
            @Override public void onClosing(WebSocket ws,int code,String reason){
                ws.close(1000,null);lost(ws,code);
            }
            @Override public void onClosed(WebSocket ws,int code,String reason){lost(ws,code);}
        });
    }
    private void lost(WebSocket ws,int code){
        ui.main.post(()->{
            if(ws!=socket||!ui.here())return;
            if(code==4003||code==4002){
                stop();ui.unavailable(code==4002?"另一台控制器已接入":"放映已经结束或登录已失效");
            }else reconnect();
        });
    }
    void stop(){
        ui.main.removeCallbacks(retry);ui.main.removeCallbacks(suspend);
        WebSocket previous=socket;socket=null;online=waiting=false;awaiting=ping=null;
        if(previous!=null)previous.close(1000,"");
    }
    private void reconnect(){
        stop();
        if(!ui.here())return;
        ui.disconnected();
        int delay=Math.min(6500,280<<Math.min(5,failures++));
        if(ui.a.foreground)ui.main.postDelayed(retry,delay+ThreadLocalRandom.current().nextInt(170));
    }
    private void measure(){
        ping=Api.uid();sent=now();remote=-1;waiting=send(obj("type","ping","id",ping));
    }
    private void accept(JSONObject packet){
        String type=packet.optString("type");received=now();
        if("ping".equals(type)){send(obj("type","echo","id",packet.optString("id")));return;}
        if("pong".equals(type)||"echo".equals(type)){
            if(ping==null||!ping.equals(packet.optString("id")))return;
            int ms=(int)Math.max(1,received-sent);
            if("pong".equals(type)){nas=ms;waiting=false;lastPong=received;}else remote=ms;
            if(remote>=0||!ui.connected()){
                if(ms>=250){alarm=true;low=0;}
                else if(ms>=180)low=0;
                else if(++low>=2)alarm=false;
            }
            ui.meter();return;
        }
        if("frame".equals(type)){
            boolean fresh=!online;
            online=true;failures=0;
            if(packet.has("pages")||seq!=packet.optInt("seq")||
                (awaiting!=null&&awaiting.equals(packet.optString("ack"))))awaiting=null;
            seq=packet.optInt("seq");
            if(fresh){lastPong=received;measure();}
        }
        if("error".equals(type)){awaiting=null;send(obj("type","sync"));}
        ui.receive(packet);
    }
    void tick(){
        long t=now();
        if(socket==null||!ui.a.foreground)return;
        if(!online){
            if(t-opened>12500)reconnect();
            return;
        }
        if((awaiting!=null&&t>ackBy)||t-received>16000||(waiting&&t-lastPong>10500)){
            reconnect();return;
        }
        if(!waiting&&t-sent>=4000)measure();
    }
    boolean busy(){return awaiting!=null;}
    boolean send(JSONObject m){
        if(socket==null||!online)return false;
        String type=m.optString("type");
        if(socket.queueSize()>96000&&("laser".equals(type)||"draft".equals(type)))return false;
        try{m.put("seq",seq);}catch(JSONException e){return false;}
        return socket.send(m.toString());
    }
    boolean turn(int page){
        String key=Api.uid();
        if(awaiting!=null||!send(obj("type","navigate","id",key,"to",page)))return false;
        awaiting=key;ackBy=now()+Math.max(1600,Math.min(5000,Math.max(nas,remote)*4L));
        return true;
    }
}
