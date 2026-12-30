package cn.benchuat.mujian;

import android.app.AlertDialog;
import android.app.PendingIntent;
import android.content.*;
import android.content.pm.*;
import android.net.Uri;
import android.provider.Settings;
import android.widget.ProgressBar;
import org.json.JSONObject;
import java.io.*;
import java.lang.ref.WeakReference;
import java.net.HttpURLConnection;
import java.net.URL;
import java.security.MessageDigest;
import java.util.Arrays;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Same-origin version hints. Downloads and installation are user initiated. */
public final class Updates {
    static final int SETTINGS=24;
    private static final int MAX_APK=32*1024*1024;
    private static final int SDK=android.os.Build.VERSION.SDK_INT;
    private static WeakReference<Updates> committing=new WeakReference<>(null);
    private final Controller context;
    private final ExecutorService worker=Executors.newSingleThreadExecutor();
    private AlertDialog dialog;
    private ProgressBar progress;
    private Release permission;
    private Intent prompt;
    private int sessionId=-1;
    private boolean visible,closed;
    private long nextProbe;
    boolean newer;
    private volatile int generation;

    Updates(Controller context){this.context=context;}

    private static final class Release {
        final String name,hash,notes;
        final int code,minSdk,size;
        Release(JSONObject data)throws Exception {
            name=data.getString("version");
            hash=data.getString("sha256");
            notes=data.getString("notes");
            size=data.getInt("size");
            minSdk=data.getInt("min_sdk");
            code=data.getInt("code");
            if(!name.matches("[0-9]{1,5}\\.[0-9]{1,5}\\.[0-9]{1,5}") ||
                !hash.matches("[0-9a-f]{64}") || notes.length()>700 ||
                size<=0 || size>MAX_APK || minSdk<26 || code<=0)
                throw new IOException();
        }
    }

    private void show(AlertDialog.Builder builder){
        if(dialog!=null)dialog.dismiss();
        dialog=builder.show();
    }
    private void notice(String title,String note){
        show(new AlertDialog.Builder(context).setTitle(title).setMessage(note)
                .setPositiveButton("知道了",null));
    }
    private void error(String title,String note){
        show(new AlertDialog.Builder(context).setTitle(title).setMessage(note)
                .setNegativeButton("稍后再说",null).setPositiveButton("重新检查",(d,i)->check()));
    }

    private int working(String title,boolean download){
        final int job=++generation;
        progress=new ProgressBar(context,null,android.R.attr.progressBarStyleHorizontal);
        progress.setIndeterminate(!download);
        progress.setMax(100);
        int inset=Math.round(24*context.getResources().getDisplayMetrics().density);
        progress.setPadding(inset,inset,inset,inset/2);
        show(new AlertDialog.Builder(context).setTitle(title).setView(progress)
                .setNegativeButton("取消",(d,i)->generation++)
                .setOnCancelListener(d->generation++));
        return job;
    }
    private void ui(int job,Runnable action){
        context.runOnUiThread(()->{
            if(!closed&&generation==job&&!context.isFinishing())action.run();
        });
    }

    private static HttpURLConnection request(String path)throws IOException {
        HttpURLConnection c=(HttpURLConnection)new URL(Build.ORIGIN+path).openConnection();
        c.setUseCaches(false);
        c.setInstanceFollowRedirects(false);
        c.setConnectTimeout(10000);c.setReadTimeout(16000);
        c.setRequestProperty("Accept-Encoding","identity");
        return c;
    }
    private static Release latest()throws Exception {
        HttpURLConnection c=request("/api/android/update");
        try{
            if(c.getResponseCode()!=200)throw new IOException();
            try(InputStream in=c.getInputStream()){
                ByteArrayOutputStream data=new ByteArrayOutputStream();
                byte[] buf=new byte[2048];int n;
                while((n=in.read(buf))!=-1){
                    if(data.size()+n>8192)throw new IOException();
                    data.write(buf,0,n);
                }
                return new Release(new JSONObject(data.toString("UTF-8")));
            }
        }finally{c.disconnect();}
    }

    // The old controller showed a dot on the account tab. Reuse the native
    // client's pool for a small metadata check after a successful sync.
    void probe(Runnable changed){
        long now=android.os.SystemClock.elapsedRealtime();
        if(closed||now<nextProbe||!context.sites.official()||!context.sites.selected())return;
        nextProbe=now+15*60*1000;
        context.api.get("/api/android/update",data->{
            try{
                Release r=new Release(data);
                boolean available=r.code>Build.CODE&&r.minSdk<=SDK;
                if(newer!=available){newer=available;changed.run();}
            }catch(Exception ignored){}
        },(code,msg)->{});
    }
    void check(){
        if(closed||!visible||permission!=null||sessionId!=-1)return;
        final int job=working("正在检查更新",false);
        worker.execute(()->{
            try{
                Release release=latest();
                ui(job,()->offer(release));
            }catch(Exception e){
                ui(job,()->error("暂时无法检查更新","请检查网络连接后重试。当前版本 "+Build.VERSION+"。"));
            }
        });
    }
    private void offer(Release r){
        if(r.code<=Build.CODE){
            notice("已是最新版本","幕间 "+Build.VERSION+" 已安装，无需更新。");return;
        }
        if(r.minSdk>SDK){
            notice("系统版本较低","此更新需要 Android API "+r.minSdk+" 或更高版本。可以继续使用当前版本。");return;
        }
        String size=r.size>=1000000?((r.size+99999)/100000)/10.0+" MB":(r.size+999)/1000+" KB";
        show(new AlertDialog.Builder(context).setTitle("发现新版本 "+r.name)
                .setMessage("当前 "+Build.VERSION+"   ·   "+size+"\n\n"+r.notes+
                        "\n\n下载后由系统确认安装，将保留本机设置。")
                .setNegativeButton("稍后再说",null).setPositiveButton("立即更新",(d,i)->authorize(r)));
    }
    private void authorize(Release r){
        try{
            if(context.getPackageManager().canRequestPackageInstalls()){download(r);return;}
            show(new AlertDialog.Builder(context).setTitle("允许幕间安装更新")
                .setMessage("首次更新需要在系统设置中允许幕间安装应用。允许后返回这里，将继续下载并核对安装包。你可以随时在设置中关闭授权。")
                .setNegativeButton("取消",null).setPositiveButton("去设置",(d,i)->{
                    permission=r;
                    try{
                        context.startActivityForResult(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                                Uri.parse("package:"+context.getPackageName())),SETTINGS);
                    }catch(RuntimeException e){
                        permission=null;
                        notice("无法打开设置","请在系统设置中查看幕间的「安装未知应用」权限。");
                    }
                }));
        }catch(RuntimeException e){notice("无法安装更新","当前设备限制了应用安装。");}
    }
    void returnedFromSettings(){
        Release r=permission;permission=null;
        if(r==null||closed)return;
        try{
            if(context.getPackageManager().canRequestPackageInstalls()){download(r);return;}
        }catch(RuntimeException ignored){}
        notice("未获得安装授权","已取消更新。当前版本仍可继续使用。");
    }

    private void download(Release r){
        int job=working("正在下载 "+r.name,true);
        worker.execute(()->{
            File temp=null;
            try{
                temp=File.createTempFile("mujian-update-",".apk",context.getCacheDir());
                fetch(job,r,temp);
                if(job!=generation)return;
                ui(job,()->dialog.setTitle("正在核对安装包"));
                verifyPackage(r,temp);
                if(job==generation)stage(job,r,temp);
            }catch(SecurityException e){
                ui(job,()->error("安装包校验失败","文件与发布版本、应用或签名不符，已停止更新。"));
            }catch(Exception e){
                ui(job,()->error("更新未完成","请检查网络和可用空间，再重新检查更新。"));
            }finally{if(temp!=null)temp.delete();}
        });
    }
    private void fetch(int job,Release r,File temp)throws Exception {
        HttpURLConnection c=request("/android?code="+r.code);
        try{
            if(c.getResponseCode()!=200)throw new IOException();
            if(c.getContentLengthLong()>=0&&c.getContentLengthLong()!=r.size)throw new SecurityException();
            MessageDigest sha=MessageDigest.getInstance("SHA-256");
            try(InputStream in=c.getInputStream();OutputStream out=new FileOutputStream(temp)){
                byte[] buf=new byte[32768];
                int bytes=0,n,last=-1;
                while((n=in.read(buf))!=-1){
                    if(job!=generation)return;
                    bytes+=n;
                    if(bytes>r.size)throw new SecurityException();
                    out.write(buf,0,n);sha.update(buf,0,n);
                    final int percent=(int)(bytes*100L/r.size);
                    if(percent!=last){ui(job,()->progress.setProgress(percent));last=percent;}
                }
                if(bytes!=r.size)throw new SecurityException();
            }
            StringBuilder hex=new StringBuilder();
            for(byte b:sha.digest())hex.append(Integer.toHexString(256+(b&255)).substring(1));
            if(!r.hash.equals(hex.toString()))throw new SecurityException();
        }finally{c.disconnect();}
    }
    @SuppressWarnings("deprecation")
    private static Signature[] certificates(PackageInfo p){
        if(SDK<28)return p.signatures;
        return p.signingInfo==null?null:p.signingInfo.getApkContentsSigners();
    }
    @SuppressWarnings("deprecation")
    private void verifyPackage(Release r,File file)throws Exception {
        PackageManager pm=context.getPackageManager();
        int flags=SDK>=28?PackageManager.GET_SIGNING_CERTIFICATES:PackageManager.GET_SIGNATURES;
        PackageInfo local=pm.getPackageInfo(context.getPackageName(),flags);
        PackageInfo apk=pm.getPackageArchiveInfo(file.getAbsolutePath(),flags);
        if(apk==null||!local.packageName.equals(apk.packageName)||!r.name.equals(apk.versionName)
                ||(SDK>=28?apk.getLongVersionCode():apk.versionCode)!=r.code
                ||r.code<=(SDK>=28?local.getLongVersionCode():local.versionCode)
                ||apk.applicationInfo==null||apk.applicationInfo.minSdkVersion!=r.minSdk)
            throw new SecurityException();
        Signature[] ours=certificates(local);
        if(ours==null||ours.length!=1||!Arrays.equals(ours,certificates(apk)))throw new SecurityException();
    }

    private void stage(int job,Release r,File file)throws Exception {
        PackageInstaller installer=context.getPackageManager().getPackageInstaller();
        PackageInstaller.SessionParams params=new PackageInstaller.SessionParams(
                PackageInstaller.SessionParams.MODE_FULL_INSTALL);
        params.setAppPackageName(context.getPackageName());
        params.setSize(r.size);
        if(SDK>=31)params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_REQUIRED);
        int id=installer.createSession(params);
        try{
            try(PackageInstaller.Session session=installer.openSession(id);
                    InputStream in=new FileInputStream(file);OutputStream out=session.openWrite("base.apk",0,r.size)){
                byte[] buf=new byte[32768];int n;
                while((n=in.read(buf))!=-1){
                    if(generation!=job)throw new InterruptedIOException();
                    out.write(buf,0,n);
                }
                session.fsync(out);
            }
        }catch(Exception e){abandon(context,id);throw e;}
        context.runOnUiThread(()->{
            if(closed||generation!=job||!visible||context.isFinishing()){
                abandon(context,id);
                if(!closed&&generation==job)notice("更新已暂停","请回到幕间后重新检查更新。");
                return;
            }
            // Only the OS can fill the result fields on this explicit,
            // non-exported receiver. The installer always asks the user.
            Intent callback=new Intent(context,Result.class).setAction(context.getPackageName()+".INSTALL_RESULT");
            int flags=PendingIntent.FLAG_UPDATE_CURRENT;
            if(SDK>=31)flags|=PendingIntent.FLAG_MUTABLE;
            dialog.dismiss();
            sessionId=id;committing=new WeakReference<>(this);
            try(PackageInstaller.Session session=installer.openSession(id)){
                PendingIntent result=PendingIntent.getBroadcast(context,id,callback,flags);
                session.commit(result.getIntentSender());
            }catch(Exception e){
                abandon(context,id);sessionId=-1;
                error("无法启动安装","请检查安装授权和设备可用空间。");
            }
        });
    }
    private static void abandon(Context context,int id){
        try{context.getPackageManager().getPackageInstaller().abandonSession(id);}
        catch(RuntimeException ignored){}
    }

    /** A mutable pending intent is required for PackageInstaller status extras. */
    public static final class Result extends BroadcastReceiver {
        @Override public void onReceive(Context context,Intent intent){
            if(!(context.getPackageName()+".INSTALL_RESULT").equals(intent.getAction()))return;
            int id=intent.getIntExtra(PackageInstaller.EXTRA_SESSION_ID,-1);
            int status=intent.getIntExtra(PackageInstaller.EXTRA_STATUS,PackageInstaller.STATUS_FAILURE);
            Updates updates=committing.get();
            if(id<0)return;
            if(updates==null||updates.closed||id!=updates.sessionId){
                if(status==PackageInstaller.STATUS_PENDING_USER_ACTION)abandon(context,id);
                return;
            }
            updates.result(status,intent);
        }
    }

    private void result(int status,Intent intent){
        if(status==PackageInstaller.STATUS_PENDING_USER_ACTION){
            prompt=intent.getParcelableExtra(Intent.EXTRA_INTENT);
            if(prompt!=null){if(visible)confirm();return;}
            abandon(context,sessionId);
        }
        sessionId=-1;prompt=null;
        if(status==PackageInstaller.STATUS_SUCCESS)return;
        if(status==PackageInstaller.STATUS_FAILURE_ABORTED){context.message("已取消更新");return;}
        String note=status==PackageInstaller.STATUS_FAILURE_STORAGE?"设备空间不足，请清理后重试。":
                status==PackageInstaller.STATUS_FAILURE_BLOCKED?"系统未允许此次安装，请检查应用安装授权。":
                "系统未能安装此版本。当前应用和设置已保留。";
        error("更新未完成",note);
    }

    private void confirm(){
        Intent intent=prompt;prompt=null;
        try{context.startActivity(intent);}
        catch(RuntimeException e){
            abandon(context,sessionId);sessionId=-1;
            error("无法打开安装确认","请检查系统安装器是否可用。");
        }
    }
    void visible(boolean value){
        visible=value;
        if(visible&&prompt!=null)confirm();
    }
    void close(){
        closed=true;generation++;
        if(dialog!=null)dialog.dismiss();
        if(prompt!=null&&sessionId>=0)abandon(context,sessionId);
        worker.shutdownNow();
    }
}
