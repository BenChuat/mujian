package cn.benchuat.mujian;

import android.content.ContentResolver;
import android.database.Cursor;
import android.net.Uri;
import android.provider.OpenableColumns;
import org.json.*;
import java.io.*;
import java.net.*;
import java.util.UUID;
import java.util.concurrent.*;

/** Reads only a user-granted content URI. No directory permission, no raw filesystem path. */
final class Files {
    static final String[] TYPES={
        "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        "application/vnd.ms-powerpoint", "application/pdf", "application/octet-stream"
    };
    private static final long MAX=250000000L;
    private final Controller controller;
    private final Api api;
    private final java.util.concurrent.atomic.AtomicInteger downloads=new java.util.concurrent.atomic.AtomicInteger();
    private final ExecutorService io=Executors.newSingleThreadExecutor();
    private final ContentResolver resolver;
    private volatile Selection selection;
    private int readGeneration;
    private volatile String sending;
    private volatile HttpURLConnection active;

    Files(Controller activity){controller=activity;api=activity.api;resolver=activity.getContentResolver();}
    static JSONObject event(String type,Object... fields){
        JSONObject obj=new JSONObject();
        try{
            obj.put("type",type);
            for(int n=0;n<fields.length;n+=2)obj.put((String)fields[n],fields[n+1]);
        }catch(JSONException ignored){}
        return obj;
    }
    private static final class Selection {
        final Uri uri;
        final String name,key=UUID.randomUUID().toString();
        final long size;
        final Selection pdf;
        Selection(Uri uri,String name,long size){this(uri,name,size,null);}
        Selection(Uri uri,String name,long size,Selection pdf){this.uri=uri;this.name=name;this.size=size;this.pdf=pdf;}
        long total(){return size+(pdf==null?0:pdf.size);}
        boolean ext(String suffix){return name.toLowerCase(java.util.Locale.ROOT).endsWith(suffix);}
    }
    private InputStream open(Uri uri) throws IOException {
        InputStream in=resolver.openInputStream(uri);
        if(in==null)throw new IOException();
        return in;
    }
    private Selection read(Uri uri) throws IOException {
        if(uri==null||!"content".equals(uri.getScheme()))throw new IOException();
        String name=null;long size=-1;
        try(Cursor c=resolver.query(uri,new String[]{OpenableColumns.DISPLAY_NAME,OpenableColumns.SIZE},null,null,null)){
            if(c!=null&&c.moveToFirst()){
                int ni=c.getColumnIndex(OpenableColumns.DISPLAY_NAME),si=c.getColumnIndex(OpenableColumns.SIZE);
                if(ni>=0)name=c.getString(ni);
                if(si>=0&&!c.isNull(si))size=c.getLong(si);
            }
        }
        if(name==null||name.isEmpty())name=uri.getLastPathSegment();
        if(name==null)name="手机文稿";
        name=name.replaceAll("[\\\\/\\p{Cntrl}]","_");
        if(!name.matches("(?i).+\\.(pptx?|pdf)")){
            String type=resolver.getType(uri);
            if(TYPES[0].equals(type))name+=".pptx";
            else if(TYPES[1].equals(type))name+=".ppt";
            else if(TYPES[2].equals(type))name+=".pdf";
            else{throw new IllegalArgumentException("仅支持 PPTX、PPT 和 PDF 文稿");}
        }
        if(name.length()>192)name=name.substring(0,180)+name.substring(name.lastIndexOf('.'));
        // Some cloud providers do not expose SIZE. Measure locally, with
        // a bound, before offering either route. This never contacts the NAS.
        if(size<0){
            controller.message("正在读取文件大小");
            size=0;
            try(InputStream in=open(uri)){
                byte[] buf=new byte[65536];int n;
                while((n=in.read(buf))!=-1){size+=n;if(size>MAX)break;}
            }
        }
        if(size<=0||size>MAX){throw new IllegalArgumentException("文件为空或超过 250 MB");}
        return new Selection(uri,name,size);
    }
    void choose(Uri uri){choose(uri,null,null);}
    void choose(Uri uri,Uri other,String previousKey){
        if(sending!=null){controller.message("请先完成当前上传");return;}
        final Selection previous=previousKey==null?null:selection;
        if(previousKey!=null&&(previous==null||!previous.key.equals(previousKey)))return;
        final int generation=++readGeneration;
        io.execute(()->{
            try{
                Selection first=previous==null?read(uri):previous;
                Selection second=previous!=null?read(uri):other==null?null:read(other);
                if(second!=null){
                    if(first.ext(".pdf")){Selection swap=first;first=second;second=swap;}
                    if(!first.ext(".pptx")||!second.ext(".pdf")){
                        controller.message("双文件需要一份 PPTX 和一份 PDF");return;
                    }
                    if(first.size+second.size>MAX){controller.message("双文件合计不能超过 250 MB");return;}
                }
                Selection file=new Selection(first.uri,first.name,first.size,second);
                controller.runOnUiThread(()->{
                    if(generation==readGeneration&&sending==null)deliver(file,previousKey);
                });
            }catch(IllegalArgumentException e){
                controller.message("请选择可读取的 PPTX、PPT 或 PDF，合计不超过 250 MB");
            }catch(IOException|RuntimeException ex){controller.message("无法读取这份文件，请下载到手机后重试");}
        });
    }
    void single(String key){
        Selection old=selection;
        if(sending!=null||old==null||!key.equals(old.key)||old.pdf==null)return;
        readGeneration++;
        deliver(new Selection(old.uri,old.name,old.size),key);
    }
    private void deliver(Selection file,String previousKey){
        selection=file;
        controller.send(event(previousKey==null?"file":"pair","name",file.name,"key",file.key,
                "previous",previousKey,"size",file.total(),"pdf",file.pdf==null?"":file.pdf.name));
    }
    void forget(){readGeneration++;if(sending==null)selection=null;}
    boolean busy(){return sending!=null||downloads.get()!=0;}
    private String cookie(){return api.cookies();}
    private HttpURLConnection request(String path,String cookie,String method) throws IOException {
        HttpURLConnection c=(HttpURLConnection)new URL(api.origin+path).openConnection();
        c.setRequestMethod(method);c.setInstanceFollowRedirects(false);c.setUseCaches(false);
        c.setRequestProperty("Origin",api.origin);
        if(cookie!=null)c.setRequestProperty("Cookie",cookie);
        c.setConnectTimeout(15000);c.setReadTimeout(95000);
        return c;
    }
    private static JSONObject result(HttpURLConnection c,int status)throws IOException,JSONException{
        try(InputStream in=status>=400?c.getErrorStream():c.getInputStream()){
            if(in==null)throw new IOException();
            byte[] buf=new byte[8192];int count=0,n;
            while(count<buf.length&&(n=in.read(buf,count,buf.length-count))>0)count+=n;
            return new JSONObject(new String(buf,0,count,java.nio.charset.StandardCharsets.UTF_8));
        }
    }
    void upload(String fileKey,String mode,String operation,String replaces){
        final Selection file=selection;
        boolean temporary="temp".equals(mode);
        if(sending!=null||file==null||!file.key.equals(fileKey)||(!temporary&&!"library".equals(mode))){
            controller.send(event("failed","key",operation,"message","请重新选择文件再上传"));return;
        }
        String cookie=cookie();
        sending=operation;
        io.execute(()->{
            HttpURLConnection connection=null;
            try {
                String path=temporary?"/api/cast/temp":"/api/decks";
                String version=!temporary&&replaces!=null?"&replaces="+Uri.encode(replaces):"";
                if(file.pdf!=null){path+="/paired";version+="&pdf_size="+file.pdf.size;}
                connection=request(path+"?filename="+Uri.encode(file.name)+"&size="+file.total()+version,cookie,"POST");
                if(!operation.equals(sending))return;
                active=connection;
                connection.setDoOutput(true);
                connection.setFixedLengthStreamingMode(file.total());
                connection.setRequestProperty("Content-Type","application/octet-stream");
                try(OutputStream out=connection.getOutputStream()){
                    byte[] buf=new byte[65536];long done=0;int n,prev=-1;
                    for(Selection part=file;part!=null;part=part.pdf){
                        long read=0;
                        try(InputStream in=open(part.uri)){
                            while((n=in.read(buf))!=-1){
                                read+=n;
                                if(!operation.equals(sending)||read>part.size)throw new IOException();
                                out.write(buf,0,n);done+=n;
                                int pct=(int)(100*done/file.total());
                                if(pct!=prev){prev=pct;controller.send(event("progress","key",operation,"pct",pct));}
                            }
                        }
                        if(read!=part.size)throw new IOException();
                    }
                }
                int status=connection.getResponseCode();
                if(file.pdf!=null&&(status==404||status==405)){
                    controller.send(event("failed","key",operation,"message","此站点暂不支持双文件放映，请更新服务端或改用单文件"));return;
                }
                JSONObject response=result(connection,status);
                if(status==200){
                    String ident=response.getString("id");
                    if(selection==file)selection=null;
                    controller.send(event("uploaded","key",operation,"id",ident,"mode",mode));
                }else{
                    controller.send(event("failed","key",operation,"message",response.optString("detail","上传失败，请重试")));
                }
            }catch(SecurityException ex){
                controller.send(event("failed","key",operation,"message","文件读取授权已失效，请重新选择"));
            }catch(IOException|JSONException|RuntimeException ex){
                if(operation.equals(sending))controller.send(event("failed","key",operation,"message","未能完成上传，请检查网络和文件权限"));
            }finally{
                if(connection!=null)connection.disconnect();
                active=null;
                if(operation.equals(sending))sending=null;
            }
        });
    }
    void cancel(String key){
        if(!key.equals(sending))return;
        sending=null;
        HttpURLConnection connection=active;
        if(connection!=null)new Thread(connection::disconnect,"cancel-upload").start();
    }
    void download(String path,Uri destination){
        if(!path.matches("/api/(gallery/[a-f0-9]+/public\\.pptx|decks/[a-f0-9]+/(original|companion)|rooms/[A-Za-z0-9_-]+/export\\.pdf)"))return;
        String cookie=cookie();
        controller.message("正在保存文件");downloads.incrementAndGet();
        io.execute(()->{
            HttpURLConnection c=null;
            try{
                c=request(path,cookie,"GET");
                if(c.getResponseCode()!=200||c.getContentType()==null||c.getContentType().startsWith("text/"))throw new IOException();
                try(InputStream in=c.getInputStream();OutputStream out=resolver.openOutputStream(destination,"w")){
                    if(out==null)throw new IOException();
                    byte[] buf=new byte[65536];int n;
                    while((n=in.read(buf))!=-1)out.write(buf,0,n);
                }
                controller.message("文件已保存");
            }catch(IOException|RuntimeException ex){controller.message("下载未完成，请检查登录状态或存储空间");}
            finally{if(c!=null)c.disconnect();downloads.decrementAndGet();}
        });
    }
    void close(){
        String key=sending;
        if(key!=null)cancel(key);
        readGeneration++;io.shutdownNow();selection=null;
    }
}
