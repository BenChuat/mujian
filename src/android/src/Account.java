package cn.benchuat.mujian;

import android.graphics.*;
import android.media.ExifInterface;
import android.net.Uri;
import android.text.*;
import android.text.method.*;
import android.util.Base64;
import android.view.*;
import android.widget.*;
import org.json.*;
import java.io.InputStream;
import java.util.regex.*;
import static cn.benchuat.mujian.Api.obj;
import static cn.benchuat.mujian.R.drawable.*;

final class Account {
    private static final int EMAIL=InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_EMAIL_ADDRESS;
    private static final int PASS=InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_PASSWORD;
    private static final int NUMBER=InputType.TYPE_CLASS_NUMBER;
    abstract static class Form extends Page {
        TextView action,notice;
        LinearLayout body;
        Form(Controller a){super(a);}
        void begin(String title,String copy){
            body=pad(col(),narrow(),13,narrow(),32);
            add(body,title(title));gap(body,9);
            add(body,text(copy,15,MUTED,false));gap(body,12);
        }
        EditText password(String label,String hint){
            EditText p=input(body,label,hint,PASS);
            p.setAutofillHints(label.equals("密码")?View.AUTOFILL_HINT_PASSWORD:"newPassword");
            p.setFilters(new InputFilter[]{new InputFilter.LengthFilter(200)});
            return p;
        }
        void submitButton(String name,Runnable submit,EditText last){
            notice=add(body,pad(text("",14,RED,false),2,10));notice.setVisibility(View.GONE);
            gap(body,18);action=add(body,primary(name,0,submit));
            if(last!=null)done(last,submit);
        }
        void issue(String s){notice.setText(s);notice.setVisibility(View.VISIBLE);}
        @Override void fail(int code,String msg){
            if(here()&&notice!=null)issue(msg);else super.fail(code,msg);
        }
        @Override void layout(){
            // Native inputs and IME keep their focus, text and cursor across rotation.
            if(body!=null)pad(body,narrow(),13,narrow(),32);
        }
        void sendCode(TextView b,String path,JSONObject data){
            if(saving)return;
            enable(b,false);b.setText("发送中");
            a.api.post(path,data,info->{
                if(!here())return;
                issue("请查看邮箱中的 6 位验证码。");notice.setTextColor(GREEN);
                countdown(b,60);
            },(code,msg)->{
                enable(b,true);b.setText("获取验证码");fail(code,msg);
            });
        }
        void countdown(TextView b,int left){
            if(disposed)return;
            b.setText(left>0?left+" 秒后重发":"重新获取");
            if(left>0)main.postDelayed(()->countdown(b,left-1),1000);
            else enable(b,true);
        }
        EditText codeRow(EditText email){
            add(body,pad(text("邮箱验证码",14,INK,true),2,15,0,8));
            LinearLayout r=add(body,row());
            EditText digits=grow(r,field("6 位验证码",NUMBER));
            digits.setFilters(new InputFilter[]{new InputFilter.LengthFilter(6)});
            gap(r,9);
            TextView button=add(r,soft("获取验证码",0,()->{}),AUTO,AUTO);
            button.setOnClickListener(v->{
                if(email!=null&&!val(email).contains("@")){email.setError("请输入完整邮箱");return;}
                sendCode(button,email==null?"/api/profile/password/code":"/api/auth/login-code/request",
                        email==null?obj():obj("email",val(email)));
            });
            return digits;
        }
    }

    static final class Login extends Form{
        private String remember;
        private boolean codeMode;
        private EditText who,credential;
        Login(Controller a,String email){super(a);remember=email;}
        @Override View build(){
            begin("欢迎回来","正在登录 "+a.sites.name()+"\n"+a.api.origin);
            LinearLayout modes=add(body,pad(row(),4,4));
            modes.setBackground(bg(PALE,17));
            if(!a.capable("mail"))modes.setVisibility(View.GONE);
            for(int i=0;i<2;i++){
                boolean code=i==1,on=codeMode==code;
                TextView b=grow(modes,btn(code?"邮箱验证码":"密码登录",0,on?GREEN:MUTED,on?WHITE:CLEAR,()->{
                    if(!saving&&code!=codeMode){
                        remember=val(who);codeMode=code;redraw();
                    }
                }));b.setSelected(on);b.setMinHeight(dp(43));
            }
            who=input(body,codeMode?"邮箱":"用户名或邮箱",codeMode?"输入登录邮箱":"输入用户名或邮箱",
                    codeMode?EMAIL:InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS);
            who.setAutofillHints(View.AUTOFILL_HINT_USERNAME);
            if(!codeMode||remember.contains("@"))who.setText(remember);
            credential=codeMode?codeRow(who):password("密码","输入登录密码");
            if(!codeMode)toggle(body,"显示密码",null,false,v->{
                credential.setTransformationMethod(v?HideReturnsTransformationMethod.getInstance():PasswordTransformationMethod.getInstance());
                credential.setSelection(credential.length());
            });
            submitButton("登录",this::login,credential);
            LinearLayout links=add(body,row());
            if(a.capable("registration"))add(links,link("创建账号",()->open("register")),AUTO,AUTO);
            if(a.capable("mail")){
                grow(links,new Space(a));add(links,link("忘记密码",()->open("forgot-password")),AUTO,AUTO);
                add(body,link("验证邮箱或重新发送邮件",()->open("resend")));
            }else add(body,sub("本站未开通邮件服务，忘记密码请联系本站管理员。"));
            return page("账号登录",body);
        }
        private void open(String mode){if(!saving)a.push(new Mail(a,mode,val(who)));}
        void verified(String email){remember=email;codeMode=false;root=null;}
        private void login(){
            String id=val(who),pass=credential.getText().toString();
            if(id.isEmpty()||pass.isEmpty()){issue("请填写完整的登录信息");return;}
            if(codeMode&&(!id.contains("@")||pass.length()!=6)){issue("请填写邮箱和 6 位验证码");return;}
            perform(action,codeMode?"/api/auth/login-code":"/api/auth/login",
                    codeMode?obj("email",id,"code",pass):obj("identifier",id,"password",pass),
                    data->a.signedIn());
        }
        @Override void back(){
            if(!saving)a.cancelIncoming();
            super.back();
        }
    }

    /** Account email links are credentials. Extract the token for the JSON
     * endpoint without fetching a pasted address or following a redirect. */
    static final class Mail extends Form{
        final String mode;
        private final boolean registering,reset,change;
        private String address;
        private boolean sent;
        private EditText email,password,token;
        Mail(Controller a,String name,String value){
            super(a);mode=name;registering="register".equals(mode);reset="forgot-password".equals(mode);
            change="email".equals(mode);address=value.contains("@")?value:"";
        }
        @Override View build(){
            String title=registering?"创建账号":reset?"找回密码":change?"更换邮箱":"验证邮箱";
            if(!sent){
                begin(title,change?"确认新邮箱后，其他设备也需要重新登录。":
                        reset?"我们会向已注册的邮箱发送重置邮件。":"完成邮箱验证后即可登录幕间。");
                email=input(body,change?"新邮箱":"邮箱","输入邮箱地址",EMAIL);email.setText(address);
                if(registering||change)password=password(change?"当前密码":"设置密码",change?"请输入当前密码":"10 至 200 个字符");
                submitButton(reset?"发送重置邮件":"发送验证邮件",this::sendMail,registering||change?password:email);
                add(body,link("已收到邮件，粘贴链接",()->{if(!saving){address=val(email);sent=true;redraw();}}));
            }else{
                begin(reset?"重置密码":"确认邮箱","在邮件中长按"+(reset?"「设置新密码」":"验证按钮")+"复制链接，粘贴到这里即可在 App 内完成。");
                if(!address.isEmpty())add(body,text(address,15,GREEN,true));
                token=input(body,"邮件链接","粘贴完整链接",InputType.TYPE_CLASS_TEXT|InputType.TYPE_TEXT_VARIATION_URI);
                token.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
                if(reset)password=password("新密码","10 至 200 个字符");
                submitButton(reset?"确认重置":"确认邮箱",this::verify,reset?password:token);
                add(body,link("重新申请邮件",()->{if(!saving){sent=false;redraw();}}));
                if(!change)add(body,link("已完成验证，返回登录",()->finish(address)));
            }
            return page("账号安全",body);
        }
        private void sendMail(){
            address=val(email);
            if(!address.contains("@")){issue("请输入完整邮箱");return;}
            JSONObject data=change?obj("new_email",address,"current_password",password.getText().toString()):
                    registering?obj("email",address,"password",password.getText().toString()):obj("email",address);
            perform(action,change?"/api/profile/email":"/api/auth/"+mode,data,r->{
                sent=true;redraw();a.message(r.optString("message","请检查邮箱"));
            });
        }
        private void verify(){
            String url=val(token);
            String base=a.api.origin+(reset?"/reset-password":"/verify-email")+"#token=";
            if(!url.startsWith(base)||!url.substring(base.length()).matches("[a-zA-Z0-9_-]{43}")){
                issue("请粘贴幕间邮件里对应按钮的完整链接");return;
            }
            String value=url.substring(base.length());
            perform(action,reset?"/api/auth/reset":"/api/auth/verify",reset?
                    obj("token",value,"password",password.getText().toString()):obj("token",value),r->{
                a.message(r.optString("message","验证完成"));finish(r.optString("email",address));
            });
        }
        private void finish(String id){
            if(saving)return;
            if(change){a.clearAccount();a.push(new Login(a,id));return;}
            a.pop();
            if(a.current() instanceof Login){((Login)a.current()).verified(id);a.current().redraw();}
        }
    }

    static final class Profile extends Form{
        private boolean setup,removed,reading;
        private Bitmap picture;
        private JSONObject user;
        private EditText username;
        private LinearLayout portrait;
        Profile(Controller a,boolean setup){super(a);this.setup=setup;}
        @Override View build(){
            body=pad(col(),narrow(),12,narrow(),32);busy(body,"正在读取资料");
            return page(setup?"完善个人资料":"个人资料与密码",body);
        }
        @Override void show(boolean first){if(first)load();}
        private void load(){
            a.api.get("/api/native/profile",result->{
                if(disposed)return;
                user=result;setup=result.optBoolean("setup");
                body.removeAllViews();
                if(setup){add(body,title("欢迎来到幕间"));gap(body,7);add(body,sub("确认用户名和头像，开启你的个人库。"));}
                portrait=add(body,center(col()));refreshPicture();
                LinearLayout picks=add(body,center(row()));
                add(picks,soft("更换头像",ic_camera,()->a.portrait(this::select)),AUTO,AUTO);
                gap(picks,9);
                add(picks,link("恢复默认",()->{picture=null;removed=true;refreshPicture();}),AUTO,AUTO);
                username=input(body,"用户名","2 至 32 个字符",InputType.TYPE_CLASS_TEXT);
                username.setText(user.optString("username"));
                add(body,pad(sub("用户名或邮箱均可用于登录"),1,7));
                submitButton(setup?"保存并进入":"保存资料",this::save,username);
                section(body,"账号安全");LinearLayout safety=add(body,card(2));
                menu(safety,ic_user,"登录邮箱",user.optString("email"),setup||!a.capable("mail")?null:()->a.push(new Mail(a,"email","")));
                if(!setup&&a.capable("mail"))menu(safety,ic_lock,"修改密码","通过邮箱验证码确认",()->a.push(new Password(a,user.optString("email"))));
                if(setup)add(body,link("退出登录",this::back));
            },(code,msg)->{
                if(!here())return;
                if(code==401){a.expired();return;}
                error(body,msg,this::load);
            });
        }
        private void refreshPicture(){
            portrait.removeAllViews();gap(portrait,14);
            String name=username==null?user.optString("username"):val(username);
            FrameLayout box=add(portrait,avatar(name,removed||picture!=null?"":user.optString("avatar"),88),88,88);
            if(picture!=null)((ImageView)box.getChildAt(1)).setImageBitmap(picture);
            gap(portrait,14);
        }
        private void select(Uri uri){
            if(!here()||reading||saving)return;
            reading=true;enable(action,false);
            new Thread(()->{
                Bitmap bitmap=null;
                try{
                    BitmapFactory.Options options=new BitmapFactory.Options();
                    options.inJustDecodeBounds=true;
                    try(InputStream in=a.getContentResolver().openInputStream(uri)){BitmapFactory.decodeStream(in,null,options);}
                    if(options.outWidth<=0||options.outHeight<=0)throw new IllegalArgumentException();
                    options.inJustDecodeBounds=false;options.inSampleSize=1;
                    while(Math.max(options.outWidth,options.outHeight)/options.inSampleSize>1024)options.inSampleSize*=2;
                    Bitmap raw;
                    try(InputStream in=a.getContentResolver().openInputStream(uri)){raw=BitmapFactory.decodeStream(in,null,options);}
                    int orientation=1;
                    try(InputStream in=a.getContentResolver().openInputStream(uri)){
                        orientation=new ExifInterface(in).getAttributeInt(ExifInterface.TAG_ORIENTATION,1);
                    }catch(Exception ignored){}
                    int w=raw.getWidth(),h=raw.getHeight(),side=Math.min(w,h);
                    int x=(w-side)/2,y=(h-side)/2;
                    bitmap=Bitmap.createBitmap(128,128,Bitmap.Config.ARGB_8888);
                    Canvas canvas=new Canvas(bitmap);canvas.drawColor(WHITE);
                    int[] turns={0,0,0,180,180,90,90,270,270};
                    if(orientation>1&&orientation<=8){
                        canvas.rotate(turns[orientation],64,64);
                        if(orientation==2||orientation==4||orientation==5||orientation==7)canvas.scale(-1,1,64,64);
                    }
                    canvas.drawBitmap(raw,new Rect(x,y,x+side,y+side),new Rect(0,0,128,128),new Paint(Paint.FILTER_BITMAP_FLAG));
                    raw.recycle();
                }catch(Exception|OutOfMemoryError e){bitmap=null;}
                Bitmap result=bitmap;
                main.post(()->{
                    if(disposed)return;
                    reading=false;enable(action,true);
                    if(result==null)a.message("无法读取图片，请尝试 JPG 或 PNG");
                    else{picture=result;removed=false;refreshPicture();}
                });
            },"avatar-crop").start();
        }
        private static JSONObject pixels(Bitmap picture){
            byte[] rgba=new byte[128*128*4];int[] colors=new int[128*128];
            picture.getPixels(colors,0,128,0,0,128,128);int i=0;
            for(int c:colors){
                rgba[i++]=(byte)Color.red(c);rgba[i++]=(byte)Color.green(c);
                rgba[i++]=(byte)Color.blue(c);rgba[i++]=(byte)255;
            }
            return obj("format","rgba8","width",128,"height",128,"data",Base64.encodeToString(rgba,Base64.NO_WRAP));
        }
        private void save(){
            if(reading)return;
            if(val(username).isEmpty()){username.setError("请填写用户名");return;}
            JSONObject data=picture!=null||removed?obj("username",val(username),"avatar",
                    picture==null?JSONObject.NULL:pixels(picture)):obj("username",val(username));
            perform(action,"/api/profile",data,result->{
                a.message("个人资料已保存");
                if(setup)a.signedIn();else a.pop();
            });
        }
        @Override void back(){
            if(setup&&!saving)confirm("退出登录","完成资料后才能使用个人库。","退出",false,()->{
                a.api.post("/api/auth/logout",obj(),data->a.clearAccount(),(c,m)->a.clearAccount());
            });
            else super.back();
        }
    }

    static final class Password extends Form{
        final String email;
        Password(Controller a,String email){super(a);this.email=email;}
        @Override View build(){
            begin("修改密码","验证码将发送到 "+email+"。修改后其他设备需要重新登录。");
            EditText digits=codeRow(null),newPass=password("新密码","10 至 200 个字符"),again=password("确认新密码","再输入一次新密码");
            submitButton("确认修改",()->{
                String secret=newPass.getText().toString();
                if(!secret.equals(again.getText().toString())){issue("两次密码输入不一致");return;}
                perform(action,"/api/profile/password",obj("code",val(digits),"new_password",secret),r->{
                    a.message("密码已修改");a.pop();
                });
            },again);
            return page("账号安全",body);
        }
    }

    static final class Devices extends Page{
        private LinearLayout list;
        Devices(Controller a){super(a);}
        @Override View build(){
            LinearLayout body=pad(col(),edge(),10,edge(),35);
            add(body,text("只在自己的电脑上添加信任。电脑打开接收页后可直接发送文稿，闲置 30 天后需重新信任。",15,MUTED,false));
            gap(body,15);
            add(body,soft("复制接收网址",ic_copy,()->a.share(a.tv(),true)));
            gap(body,16);list=add(body,col());
            add(body,link("刷新设备",this::load));load();
            return page("信任的设备",body);
        }
        private void load(){
            list.removeAllViews();busy(list,"查找设备");
            a.api.get("/api/cast/devices",data->{
                if(!here())return;
                list.removeAllViews();JSONArray all=data.optJSONArray("items");
                if(all==null||all.length()==0){empty(list,ic_screen,"还没有信任的设备","连接屏幕后，在遥控页中添加信任。",null,null);return;}
                for(int i=0;i<all.length();i++){
                    JSONObject d=all.optJSONObject(i);
                    LinearLayout tile=add(list,card(15)),top=add(tile,row());
                    String name=d.optString("label"),status=d.optString("status"),id=d.optString("id");
                    grow(top,limit(text(name,17,INK,true),2));
                    add(top,badge("online".equals(status)?"可接收":"busy".equals(status)?"放映中":"离线",GREEN,PALE),AUTO,AUTO);
                    add(tile,sub(date(d.optLong("last"))+" 使用"));gap(tile,12);
                    LinearLayout buttons=add(tile,row());
                    grow(buttons,soft("重命名",ic_pen,()->prompt("设备名称","1 至 32 个字",name,"保存",n->edit("rename",id,n))));
                    gap(buttons,9);
                    grow(buttons,btn("移除",ic_trash,RED,WHITE,()->confirm("移除设备","下次连接「"+name+"」时，需要重新输入放映码或使用链接。","移除",true,()->edit("remove",id,""))));
                    gap(list,10);
                }
            },(c,m)->{if(here())error(list,m,this::load);});
        }
        void edit(String action,String id,String name){
            perform(null,"/api/cast/devices",obj("id",id,"label",name,"action",action),r->load());
        }
    }
}
