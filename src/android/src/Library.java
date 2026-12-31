package cn.benchuat.mujian;

import android.graphics.*;
import android.view.*;
import android.widget.*;
import java.util.Locale;
import org.json.*;
import static cn.benchuat.mujian.Api.obj;
import static cn.benchuat.mujian.R.drawable.*;

final class Library {
    static String meta(JSONObject d,String source){
        String pages=d.optInt("pages")>0?d.optInt("pages")+" 页":"";
        if("public".equals(source))return pages+(d.optInt("notes")>0||d.optBoolean("notes")?" · 含讲稿":" · 仅正文");
        return (d.optBoolean("dual")?"双文件":d.optString("ext").toUpperCase(Locale.ROOT))+" · "+Ui.bytes(d.optLong("size"))+(pages.isEmpty()?"":" · "+pages);
    }
    static void cover(Ui u,LinearLayout p,JSONObject item,String source,int width,int height){
        FrameLayout frame=u.add(p,new FrameLayout(u.a),width,height);
        frame.setBackground(u.bg(Ui.PALE,width==Ui.ALL?17:9));frame.setClipToOutline(true);
        u.layer(frame,u.glyph(ic_slide,Ui.GREEN,26),46,46,Gravity.CENTER);
        String id=item.optString("id");
        if(!"ready".equals(item.optString("status")))return;
        ImageView v=u.layer(frame,new ImageView(u.a),Ui.ALL,Ui.ALL,Gravity.CENTER);
        v.setScaleType(ImageView.ScaleType.FIT_CENTER);
        if("temp".equals(source)){
            u.a.api.get("/api/practice/temp/"+id,d->{
                JSONArray pages=d.optJSONArray("pages");
                if(pages!=null&&pages.length()>0)u.photo(v,Reader.path(source,id,pages.optJSONObject(0),true));
            },(c,m)->{});
        }else u.photo(v,("public".equals(source)?"/gallery/":"/api/decks/")+id+"/cover");
    }

    static final class Detail extends Page{
        private JSONObject doc;
        private final String id,source,base;
        private final boolean personal,temp;
        private LinearLayout body;
        private ScrollView sc;
        private final Runnable poll=this::load;
        Detail(Controller a,JSONObject item,String source){
            super(a);doc=item;this.source=source;id=item.optString("id");base="/api/decks/"+id;
            personal="library".equals(source);temp="temp".equals(source);
        }
        @Override View build(){
            body=pad(col(),edge(),7,edge(),27);
            LinearLayout p=col();add(p,bar(personal?"文稿详情":temp?"临时稿":"公共作品",this::back));
            sc=grow(p,scroll(body));render();return p;
        }
        @Override void show(boolean first){load();}
        @Override void hide(){main.removeCallbacks(poll);}
        @Override void foreground(){if(!"ready".equals(doc.optString("status")))load();}
        private void load(){
            if(!here())return;
            main.removeCallbacks(poll);
            if(!personal&&!temp)return;
            a.api.get(personal?"/api/native/decks/"+id:"/api/cast/progress/"+id,data->{
                if(!here())return;
                doc=data;preserve(this::render,sc);
                if(!"ready".equals(doc.optString("status"))&&!"failed".equals(doc.optString("status"))&&a.foreground)
                    main.postDelayed(poll,3000);
            },(code,msg)->{
                if(!here())return;
                if(code==401||code==410||code==404){fail(code,msg);if(here())a.pop();}
                else error(body,msg,this::load);
            });
        }
        private void render(){
            body.removeAllViews();
            boolean ready="ready".equals(doc.optString("status")),failed="failed".equals(doc.optString("status"));
            boolean current=a.same(doc,source);String title=doc.optString("title");
            LinearLayout info=add(body,card(14));
            cover(this,info,doc,source,ALL,Math.min(260,(width()-edge()*2-28)*9/16));gap(info,15);
            add(info,text(title,20,INK,true));gap(info,6);
            add(info,sub(meta(doc,source)));
            if(doc.optBoolean("dual")){gap(info,4);add(info,sub("PDF 静态画面 · PPTX 演讲稿"));}
            if(personal&&doc.has("hidden")){
                gap(info,4);add(info,sub(doc.optInt("notes")+" 页有讲稿"+(doc.optInt("hidden")>0?" · "+doc.optInt("hidden")+" 页已隐藏":"")));
            }
            if(temp){gap(info,5);add(info,sub("放映结束或闲置后自动清理"));}gap(info,15);
            if(ready){
                LinearLayout choices=add(info,row());
                grow(choices,soft("开始练习",ic_book,()->Reader.open(a,doc,source)));gap(choices,9);
                grow(choices,primary(current?"继续放映":"开始放映",ic_play,()->a.launch(doc,source)));
            }else if(failed){
                add(info,text(doc.optString("error","转换失败"),14,RED,false));gap(info,10);
                if(personal)add(info,soft("重新转换",ic_reset,()->modify("/retry",obj(),"已重新排队")));
            }else busy(info,"文稿正在转换，完成后自动更新");
            gap(body,13);
            if(personal){
                LinearLayout group=add(body,card(3));
                if(ready&&doc.optInt("pages")>0)menu(group,ic_pauseclock,"演讲节奏","设置总时长，按排练比例分配或逐页调整",
                    ()->new Pace(this,id,doc.optInt("pages"),()->{}).edit());
                if(ready)menu(group,ic_clock,"放映与练习记录","回看每页用时、讲稿和批注",()->a.push(new History(a,id,title)));
                menu(group,ic_pen,"重命名",null,()->prompt("文稿名称",null,title,"保存",name->modify("/rename",obj("title",name),"名称已修改")));
                menu(group,ic_download,doc.optBoolean("dual")?"下载 PPTX 原稿":"下载原文件",null,()->a.save(base+"/original",title,doc.optString("ext")));
                if(doc.optBoolean("dual"))menu(group,ic_download,"下载 PDF 画面",null,()->a.save(base+"/companion",title,"pdf"));
                menu(group,ic_upload,"上传新版本","保留历史版本和原有记录",()->a.choose(id));
                JSONArray versions=doc.optJSONArray("versions");
                if(versions!=null&&versions.length()>1)
                    menu(group,ic_files,"历史版本","共 "+versions.length()+" 个版本",()->versions(versions));
                if(ready&&doc.has("publication"))publication(group);
            }else if(!temp){
                LinearLayout group=add(body,card(3));
                menu(group,ic_download,"下载公开版",a.user()==null?"登录后可下载":"仅包含公开内容",
                        ()->a.save("/api/gallery/"+id+"/public.pptx",title+"-公开版","pptx"));
            }
            if((temp||personal)&&!current){
                gap(body,14);add(body,btn(temp?"删除临时稿":"删除此版本",ic_trash,RED,WHITE,()->confirm("确认删除",
                    temp?"手机上的原文件不会受到影响。":"此版本关联的放映与练习记录和公开作品也会删除，操作无法撤销。",
                    "删除",true,()->perform(null,temp?"/api/cast/temp/"+id:base,null,r->{a.message("已删除");a.reset(0);a.refresh();}))));
            }
        }
        private void modify(String suffix,JSONObject data,String done){
            perform(null,base+suffix,data,result->{a.message(done);load();});
        }
        private void versions(JSONArray versions){
            Sheet s=new Sheet("文稿版本");
            LinearLayout group=add(s.body,card(2));
            for(int i=0;i<versions.length();i++){
                JSONObject item=versions.optJSONObject(i);boolean selected=id.equals(item.optString("id"));
                menu(group,selected?ic_check:ic_slide,item.optString("title"),date(item.optLong("created_at"))+
                        (selected?" · 本版":""),selected?GREEN:INK,selected?null:()->{s.dismiss();a.push(new Detail(a,item,source));});
            }
            s.show();
        }
        private void publication(LinearLayout group){
            JSONObject pub=doc.optJSONObject("publication");
            String state=pub==null?"":pub.optString("state");
            if("approved".equals(state)||"pending".equals(state)){
                menu(group,ic_gallery,"撤回公开作品",("approved".equals(state)?"已公开":"审核中")+
                        (pub.optInt("notes")>0?" · 含讲稿":" · 仅正文"),()->confirm("撤回公开作品","作品将从公共作品中移除，个人文稿仍会保留。",
                        "撤回",true,()->modify("/withdraw",obj(),"作品已撤回")));
                return;
            }
            menu(group,ic_gallery,"发布到公共作品",pub==null?"需要管理员审核":pub.optString("reason"),()->{
                Sheet s=new Sheet("公开这份文稿？");
                s.describe("通过审核后，访客可以练习和放映，登录用户可以下载公开版。隐藏页不公开。");
                Switch notes=toggle(s.body,"同时公开演讲稿备注","放映、练习和下载时均可看到",false,b->{});
                gap(s.body,16);
                s.apply("提交审核",ic_check,()->modify("/publish",obj("include_notes",notes.isChecked()),"已提交审核"));
                s.show();
            });
        }
    }

    static final class History extends Page{
        final String id,title;
        int page=1;
        LinearLayout content;
        History(Controller a,String id,String title){super(a);this.id=id;this.title=title;}
        @Override View build(){
            LinearLayout p=pad(col(),edge(),12,edge(),28);
            add(p,text(title,21,INK,true));gap(p,16);
            content=add(p,col());load();
            return page("放映与练习记录",p);
        }
        void load(){
            content.removeAllViews();busy(content,"读取记录");
            a.api.get("/api/native/history/"+id+"?page="+page,data->{
                if(!here())return;
                content.removeAllViews();
                JSONArray items=data.optJSONArray("items");
                if(items==null||items.length()==0){
                    empty(content,ic_clock,"暂无记录","练习或放映结束时选择保存，即可在这里回看。",null,null);return;
                }
                LinearLayout group=add(content,card(2));
                for(int i=0;i<items.length();i++){
                    JSONObject r=items.optJSONObject(i);boolean practice=r.optBoolean("practice");
                    boolean active=r.isNull("ended");
                    menu(group,practice?ic_book:ic_screen,(practice?"练习":"放映")+(active?" · 尚未结束":" · 查看记录"),
                        date(r.optLong("created")),active?null:()->Reader.archive(a,r.optString("id")));
                }
                gap(content,13);LinearLayout buttons=add(content,row());
                if(page>1)grow(buttons,soft("上一页",ic_left,()->{page--;load();}));
                if(data.optBoolean("more"))grow(buttons,soft("下一页",ic_right,()->{page++;load();}));
            },(code,msg)->{if(here())error(content,msg,this::load);});
        }
    }

    static final class Upload extends Page{
        private JSONObject file;
        private final String replaces;
        private String op,mode;
        private LinearLayout progress;
        private ProgressBar bar;
        private TextView status;
        private int done;
        Upload(Controller a,JSONObject file,String replaces){super(a);this.file=file;this.replaces=replaces;}
        @Override boolean awake(){return op!=null;}
        @Override View build(){
            LinearLayout p=pad(col(),narrow(),22,narrow(),28);
            LinearLayout info=add(p,card(18));add(info,text(file.optString("name"),19,INK,true));
            boolean dual=!file.optString("pdf").isEmpty();
            if(dual){
                gap(info,6);add(info,sub("PPTX 讲稿"));gap(info,13);
                add(info,text(file.optString("pdf"),17,INK,true));gap(info,6);add(info,sub("PDF 画面"));
            }
            gap(info,7);add(info,sub((dual?"合计 ":"")+bytes(file.optLong("size"))));gap(p,18);
            progress=add(p,col());draw();
            return page("添加文稿",p);
        }
        private void draw(){
            progress.removeAllViews();
            if(op!=null){
                status=add(progress,text("正在上传  "+done+"%",17,GREEN,true));gap(progress,13);
                bar=add(progress,new ProgressBar(a,null,android.R.attr.progressBarStyleHorizontal),ALL,12);
                bar.setProgress(done);gap(progress,15);
                add(progress,sub("上传期间请保持应用在前台。完成后，文稿会自动转换。"));
                gap(progress,14);add(progress,soft("取消上传",ic_close,this::back));return;
            }
            String name=file.optString("name").toLowerCase(Locale.ROOT),key=file.optString("key");
            if(name.endsWith(".pptx")||name.endsWith(".pdf")){
                boolean dual=!file.optString("pdf").isEmpty(), wantPdf=name.endsWith(".pptx");
                LinearLayout pair=add(progress,card(13));
                add(pair,text("双文件放映",16,GREEN,true));gap(pair,5);
                add(pair,sub(dual?"请核对两份文件的页序。将使用 PDF 静态画面和 PPTX 讲稿。":
                    "保留公式与排版。PDF 提供静态画面，PPTX 提供讲稿，两份合计不超过 250 MB。"));
                gap(pair,9);
                if(dual)add(pair,soft("移除 PDF，改用单文件",ic_close,()->a.files.single(key)));
                else add(pair,soft(wantPdf?"添加 PDF 画面":"添加 PPTX 讲稿",ic_plus,()->a.companion(key,wantPdf)));
                gap(progress,18);
            }
            add(progress,text(replaces==null?"选择存放方式":"添加到当前文稿",19,INK,true));gap(progress,12);
            if(replaces==null){
                add(progress,primary("临时放映",ic_pauseclock,()->begin("temp")));gap(progress,8);
                add(progress,sub("上传到幕间转换，放映结束或闲置后自动清理。"));gap(progress,22);
            }
            add(progress,soft(replaces==null?"存入个人库":"确认上传新版本",ic_files,()->begin("library")));gap(progress,8);
            add(progress,sub("保留文稿和记录，占用个人空间。"+(replaces==null?"":"旧版本仍可访问。")));
        }
        private void begin(String target){
            if(op!=null)return;
            op=Api.uid();mode=target;done=0;draw();a.awake();
            a.files.upload(file.optString("key"),target,op,replaces);
        }
        void event(JSONObject value){
            if("pair".equals(value.optString("type"))&&op==null&&file.optString("key").equals(value.optString("previous"))){
                file=value;redraw();return;
            }
            if(op==null||!op.equals(value.optString("key")))return;
            switch(value.optString("type")){
                case "progress":
                    done=value.optInt("pct");bar.setProgress(done);
                    status.setText(done==100?"正在确认上传…":"正在上传  "+done+"%");break;
                case "failed":
                    op=null;draw();a.awake();a.message(value.optString("message"));break;
                case "uploaded":
                    op=null;
                    String id=value.optString("id"),name=file.optString("name");
                    JSONObject doc=obj("id",id,"title",name,"status","queued","size",file.optLong("size"),
                            "ext",name.substring(name.lastIndexOf('.')+1),"dual",!file.optString("pdf").isEmpty());
                    a.reset(0);a.push(new Detail(a,doc,mode));a.message("上传完成");break;
            }
        }
        @Override void back(){
            if(op==null){a.files.forget();a.pop();return;}
            String key=op;
            confirm("取消上传","上传进度不会保留。","取消上传",true,()->{
                if(!here()||!key.equals(op))return;
                op=null;a.files.cancel(key);a.files.forget();a.pop();
            });
        }
    }
}
