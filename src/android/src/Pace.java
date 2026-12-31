package cn.benchuat.mujian;

import android.content.res.ColorStateList;
import android.net.Uri;
import android.text.*;
import android.view.*;
import android.widget.*;
import java.text.SimpleDateFormat;
import java.util.*;
import java.util.function.Consumer;
import org.json.*;
import static cn.benchuat.mujian.Api.obj;
import static cn.benchuat.mujian.R.drawable.*;
import static cn.benchuat.mujian.PaceModel.sum;

/** Native private pacing panel. Only presenter screens instantiate this class. */
final class Pace extends Ui {
    private final Page owner;
    private final String path;
    private final int count;
    private final Runnable refresh;
    private long[] targets=new long[0];
    private boolean local;
    private int revision,recapId;
    private LinearLayout band;
    private TextView cue;
    private ProgressBar meter;
    private int lastState;
    private String lastCaption="";
    private long lastPage,lastSecond=-1,lastDrift;
    private String comparisonId="";

    Pace(Page owner,String deck,int count,Runnable refresh){
        super(owner.a);this.owner=owner;this.count=count;this.refresh=refresh;
        path=deck==null?null:"/api/practice/library/"+Uri.encode(deck)+"/pace";
        local=path==null;
    }
    private long[] values(JSONArray array){
        if(array==null||array.length()!=count)return new long[0];
        long[] values=new long[count];
        for(int i=0;i<count;i++)values[i]=array.optLong(i,-1);
        return values;
    }
    private void readPlan(JSONObject data){
        long[] plan=values(data.optJSONArray("targets"));
        for(long ms:plan)if(ms<1000||ms>86400000)return;
        targets=plan;lastSecond=-1;
    }
    void load(){
        if(local)return;
        int sequence=++revision;
        a.api.get(path,data->{
            if(sequence!=revision||!owner.here())return;
            readPlan(data);refresh.run();
        },(code,message)->{});
    }
    private void history(String current,String compare,Consumer<JSONObject> ok,Runnable unavailable){
        if(path==null){ok.accept(obj());return;}
        a.api.get(path+"?history=1&current="+Uri.encode(current)+"&compare="+Uri.encode(compare),data->{
            if(owner.here())ok.accept(data);
        },(code,msg)->{if(owner.here())unavailable.run();});
    }
    private static String describe(JSONObject entry){
        return new SimpleDateFormat("MM/dd HH:mm:ss",Locale.CHINA).format(new Date(entry.optLong("created")*1000))
            +" · "+(entry.optBoolean("practice")?"练习":"放映")+" · "+duration(entry.optLong("total"));
    }
    private static String mark(long ms){return ms<0?duration(-ms):time(ms+999);}
    private static String delta(long ms){
        if(ms==0)return "持平";
        return (ms>0?"多用 ":"少用 ")+duration(Math.abs(ms));
    }
    void attach(LinearLayout parent,Runnable before){
        lastState=-2;lastSecond=-1;
        band=add(parent,col());band.setMinimumHeight(dp(36));
        tap(band,PALE,11,()->{before.run();edit();});
        cue=add(band,pad(align(text("",12,GREEN,true)),3,5),ALL,33);
        cue.setSingleLine(true);
        cue.setAutoSizeTextTypeUniformWithConfiguration(9,13,1,android.util.TypedValue.COMPLEX_UNIT_SP);
        meter=add(band,new ProgressBar(a,null,android.R.attr.progressBarStyleHorizontal),ALL,4);
        meter.setMax(1000);
    }
    void detach(){band=null;cue=null;meter=null;}
    void paint(long[] spent,int index,long extra,String caption){
        if(cue==null||index<0||index>=count||spent==null||spent.length!=count)return;
        boolean night=owner.dark();
        PaceModel.Status status=targets.length==count?new PaceModel.Status(targets,spent,index,extra):null;
        int state=status==null?-1:status.state;
        if(lastState!=state){
            lastState=state;lastSecond=-1;
            int color=state==2?(night?0xffffc2a8:0xffa33b24):state==1?(night?0xffffda99:0xff855700):night?LIME:GREEN;
            int fill=state==2?(night?0xff572d26:0xfffcebe4):state==1?(night?0xff4a3c24:0xfffff3d6):night?0xff24473b:PALE;
            band.setBackground(ripple(fill,11));cue.setTextColor(color);
            meter.setProgressTintList(ColorStateList.valueOf(color));
            meter.setVisibility(status==null?View.GONE:View.VISIBLE);
            if(status==null){cue.setText("设置演讲节奏  ›");band.setContentDescription("设置演讲节奏");}
        }
        if(status==null)return;
        long second=(status.goal-status.left)/1000;
        if(lastSecond==second&&lastPage==index&&lastDrift==status.drift/1000&&caption.equals(lastCaption))return;
        lastCaption=caption;
        lastSecond=second;lastPage=index;lastDrift=status.drift/1000;
        String trend=!caption.isEmpty()?caption:Math.abs(status.drift)<5000?"总体平稳":(status.drift>0?"落后 ":"提前 ")+time(Math.abs(status.drift));
        String line=(status.left<0?"本页超 ":"本页余 ")+mark(status.left)+"   "+trend
                +(status.remaining<0?"   总超 ":"   总余 ")+mark(status.remaining);
        cue.setText(line);band.setContentDescription(line+"，调整演讲节奏");
        meter.setProgress((int)Math.min(1000,(status.goal-status.left)*1000/status.goal),true);
    }
    void edit(){new Editor().open();}
    private final class Editor {
        final Sheet sheet=new Sheet("演讲节奏");
        final LinearLayout body=sheet.body;
        long[] plan=targets.length==count?targets.clone():PaceModel.distribute(600,count,null);
        long[] weights;
        int start;
        boolean changing,changed,fetching,saving;
        boolean offline=local;
        EditText minutes,seconds;
        TextView source,summary,error,apply,off,hint;
        LinearLayout fields;
        JSONObject historyData;
        int number(EditText t){
            try{return Integer.parseInt(val(t));}catch(NumberFormatException ex){return -1;}
        }
        void watch(EditText t,Runnable update){
            t.addTextChangedListener(new TextWatcher(){
                public void beforeTextChanged(CharSequence s,int index,int count,int after){}
                public void onTextChanged(CharSequence s,int index,int before,int count){}
                public void afterTextChanged(Editable e){if(!changing){changed=true;update.run();}}
            });
        }
        EditText amount(LinearLayout row,String label,int digits){
            EditText edit=grow(row,field(label,InputType.TYPE_CLASS_NUMBER));
            edit.setGravity(Gravity.CENTER);edit.setSelectAllOnFocus(true);
            edit.setFilters(new InputFilter[]{new InputFilter.LengthFilter(digits)});
            edit.setTextSize(19);pad(edit,3,6);return edit;
        }
        void open(){
            hint=add(body,sub(local?"仅本次使用，节奏提示只在讲稿区显示。":"同步到此版本的练习和演讲者视图，观众不可见。"));
            gap(body,13);
            LinearLayout row=add(body,row());
            add(row,text("总时长",14,INK,true),AUTO,AUTO);gap(row,9);
            minutes=amount(row,"目标分钟",4);gap(row,5);add(row,sub("分"),AUTO,AUTO);gap(row,9);
            seconds=amount(row,"目标秒数",2);gap(row,5);add(row,sub("秒"),AUTO,AUTO);
            watch(minutes,this::allocate);watch(seconds,this::allocate);
            gap(body,10);
            LinearLayout presets=add(body,row());
            for(int n:new int[]{5,10,15,20}){
                if(n>5)gap(presets,6);
                TextView b=grow(presets,pad(soft(n+" 分钟",0,()->{changed=true;setTotal(n*60);allocate();}),1,5));
                b.setTextSize(13);enable(b,n*60>=count);
            }
            gap(body,12);
            source=add(body,soft(targets.length>0?"逐页自定义":"各页均分",ic_clock,this::choose));
            if(local)source.setVisibility(View.GONE);
            gap(body,6);
            summary=add(body,link("",()->{
                fields.setVisibility(fields.getVisibility()==View.VISIBLE?View.GONE:View.VISIBLE);renderFields();
            }));
            fields=add(body,col());fields.setVisibility(View.GONE);
            add(body,sub("每页至少 1 秒。余量不足 20% 时变为琥珀色，超时转红。"));
            error=add(body,text("",13,RED,false));error.setVisibility(View.GONE);
            gap(body,12);
            LinearLayout actions=add(body,row());
            off=add(actions,link("关闭提示",()->save(true)),AUTO,AUTO);
            off.setVisibility(targets.length==0?View.GONE:View.VISIBLE);
            gap(actions,8);apply=grow(actions,primary("应用计划",ic_check,()->save(false)));
            setTotal((int)(sum(plan)/1000));sheet.show();
            if(!local)history("","",data->{
                if(!sheet.dialog.isShowing()||saving)return;
                historyData=data;
                if(!changed){
                    readPlan(data);
                    plan=targets.length>0?targets.clone():PaceModel.distribute(600,count,null);
                    setTotal((int)(sum(plan)/1000));source.setText(targets.length>0?"逐页自定义":"各页均分");
                    off.setVisibility(targets.length>0?View.VISIBLE:View.GONE);
                    renderFields();refresh.run();
                }
                if(data.optJSONArray("options")==null||data.optJSONArray("options").length()==0)
                    source.setVisibility(View.GONE);
            },()->{
                if(!sheet.dialog.isShowing()||saving)return;
                offline=true;source.setVisibility(View.GONE);
                hint.setText("暂时无法同步，本次将在手机上使用。");
            });
        }
        void setTotal(int total){
            changing=true;minutes.setText(String.valueOf(total/60));seconds.setText(String.valueOf(total%60));changing=false;
            updateSummary();
        }
        void updateSummary(){
            summary.setText("逐页调整   ·   "+count+" 页    平均 "+Math.round(sum(plan)/(1000d*count))+" 秒");
        }
        void warn(String reason){
            error.setText(reason);error.setVisibility(reason.isEmpty()?View.GONE:View.VISIBLE);
        }
        void allocate(){
            int m=number(minutes),s=number(seconds);
            int total=m<0||s<0||s>59?-1:m*60+s;
            plan=PaceModel.distribute(total,count,weights);
            if(weights==null)source.setText("各页均分");
            warn(plan.length==0?"秒数需在 0 到 59 之间，合计至少 "+count+" 秒，最多 24 小时。":"");
            updateSummary();renderFields();
        }
        void choose(){
            if(historyData==null){a.message("正在读取排练记录");return;}
            JSONArray entries=historyData.optJSONArray("options");
            if(entries==null||entries.length()==0)return;
            PopupMenu menu=new PopupMenu(a,source);
            menu.getMenu().add(0,0,0,"各页均分");
            for(int i=0;i<entries.length();i++){
                JSONObject row=entries.optJSONObject(i);
                String lead=historyData.optString("baseline").equals(row.optString("id"))?"基准 · ":"";
                menu.getMenu().add(0,i+1,i+1,lead+describe(row));
            }
            menu.setOnMenuItemClickListener(item->{
                changed=true;
                if(item.getItemId()==0){weights=null;allocate();return true;}
                JSONObject choice=entries.optJSONObject(item.getItemId()-1);
                fetching=true;enable(source,false);enable(apply,false);
                history("",choice.optString("id"),data->{
                    fetching=false;enable(source,true);enable(apply,true);
                    JSONObject ref=data.optJSONObject("reference");
                    if(ref==null)return;
                    if(!sheet.dialog.isShowing())return;
                    weights=values(ref.optJSONArray("times"));
                    source.setText("按比例 · "+describe(choice));source.setTextSize(12);allocate();
                },()->{fetching=false;enable(source,true);enable(apply,true);warn("未能读取排练，请重试。");});
                return true;
            });menu.show();
        }
        void renderFields(){
            fields.removeAllViews();
            if(fields.getVisibility()!=View.VISIBLE||plan.length!=count)return;
            int end=Math.min(start+5,count);
            for(int i=start;i<end;i++){
                final int index=i;
                LinearLayout row=add(fields,pad(row(),2,4));
                add(row,text("第 "+(i+1)+" 页",14,INK,false),92,AUTO);
                EditText t=amount(row,"第 "+(i+1)+" 页秒数",5);
                t.setText(String.valueOf(plan[i]/1000));
                watch(t,()->{
                    weights=null;source.setText("逐页自定义");
                    plan[index]=Math.max(0,number(t))*1000L;setTotal((int)(sum(plan)/1000));
                    warn(plan[index]==0||sum(plan)>86400000?"每页至少 1 秒，合计不超过 24 小时。":"");
                });
                gap(row,8);add(row,sub("秒"),AUTO,AUTO);
            }
            if(count>5){
                LinearLayout browse=add(fields,row());
                if(start>0)grow(browse,link("上一组",()->{start-=5;renderFields();}));
                if(end<count)grow(browse,link("下一组",()->{start+=5;renderFields();}));
            }
        }
        void save(boolean disable){
            if(saving||fetching)return;
            long[] selected=disable?new long[0]:plan.clone();
            if(!disable&&(selected.length!=count||sum(plan)>86400000)){warn("请检查计划总时长。");return;}
            JSONArray values=new JSONArray();
            for(long ms:selected){
                if(ms<1000){warn("每页至少 1 秒，请检查逐页用时。");return;}
                values.put(ms);
            }
            Runnable success=()->{
                revision++;targets=selected;lastSecond=-1;
                sheet.dismiss();refresh.run();
                a.message(disable?"节奏提示已关闭":offline?"本次节奏已应用":"节奏计划已同步");
            };
            if(offline){local=true;success.run();return;}
            saving=true;enable(apply,false);enable(off,false);
            a.api.post(path,obj("targets",values),data->{if(owner.here())success.run();},
                (code,msg)->{saving=false;enable(apply,true);enable(off,true);warn(msg);});
        }
    }

    void resetComparison(){comparisonId="";recapId++;}
    void compare(LinearLayout box,TextView[] cells,long[] times,long[] previous,String current){
        final int serial=++recapId;
        String requested=comparisonId;
        String compare=("last".equals(requested)||"plan".equals(requested))?"":requested;
        history(current,compare,data->{
            if(serial!=recapId||!box.isAttachedToWindow()&&path!=null)return;
            if(path!=null&&!local)readPlan(data);
            drawComparison(box,cells,times,previous,current,data,false);
        },()->{
            if(serial!=recapId)return;
            drawComparison(box,cells,times,previous,current,obj(),true);
        });
    }
    private void drawComparison(LinearLayout box,TextView[] cells,long[] times,long[] previous,
                                String current,JSONObject data,boolean unavailable){
        box.removeAllViews();
        for(TextView cell:cells)if(cell!=null)cell.setVisibility(View.GONE);
        JSONObject ref=data.optJSONObject("reference");
        JSONArray options=data.optJSONArray("options");
        boolean pinned=!current.isEmpty()&&current.equals(data.optString("baseline"));
        List<String> ids=new ArrayList<>(),labels=new ArrayList<>();
        if(previous!=null){ids.add("last");labels.add("上一轮练习");}
        if(targets.length==count){ids.add("plan");labels.add("节奏计划 · "+duration(sum(targets)));}
        if(options!=null)for(int i=0;i<options.length();i++){
            JSONObject row=options.optJSONObject(i);
            if(row==null)continue;
            String id=row.optString("id");
            ids.add(id);
            labels.add((id.equals(data.optString("baseline"))?"基准 · ":"")+describe(row));
        }
        String selected=ids.contains(comparisonId)?comparisonId:
            previous!=null?"last":ref!=null?ref.optString("id"):targets.length>0?"plan":"";
        int position=ids.indexOf(selected);
        long[] reference="last".equals(selected)?previous:"plan".equals(selected)?targets:
            ref==null?null:values(ref.optJSONArray("times"));
        if(position>=0&&reference!=null&&reference.length==count){
            gap(box,12);
            LinearLayout panel=add(box,card(13));
            TextView chooser=add(panel,soft("对比 · "+labels.get(position),ic_down,()->{
                Sheet sheet=new Sheet("对比哪次排练");
                for(int i=0;i<ids.size();i++){
                    final int at=i;
                    sheet.choose(labels.get(i),i==position?ic_check:ic_clock,()->{
                        comparisonId=ids.get(at);
                        compare(box,cells,times,previous,current);
                    });
                }
                sheet.show();
            }));
            chooser.setTextSize(13);
            PaceModel.Difference stats=new PaceModel.Difference(times,reference);
            gap(panel,9);
            String detail=stats.matched==0?"两次没有共同计时的页面":
                (stats.matched==count?"全程":stats.matched+" 页可比")+" · "+delta(stats.delta)
                 +(stats.largest<0||times[stats.largest]-reference[stats.largest]<1000?"":"   最需留意 · 第 "+(stats.largest+1)+" 页");
            add(panel,text(detail,13,stats.delta>0?RED:GREEN,true));
            for(int i=0;i<count;i++){
                long ms=times[i]-reference[i];
                boolean missing=times[i]<0||reference[i]<0;
                cells[i].setText(missing?(reference[i]<0?"参照未讲":"对比 "+duration(reference[i])):delta(ms));
                cells[i].setTextColor(missing?MUTED:ms>0?RED:GREEN);
                cells[i].setVisibility(View.VISIBLE);
            }
        }
        if(unavailable){
            gap(box,8);add(box,sub("暂时无法读取对比记录，已保留本次用时。"));
            return;
        }
        if(path!=null&&!current.isEmpty()&&sum(times)>0){
            gap(box,10);
            add(box,soft(pinned?"本场为基准 · 取消基准":"用本场设置节奏",ic_clock,()->confirm(
                pinned?"取消本场基准":"设为排练基准",
                pinned?"之后默认对比最近的练习，已设置的逐页计划会保留。":
                "将本场设为对比基准，并将本版逐页目标替换为本次用时。未讲页按已讲页的平均用时安排。",
                pinned?"取消基准":"设为基准并应用",false,()->{
                    JSONObject body=pinned?obj("baseline",""):obj("baseline",current,"adopt",true);
                    owner.perform(null,path,body,saved->{
                        readPlan(saved);revision++;
                        compare(box,cells,times,previous,current);
                        a.message(pinned?"已取消对比基准":"已同步排练基准和节奏计划");
                    });
                })));
        }
    }
}
