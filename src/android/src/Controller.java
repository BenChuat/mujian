package cn.benchuat.mujian;

import android.app.Activity;
import android.content.*;
import android.content.res.Configuration;
import android.graphics.Color;
import android.net.Uri;
import android.os.*;
import android.view.*;
import android.view.inputmethod.InputMethodManager;
import android.widget.*;
import java.util.ArrayList;
import java.util.function.Consumer;
import java.util.regex.Pattern;
import org.json.*;
import static cn.benchuat.mujian.Ui.*;
import static cn.benchuat.mujian.Api.obj;

/** Single native task. No URL is ever treated as an app destination. */
public final class Controller extends Activity {
    private static final int DOCUMENT=21, SAVE=22, AVATAR=23, SCAN=25, COMPANION=26;
    SiteBook sites;
    String tv(){return api.origin+"/tv";}
    boolean capable(String option){return sites.capable(option);}
    String loginLabel(){return capable("registration")?"登录或创建账号":"登录";}
    private final ArrayList<Page> pages=new ArrayList<>();
    private FrameLayout frame;
    private String destination,replaces,primaryKey;
    private Consumer<Uri> avatar;
    private boolean dark,volumeConsumed,refreshing,starting;
    private int refreshId;
    private JSONObject me=new JSONObject(),incoming;
    private Home home;
    private Toast toast;
    boolean foreground,ready;
    Files files;
    Api api;
    Updates updates;
    SharedPreferences prefs;
    Ui.Sheet sheet;

    @Override protected void onCreate(Bundle state){
        super.onCreate(state);
        sites=new SiteBook(this);
        api=new Api(this,sites.origin());
        prefs=getSharedPreferences(SiteAddress.key("controls",api.origin),0);
        files=new Files(this);updates=new Updates(this);
        frame=new FrameLayout(this);setContentView(frame);
        if(android.os.Build.VERSION.SDK_INT>=30){
            getWindow().setDecorFitsSystemWindows(false);
            frame.setOnApplyWindowInsetsListener((v,i)->{
                android.graphics.Insets bars=i.getInsets(WindowInsets.Type.systemBars()|
                        WindowInsets.Type.ime()|WindowInsets.Type.displayCutout());
                v.setPadding(bars.left,bars.top,bars.right,bars.bottom);return WindowInsets.CONSUMED;
            });
            frame.requestApplyInsets();
        }
        if(android.os.Build.VERSION.SDK_INT>=33){
            setRecentsScreenshotEnabled(false);
            getOnBackInvokedDispatcher().registerOnBackInvokedCallback(
                    android.window.OnBackInvokedDispatcher.PRIORITY_DEFAULT,this::back);
        }
        if(!sites.selected()){
            Servers choose=new Servers(this,true);pages.add(choose);mount(choose,0);
            return;
        }
        boolean restored=state!=null&&api.origin.equals(state.getString("site"));
        reset(restored?state.getInt("tab",0):0);
        if(!restored)receive(getIntent());
        else destination=state.getString("save");
        refresh();
    }
    @Override protected void onSaveInstanceState(Bundle out){
        if(home!=null){out.putInt("tab",home.tab);out.putString("site",api.origin);}
        if(destination!=null)out.putString("save",destination);
        super.onSaveInstanceState(out);
    }
    private void theme(boolean value){
        dark=value;
        Window w=getWindow();
        int color=value?DARK:PAPER;
        frame.setBackgroundColor(color);
        if(android.os.Build.VERSION.SDK_INT>=30){
            w.setNavigationBarContrastEnforced(false);
            WindowInsetsController c=w.getInsetsController();
            if(c!=null){
                int flags=WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS|WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                c.setSystemBarsAppearance(value?0:flags,flags);
            }
            w.setStatusBarColor(Color.TRANSPARENT);w.setNavigationBarColor(Color.TRANSPARENT);
        }else{
            w.setStatusBarColor(color);w.setNavigationBarColor(value?DARK:GREEN);
            w.getDecorView().setSystemUiVisibility(value?0:View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR);
        }
    }
    @Override public void onWindowFocusChanged(boolean focus){
        super.onWindowFocusChanged(focus);
        if(focus&&frame!=null)theme(dark);
    }
    void awake(){
        if(current()!=null&&current().awake()&&foreground)getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        else getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
    }
    void keyboardOff(){
        getSystemService(InputMethodManager.class).hideSoftInputFromWindow(frame.getWindowToken(),0);
    }
    private void leave(){
        keyboardOff();
        if(sheet!=null)sheet.dismiss();
        Page old=current();if(old!=null)old.hide();
    }
    Page current(){return pages.isEmpty()?null:pages.get(pages.size()-1);}
    void push(Page p){
        leave();pages.add(p);mount(p,1);p.show(true);
    }
    void pop(){
        if(pages.size()<2){moveTaskToBack(true);return;}
        leave();pages.remove(pages.size()-1).close();
        Page p=current();mount(p,-1);p.show(false);
        offerFile();
    }
    void reset(int tab){
        leave();for(Page p:pages)p.close();pages.clear();
        home=new Home(this,tab);pages.add(home);mount(home,0);home.show(true);
    }
    void redraw(Page p){
        p.root=null;mount(p,0);
    }
    private void mount(Page p,int direction){
        frame.removeAllViews();
        if(p.root==null)p.root=p.build();
        theme(p.dark());awake();
        frame.addView(p.root);
        if(direction!=0){
            p.root.setTranslationX(direction*frame.getResources().getDisplayMetrics().density*18);
            p.root.setAlpha(.55f);
            p.root.animate().alpha(1).translationX(0).setDuration(165).start();
        }
    }
    void back(){Page p=current();if(p!=null)p.back();}
    @Override public void onBackPressed(){back();}
    @Override public void onConfigurationChanged(Configuration config){
        super.onConfigurationChanged(config);
        if(current()!=null)current().layout();
        if(sheet!=null)sheet.dialog.getWindow().setLayout(Math.min(current().dp(520),current().dp(current().width()-12)),Ui.AUTO);
    }
    boolean pref(String key){return prefs.getBoolean(key,"vibrate".equals(key));}
    void pulse(){
        if(!foreground||!pref("vibrate"))return;
        Vibrator v=(Vibrator)getSystemService(VIBRATOR_SERVICE);
        if(v!=null&&v.hasVibrator())v.vibrate(VibrationEffect.createOneShot(19,72));
    }
    @Override public boolean dispatchKeyEvent(KeyEvent e){
        int key=e.getKeyCode();
        if(key==KeyEvent.KEYCODE_VOLUME_UP||key==KeyEvent.KEYCODE_VOLUME_DOWN){
            if(e.getAction()==KeyEvent.ACTION_UP&&volumeConsumed){volumeConsumed=false;return true;}
            if(foreground&&sheet==null&&current()!=null&&pref("volume")&&e.getAction()==KeyEvent.ACTION_DOWN){
                if(volumeConsumed||current().volume(key==KeyEvent.KEYCODE_VOLUME_UP?-1:1)){
                    volumeConsumed=true;return true;
                }
            }
        }
        return super.dispatchKeyEvent(e);
    }
    @Override protected void onResume(){
        super.onResume();foreground=true;updates.visible(true);
        if(current()!=null)current().foreground();awake();offerFile();
    }
    @Override protected void onPause(){
        foreground=false;volumeConsumed=false;updates.visible(false);
        if(current()!=null)current().background();awake();super.onPause();
    }
    @Override protected void onDestroy(){
        for(Page p:pages)p.close();pages.clear();
        if(sheet!=null)sheet.dismiss();
        updates.close();files.close();api.close();super.onDestroy();
    }
    @Override public void onTrimMemory(int level){
        super.onTrimMemory(level);
        if(api!=null&&level>=TRIM_MEMORY_RUNNING_LOW)api.trim();
    }

    void message(String s){
        runOnUiThread(()->{
            if(isFinishing()||isDestroyed())return;
            if(toast!=null)toast.cancel();
            toast=Toast.makeText(this,s,Toast.LENGTH_SHORT);toast.show();
        });
    }
    JSONObject user(){return me.optJSONObject("user");}
    JSONObject cast(){return me.optJSONObject("current");}
    JSONArray temps(){return me.optJSONArray("temps");}
    void updateCard(JSONObject card){
        // A snapshot started before this control or socket event must not
        // re-open an ended invitation or replace the active screen.
        if(refreshing){refreshId++;refreshing=false;}
        try{me.put("current",card);}catch(JSONException ignored){}
    }
    boolean same(JSONObject doc,String source){
        return cast()!=null&&cast().optString("source").equals(source)&&cast().optString("doc").equals(doc.optString("id"));
    }
    void refresh(){
        if(refreshing||!sites.selected())return;
        refreshing=true;int id=++refreshId;
        api.get("/api/cast/me",data->{
            if(id!=refreshId)return;
            refreshing=false;
            JSONObject old=user();
            if(old!=null&&data.optJSONObject("user")==null){expired();return;}
            me=data;ready=true;sites.refresh(data.optJSONObject("instance"));
            if(current()==home)home.refreshed(null);
            if(user()==null&&api.has("ppt_profile_setup")&&current()==home){
                push(new Account.Profile(this,true));return;
            }
            if(current()==home&&cast()==null&&foreground)updates.probe(()->home.updateHint());
            offerFile();
        },(code,msg)->{
            if(id!=refreshId)return;
            refreshing=false;
            if(current()==home)home.refreshed(msg);
        });
    }
    void signedIn(){
        api.invalidate();refreshId++;refreshing=starting=false;ready=false;me=obj();reset(0);refresh();
    }
    void expired(){clearAccount();message("登录已过期，请重新登录");}
    void clearAccount(){
        api.logout();refreshId++;refreshing=starting=false;ready=false;me=obj();incoming=null;files.forget();
        reset(2);refresh();
    }
    void login(){push(new Account.Login(this,""));}
    void servers(){push(new Servers(this,false));}
    void scan(){
        try{startActivityForResult(new Intent(this,ScanActivity.class),SCAN);}
        catch(ActivityNotFoundException e){message("扫码不可用，请手动输入网址");}
    }
    void switchSite(String url,JSONObject info){
        if(cast()!=null||starting){message("请先结束放映，再切换服务器");return;}
        if(files.busy()||destination!=null){message("请等待文件传输完成");return;}
        if(sites.selected()&&url.equals(api.origin)){pop();return;}
        if(!sites.select(url,info)){message("无法保存站点，请稍后重试");return;}
        if(sites.selected())setIntent(new Intent(this,Controller.class));
        refreshId++;api.invalidate();cancelIncoming();
        recreate();
    }
    void cancelIncoming(){
        if(incoming!=null){incoming=null;files.forget();replaces=null;}
    }
    void launch(JSONObject item,String source){
        if(starting)return;
        if(same(item,source)){push(new Live(this,cast()));return;}
        JSONObject previous=cast();
        if(previous==null){start(item,source,null,false);return;}
        Ui.Sheet s=home.new Sheet("切换放映文稿");
        s.describe("当前是《"+previous.optString("title")+"》。切换到《"+item.optString("title")+"》后，原屏幕将断开，需要重新连接。");
        if(previous.optBoolean("paired")&&"library".equals(previous.optString("source")))
            s.choose("保存本场记录并切换",R.drawable.ic_check,()->start(item,source,previous,true));
        s.choose(previous.optBoolean("paired")?"不保存，切换文稿":"撤销旧链接并切换",R.drawable.ic_reset,()->start(item,source,previous,false));
        s.apply("保留当前放映",R.drawable.ic_screen,()->{});s.show();
    }
    private void start(JSONObject doc,String source,JSONObject previous,boolean save){
        if(starting)return;
        JSONObject body=obj("id",doc.optString("id"),"source",source,"confirm",pref("confirm"));
        try{if(previous!=null)body.put("replace",previous.getString("id")).put("paired",previous.optBoolean("paired")).put("save",save);}
        catch(JSONException e){refresh();return;}
        starting=true;Page caller=current();
        api.post("/api/cast/start",body,card->{
            starting=false;updateCard(card);
            if(current()==caller&&foreground)push(new Live(this,card));
            else if(current()==home)home.refreshed(null);
        },(code,msg)->{starting=false;message(msg);refresh();});
    }
    void share(String link,boolean copy){
        if(!foreground||!link.matches(Pattern.quote(tv())+"(#[A-Za-z0-9_-]{43})?")){message("请刷新放映入口");return;}
        if(copy){
            ClipData clip=ClipData.newPlainText("幕间放映",link);
            PersistableBundle flags=new PersistableBundle();
            flags.putBoolean("android.content.extra.IS_SENSITIVE",true);
            clip.getDescription().setExtras(flags);
            try{
                getSystemService(ClipboardManager.class).setPrimaryClip(clip);
                message(link.equals(tv())?"已复制接收网址":"已复制本场放映链接");
            }catch(SecurityException e){message("无法使用剪贴板，请分享链接或使用放映码");}
        }else{
            Intent send=new Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT,link);
            try{startActivity(Intent.createChooser(send,"分享本场放映链接"));}
            catch(ActivityNotFoundException e){message("无法分享，请复制链接或使用放映码");}
        }
    }

    void choose(String previous){
        if(user()==null){login();return;}
        replaces=previous;
        picker(new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                .setType("*/*").putExtra(Intent.EXTRA_MIME_TYPES,Files.TYPES)
                .putExtra(Intent.EXTRA_ALLOW_MULTIPLE,true),DOCUMENT);
    }
    void companion(String key,boolean wantPdf){
        primaryKey=key;
        picker(new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*")
                .putExtra(Intent.EXTRA_MIME_TYPES,new String[]{Files.TYPES[wantPdf?2:0],Files.TYPES[3]}),COMPANION);
    }
    void portrait(Consumer<Uri> accept){
        avatar=accept;
        picker(new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("image/*"),AVATAR);
    }
    void save(String path,String title,String extension){
        if(user()==null){message("登录后才能下载文稿");login();return;}
        String name=title.replaceAll("[\\\\/\\p{Cntrl}:*?\"<>|]","_");
        if(name.length()>65)name=name.substring(0,65);
        destination=path;
        String type=Files.TYPES["pptx".equals(extension)?0:"ppt".equals(extension)?1:2];
        picker(new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                .setType(type).putExtra(Intent.EXTRA_TITLE,name+"."+extension),SAVE);
    }
    private void picker(Intent intent,int request){
        try{startActivityForResult(intent,request);}
        catch(ActivityNotFoundException e){
            avatar=null;destination=null;replaces=null;primaryKey=null;message("没有可用的文件管理器");
        }
    }
    @Override protected void onActivityResult(int code,int result,Intent intent){
        super.onActivityResult(code,result,intent);
        Uri uri=result==RESULT_OK&&intent!=null?intent.getData():null;
        ClipData clips=result==RESULT_OK&&intent!=null?intent.getClipData():null;
        if(uri==null&&clips!=null&&clips.getItemCount()==1)uri=clips.getItemAt(0).getUri();
        if(uri!=null&&!"content".equals(uri.getScheme()))uri=null;
        // Keep every activity result in this switch. Duplicate request codes must fail at compile time.
        switch(code){
            case SCAN:
                if(current() instanceof Servers&&result==RESULT_OK&&intent!=null)
                    ((Servers)current()).scanned(intent.getStringExtra("site"));
                break;
            case Updates.SETTINGS:
                updates.returnedFromSettings();break;
            case AVATAR:
                if(avatar!=null&&uri!=null)avatar.accept(uri);
                avatar=null;break;
            case DOCUMENT:
                if(clips!=null&&clips.getItemCount()>1){
                    if(clips.getItemCount()!=2||clips.getItemAt(1).getUri()==null){
                        message("请选择一份文稿，或同时选择一份 PPTX 和一份 PDF");replaces=null;
                    }else files.choose(clips.getItemAt(0).getUri(),clips.getItemAt(1).getUri(),null);
                }else if(uri!=null)files.choose(uri);
                else replaces=null;
                break;
            case COMPANION:
                if(primaryKey!=null&&uri!=null&&current() instanceof Library.Upload)files.choose(uri,null,primaryKey);
                primaryKey=null;break;
            case SAVE:
                if(destination!=null&&uri!=null)files.download(destination,uri);
                destination=null;break;
            default:break;
        }
    }
    @Override protected void onNewIntent(Intent intent){super.onNewIntent(intent);if(!sites.selected())setIntent(intent);else receive(intent);}
    private void receive(Intent intent){
        if(intent==null||!Intent.ACTION_SEND.equals(intent.getAction()))return;
        if(current() instanceof Library.Upload){message("请先完成当前文稿的上传或退出");return;}
        try{
            Uri file=intent.getParcelableExtra(Intent.EXTRA_STREAM);
            if(file==null&&intent.getClipData()!=null&&intent.getClipData().getItemCount()>0)
                file=intent.getClipData().getItemAt(0).getUri();
            if(file==null||!"content".equals(file.getScheme())){message("请先下载文稿，再分享文件本身");return;}
            replaces=null;files.choose(file);
        }catch(RuntimeException e){message("文件不可用，请从手机重新选择");}
    }
    void send(JSONObject value){
        runOnUiThread(()->{
            if(isFinishing()||isDestroyed())return;
            if("file".equals(value.optString("type"))){incoming=value;offerFile();}
            else if(current() instanceof Library.Upload)((Library.Upload)current()).event(value);
        });
    }
    void offerFile(){
        if(incoming==null||!ready||!foreground||sheet!=null)return;
        if(current()==home||current() instanceof Library.Detail){
            if(user()==null){message("请登录后上传这份文件");login();return;}
            JSONObject file=incoming;incoming=null;
            push(new Library.Upload(this,file,replaces));replaces=null;
        }
    }
}
