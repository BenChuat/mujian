package cn.benchuat.mujian;

import android.graphics.*;
import android.os.SystemClock;
import android.view.*;
import java.util.*;
import java.util.function.*;
import org.json.*;
import static cn.benchuat.mujian.Api.obj;
import static cn.benchuat.mujian.Api.uid;

/** A slide, vector marks and laser points share normalized slide coordinates.
 * Local drafts remain visible until the committed stroke comes back. */
final class Stage extends View {
    interface Link {boolean ready(); boolean send(JSONObject p);}
    private final Controller a;
    private final Link link;
    private final IntConsumer turn;
    private final float density;
    private final Paint paint=new Paint(Paint.ANTI_ALIAS_FLAG|Paint.FILTER_BITMAP_FLAG);
    private final RectF frame=new RectF(),image=new RectF();
    private final ScaleGestureDetector pinch;
    private final GestureDetector doubleTap;
    private final LinkedHashMap<String,Stroke> committed=new LinkedHashMap<>(),drafts=new LinkedHashMap<>();
    private final Set<String> erased=new HashSet<>();
    private final ArrayDeque<Dot> trail=new ArrayDeque<>();
    private String src,gesture,eraseAck,lastView;
    private Bitmap slide;
    private boolean failed,active,scaled,move,viewQueued,sending;
    private boolean expiryScheduled;
    private final Runnable expireDrafts=()->{expiryScheduled=false;invalidate();};
    private int page=-1;
    private float zoom=1,cx=.5f,cy=.5f,startX,startY,prevX,prevY;
    private PointF last;
    private JSONArray packets;
    int tool; // 0 move, 1 laser, 2 pen, 3 eraser
    String ink="#E14042";
    float inkSize=.0045f;

    private static final class Dot{
        final PointF p;final String id;final long time;
        Dot(String id,PointF p){this.p=p;this.id=id;time=SystemClock.uptimeMillis();}
    }
    private static final class Stroke{
        String id,color;float width;int tint;
        final ArrayList<PointF> points=new ArrayList<>();
        long updated;
        Stroke(String id,String color,float width){
            this.id=id;this.color=color;this.width=width;tint=Color.parseColor(color);
        }
        Stroke(JSONObject line){
            this(line.optString("id"),line.optString("color","#D23435"),(float)line.optDouble("width",.0045));
            extend(line.optJSONArray("points"));
        }
        void extend(JSONArray data){
            if(data==null)return;
            for(int i=0;i<data.length()&&points.size()<8192;i++)points.add(at(data.optJSONArray(i)));
            updated=SystemClock.elapsedRealtime();
        }
        JSONObject packet(){
            JSONArray pts=new JSONArray();
            for(PointF point:points)pts.put(pair(point));
            return obj("id",id,"color",color,"width",width,"points",pts);
        }
    }
    Stage(Controller activity,IntConsumer step,Link connection){
        super(activity);a=activity;turn=step;link=connection;
        density=getResources().getDisplayMetrics().density;
        setBackgroundColor(0xff10201d);setFocusable(true);setClickable(true);
        setContentDescription(connection==null?"幻灯片，左右滑动翻页，双指缩放":"同步画面，可标注或缩放");
        pinch=new ScaleGestureDetector(a,new ScaleGestureDetector.SimpleOnScaleGestureListener(){
            @Override public boolean onScaleBegin(ScaleGestureDetector detector){
                scaled=true;return true;
            }
            @Override public boolean onScale(ScaleGestureDetector detector){
                scale(zoom*detector.getScaleFactor(),detector.getFocusX(),detector.getFocusY());return true;
            }
        });
        pinch.setQuickScaleEnabled(false);
        doubleTap=new GestureDetector(a,new GestureDetector.SimpleOnGestureListener(){
            @Override public boolean onDown(MotionEvent e){return true;}
            @Override public boolean onDoubleTap(MotionEvent e){
                if(tool==0&&slide!=null&&ready()){scaled=true;scale(zoom>1?1:2,e.getX(),e.getY());}
                return true;
            }
        });
    }
    private boolean ready(){return link==null||link.ready();}
    private static PointF at(JSONArray v){return new PointF((float)v.optDouble(0),(float)v.optDouble(1));}
    private static JSONArray pair(PointF p){return new JSONArray().put((Object)p.x).put((Object)p.y);}
    private static float limit(float v){return Math.max(0,Math.min(1,v));}
    private void bounds(){
        if(slide==null||getWidth()==0||getHeight()==0)return;
        float k=Math.min((float)getWidth()/slide.getWidth(),(float)getHeight()/slide.getHeight());
        float w=slide.getWidth()*k,h=slide.getHeight()*k;
        frame.set(0,0,w,h);frame.offset((getWidth()-w)/2,(getHeight()-h)/2);
        float x=frame.centerX()-cx*w*zoom,y=frame.centerY()-cy*h*zoom;
        image.set(x,y,x+w*zoom,y+h*zoom);
    }
    @Override protected void onSizeChanged(int w,int h,int oldW,int oldH){bounds();}
    private PointF coords(float x,float y){
        return new PointF(limit((x-image.left)/image.width()),limit((y-image.top)/image.height()));
    }
    private float x(PointF p){return image.left+p.x*image.width();}
    private float y(PointF p){return image.top+p.y*image.height();}
    void load(String path,int number,JSONArray lines){
        if(path.equals(src)&&!failed)return;
        cancel();clearAll();page=number;src=path;failed=false;slide=null;zoom=1;cx=cy=.5f;
        if(lines!=null)marks(lines);
        invalidate();
        a.api.bitmap(path,picture->{
            if(!path.equals(src))return;
            slide=picture;failed=picture==null;bounds();invalidate();
        });
    }
    void release(){src=null;slide=null;clearAll();cancel();}
    private void clearAll(){
        removeCallbacks(expireDrafts);expiryScheduled=false;
        lastView=eraseAck=null;
        committed.clear();drafts.clear();erased.clear();trail.clear();
    }
    private void marks(JSONArray all){
        committed.clear();
        for(int i=0;i<all.length();i++){
            Stroke line=new Stroke(all.optJSONObject(i));
            committed.put(line.id,line);drafts.remove(line.id);
        }
        invalidate();
    }
    void sync(JSONObject packet){
        if(packet.optInt("page")!=page)return;
        String ack=packet.optString("ack","");
        if(ack.equals(eraseAck)){erased.clear();eraseAck=null;}
        if(ack.equals(lastView))lastView=null;
        if(!active&&!viewQueued&&lastView==null){
            zoom=(float)packet.optDouble("zoom",1);cx=(float)packet.optDouble("cx",.5);
            cy=(float)packet.optDouble("cy",.5);bounds();
        }
        if(packet.has("lines"))marks(packet.optJSONArray("lines"));
        invalidate();
    }
    void resetDrafts(){
        cancel();drafts.clear();trail.clear();erased.clear();lastView=eraseAck=null;invalidate();
    }
    void packet(JSONObject packet){
        if(packet.optInt("page")!=page)return;
        String id=packet.optString("stroke_id");
        switch(packet.optString("type")){
            case "laser":
                String key=packet.optString("gesture","remote");
                JSONArray points=packet.optJSONArray("points");
                if(points!=null)for(int i=0;i<points.length();i++)laser(key,at(points.optJSONArray(i)));
                break;
            case "draft":
                JSONObject data=packet.optJSONObject("stroke");
                if(data==null||committed.containsKey(id))break;
                Stroke d=drafts.get(id);
                if(d==null){if(drafts.size()<14)drafts.put(id,new Stroke(data));}
                else d.extend(data.optJSONArray("points"));
                break;
            case "cancel":drafts.remove(id);break;
        }
        invalidate();
    }
    private void paint(Stroke d,Canvas c){
        if(erased.contains(d.id)||d.points.isEmpty())return;
        paint.setColor(d.tint);paint.setStyle(Paint.Style.STROKE);
        paint.setStrokeWidth(Math.max(2,d.width*image.width()));
        PointF start=d.points.get(0);
        if(d.points.size()==1){c.drawPoint(x(start),y(start),paint);return;}
        Path path=new Path();path.moveTo(x(start),y(start));
        for(int i=1;i<d.points.size()-1;i++){
            PointF p=d.points.get(i),q=d.points.get(i+1);
            path.quadTo(x(p),y(p),(x(p)+x(q))/2,(y(p)+y(q))/2);
        }
        PointF end=d.points.get(d.points.size()-1);
        path.lineTo(x(end),y(end));c.drawPath(path,paint);
    }

    private void laser(String id,PointF point){
        if(trail.size()>=128)trail.removeFirst();
        trail.add(new Dot(id,point));invalidate();
    }
    private void traces(Canvas canvas){
        final long now=SystemClock.uptimeMillis();
        while(!trail.isEmpty()&&now-trail.getFirst().time>780)trail.removeFirst();
        if(trail.isEmpty())return;
        Dot last=null;
        for(Dot dot:trail){
            if(last!=null&&dot.id.equals(last.id)){
                float t=limit(1-(now-dot.time)/780f);
                paint.setColor(0xffff4233);paint.setAlpha((int)(245*t*t));
                paint.setStrokeWidth((1.1f+2.6f*t)*density);
                canvas.drawLine(x(last.p),y(last.p),x(dot.p),y(dot.p),paint);
            }
            last=dot;
        }
        if(last!=null&&now-last.time<290){
            float power=limit(1-(now-last.time)/290f);
            paint.setStyle(Paint.Style.FILL);
            paint.setColor(0xffff4633);paint.setAlpha((int)(72*power));
            canvas.drawCircle(x(last.p),y(last.p),9*density,paint);
            paint.setAlpha((int)(255*power));canvas.drawCircle(x(last.p),y(last.p),4.5f*density,paint);
            paint.setColor(Color.WHITE);paint.setAlpha((int)(255*power));
            canvas.drawCircle(x(last.p),y(last.p),1.9f*density,paint);
        }
        postInvalidateOnAnimation();
    }
    @Override protected void onDraw(Canvas canvas){
        paint.setStyle(Paint.Style.FILL);paint.setColor(Color.WHITE);
        if(slide==null){
            paint.setTextAlign(Paint.Align.CENTER);paint.setTextSize(14*density);
            canvas.drawText(failed?"加载失败，点击重试":"正在载入幻灯片…",getWidth()/2f,getHeight()/2f,paint);
            return;
        }
        canvas.save();canvas.clipRect(frame);canvas.drawBitmap(slide,null,image,paint);
        paint.setStrokeJoin(Paint.Join.ROUND);paint.setStrokeCap(Paint.Cap.ROUND);
        for(Stroke d:committed.values())paint(d,canvas);
        long now=SystemClock.elapsedRealtime();
        Iterator<Stroke> iterator=drafts.values().iterator();
        while(iterator.hasNext()){
            Stroke d=iterator.next();
            if(!d.id.equals(gesture)&&now-d.updated>4500)iterator.remove();
            else paint(d,canvas);
        }
        if(!drafts.isEmpty()&&!expiryScheduled){
            expiryScheduled=true;
            postDelayed(expireDrafts,4600);
        }
        paint.setStyle(Paint.Style.STROKE);traces(canvas);canvas.restore();
    }
    private void scale(float factor,float x,float y){
        PointF focus=coords(x,y);float z=Math.min(8,Math.max(factor,1));
        setView(z,focus.x-(x-frame.centerX())/frame.width()/z,focus.y-(y-frame.centerY())/frame.height()/z);
    }
    void toggleZoom(){
        if(ready()&&slide!=null)setView(zoom>1?1:2,.5f,.5f);
    }
    private final Runnable viewUpdate=this::sendView;
    private void sendView(){
        viewQueued=false;
        if(link==null||!ready())return;
        lastView=uid();link.send(obj("type","view","id",lastView,"zoom",zoom,"cx",cx,"cy",cy));
    }
    private void setView(float z,float x,float y){
        zoom=z;float edge=.5f/z;
        cx=Math.max(edge,Math.min(1-edge,x));cy=Math.max(edge,Math.min(1-edge,y));
        bounds();invalidate();
        if(link!=null&&!viewQueued){viewQueued=true;postOnAnimation(viewUpdate);}
    }
    private static float distance(PointF p,PointF a,PointF b,float w,float h){
        float u=(p.x-a.x)*w,v=(p.y-a.y)*h;
        float dx=(b.x-a.x)*w,dy=(b.y-a.y)*h;
        float f=limit((dx*u+dy*v)/Math.max(.00001f,dx*dx+dy*dy));
        return (u-dx*f)*(u-dx*f)+(v-dy*f)*(v-dy*f);
    }
    private void erase(PointF point){
        float w=image.width(),h=image.height();
        for(Stroke d:committed.values()){
            if(erased.contains(d.id)||d.points.isEmpty())continue;
            float r=13*density+d.width*w*.5f;
            PointF prev=d.points.get(0);
            for(PointF p:d.points){
                if(distance(p,last,point,w,h)<=r*r||distance(point,prev,p,w,h)<=r*r||
                        crosses(prev,p,last,point)){
                    erased.add(d.id);break;
                }
                prev=p;
            }
        }
    }
    private static float cross(PointF a,PointF b,PointF c){
        return (b.x-a.x)*(c.y-a.y)-(b.y-a.y)*(c.x-a.x);
    }
    private static boolean crosses(PointF a,PointF b,PointF c,PointF d){
        return cross(a,b,c)*cross(a,b,d)<0&&cross(c,d,a)*cross(c,d,b)<0;
    }
    private final Runnable batch=()->flush(false);
    private void flush(boolean release){
        sending=false;removeCallbacks(batch);
        if(gesture==null||link==null)return;
        if(tool==1){
            if(packets.length()==0)packets.put(pair(last));
            link.send(obj("type","laser","page",page,"gesture",gesture,"packet",uid(),"points",packets,"released",release));
        }else if(tool==2&&!release&&packets.length()>0){
            link.send(obj("type","draft","page",page,"stroke_id",gesture,"points",packets,"color",ink,"width",inkSize));
        }
        packets=new JSONArray();
    }
    private void sample(PointF p){
        if(tool==1||tool==2){
            if(tool==1)laser(gesture,p);
            else{
                Stroke draft=drafts.get(gesture);
                if(draft==null||draft.points.size()>=8192)return;
                draft.updated=SystemClock.elapsedRealtime();draft.points.add(p);
            }
            packets.put(pair(p));
            if(packets.length()>=16)flush(false);
            else if(!sending){sending=true;postOnAnimation(batch);}
        }else if(tool==3)erase(p);
        last=p;invalidate();
    }

    private void finish(float x,float y){
        if(gesture!=null&&link!=null){
            if(tool==1||tool==2){
                flush(true);
                Stroke d=drafts.get(gesture);
                if(tool==2&&d!=null)link.send(obj("type","ink","id",uid(),"page",page,"stroke",d.packet()));
            }else if(tool==3&&!erased.isEmpty()){
                eraseAck=uid();
                link.send(obj("type","erase","id",eraseAck,"page",page,"ids",new JSONArray(erased)));
            }
        }else if(move&&!scaled&&zoom==1&&Math.abs(x-startX)>48*density&&Math.abs(x-startX)>Math.abs(y-startY)*1.6){
            turn.accept(x<startX?1:-1);
        }
        gesture=null;move=false;active=false;invalidate();
    }
    void cancel(){
        if(gesture!=null&&link!=null){
            if(tool==2){drafts.remove(gesture);link.send(obj("type","cancel","stroke_id",gesture,"page",page));}
            if(tool==1&&last!=null)flush(true);
        }
        if(eraseAck==null)erased.clear();
        removeCallbacks(batch);removeCallbacks(viewUpdate);viewQueued=sending=false;
        active=move=false;gesture=null;invalidate();
    }
    @Override public boolean performClick(){
        super.performClick();
        if(failed&&src!=null){
            String path=src;failed=false;invalidate();
            a.api.bitmap(path,b->{if(path.equals(src)){slide=b;failed=b==null;bounds();invalidate();}});
        }
        return true;
    }
    @Override public boolean onTouchEvent(MotionEvent e){
        int kind=e.getActionMasked();float x=e.getX(),y=e.getY();
        if(kind==MotionEvent.ACTION_CANCEL){cancel();return true;}
        if(failed){if(kind==MotionEvent.ACTION_UP)performClick();return true;}
        if(slide==null||!ready()){cancel();return true;}
        if(kind==MotionEvent.ACTION_DOWN){
            getParent().requestDisallowInterceptTouchEvent(true);scaled=false;active=true;
            startX=prevX=x;startY=prevY=y;
            if(link==null||tool==0)move=true;
            else if(frame.contains(x,y)){
                gesture=uid();packets=new JSONArray();last=coords(x,y);
                if(tool==2)drafts.put(gesture,new Stroke(gesture,ink,inkSize));
                sample(last);
            }
        }
        if(kind==MotionEvent.ACTION_POINTER_DOWN){cancel();scaled=true;active=true;}
        if(tool==0)doubleTap.onTouchEvent(e);
        pinch.onTouchEvent(e);
        if(kind==MotionEvent.ACTION_MOVE&&!scaled){
            if(gesture!=null){
                for(int i=0;i<e.getHistorySize();i++)sample(coords(e.getHistoricalX(i),e.getHistoricalY(i)));
                sample(coords(x,y));
            }else if(move&&zoom>1)setView(zoom,cx-(x-prevX)/image.width(),cy-(y-prevY)/image.height());
            prevX=x;prevY=y;
        }
        if(kind==MotionEvent.ACTION_UP){
            if(gesture!=null&&(x!=prevX||y!=prevY))sample(coords(x,y));
            finish(x,y);performClick();
        }
        return true;
    }
}
