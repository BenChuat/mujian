package cn.benchuat.mujian;

import android.Manifest;
import android.app.Activity;
import android.content.*;
import android.content.pm.PackageManager;
import android.graphics.*;
import android.hardware.camera2.*;
import android.hardware.camera2.params.StreamConfigurationMap;
import android.media.Image;
import android.media.ImageReader;
import android.net.Uri;
import android.os.*;
import android.util.Size;
import android.view.*;
import android.widget.*;
import com.google.zxing.BinaryBitmap;
import com.google.zxing.LuminanceSource;
import com.google.zxing.PlanarYUVLuminanceSource;
import com.google.zxing.RGBLuminanceSource;
import com.google.zxing.common.HybridBinarizer;
import com.google.zxing.qrcode.QRCodeReader;
import java.io.InputStream;
import java.nio.ByteBuffer;
import java.util.Arrays;
import static cn.benchuat.mujian.Ui.*;

/** Private native scanner. Camera frames and selected images stay on this device. */
public final class ScanActivity extends Activity implements TextureView.SurfaceTextureListener {
    private static final int PHOTO=31, PERMISSION=32;
    private final HandlerThread worker=new HandlerThread("mujian-qr");
    private Handler decode;
    private TextureView preview;
    private TextView status;
    private CameraDevice camera;
    private CameraCaptureSession session;
    private ImageReader frames;
    private Surface display;
    private boolean active,opening,found;
    private volatile int generation;
    private long lastFrame,lastInvalid;
    private int dp(int size){return Math.round(size*getResources().getDisplayMetrics().density);}
    private TextView button(LinearLayout body,String label,int fill,int ink,Runnable fn){
        TextView t=new TextView(this);t.setText(label);t.setTextSize(16);t.setTextColor(ink);
        t.setGravity(Gravity.CENTER);t.setTypeface(Typeface.DEFAULT_BOLD);t.setMinHeight(dp(52));
        android.graphics.drawable.GradientDrawable bg=new android.graphics.drawable.GradientDrawable();
        bg.setCornerRadius(dp(17));bg.setColor(fill);t.setBackground(bg);
        if(fn!=null)t.setOnClickListener(v->fn.run());
        body.addView(t,ALL,AUTO);return t;
    }
    @Override protected void onCreate(Bundle state){
        super.onCreate(state);
        worker.start();decode=new Handler(worker.getLooper());
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        LinearLayout body=new LinearLayout(this);body.setOrientation(LinearLayout.VERTICAL);
        body.setBackgroundColor(DARK);body.setGravity(Gravity.CENTER_HORIZONTAL);
        if(android.os.Build.VERSION.SDK_INT>=30){
            getWindow().setDecorFitsSystemWindows(false);
            body.setOnApplyWindowInsetsListener((v,insets)->{
                Insets bars=insets.getInsets(WindowInsets.Type.systemBars()|WindowInsets.Type.displayCutout());
                v.setPadding(bars.left+dp(20),bars.top+dp(8),bars.right+dp(20),bars.bottom+dp(6));
                return WindowInsets.CONSUMED;
            });
        }else body.setPadding(dp(20),dp(10),dp(20),dp(6));
        setContentView(body);
        button(body,"扫描服务器连接码",DARK,WHITE,null).setTextSize(20);
        FrameLayout hole=new FrameLayout(this);
        body.addView(hole,new LinearLayout.LayoutParams(ALL,0,1));
        preview=new TextureView(this);preview.setSurfaceTextureListener(this);
        hole.addView(preview,ALL,ALL);
        hole.addView(new View(this){
            private final Paint pen=new Paint(Paint.ANTI_ALIAS_FLAG);
            @Override protected void onDraw(Canvas canvas){
                float w=getWidth(),h=getHeight(),side=Math.min(w,h)*.82f;
                RectF box=new RectF((w-side)/2,(h-side)/2,(w+side)/2,(h+side)/2);
                pen.setColor(LIME);pen.setStrokeWidth(dp(3));pen.setStyle(Paint.Style.STROKE);
                canvas.drawRoundRect(box,dp(18),dp(18),pen);
            }
        },ALL,ALL);
        status=button(body,"请对准网站「手机连接码」页面的二维码",DARK,SOFT,null);
        status.setTextSize(14);status.setPadding(0,dp(14),0,dp(14));
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        button(body,"从相册选择二维码",LIME,GREEN,this::photo);
        button(body,"返回手动输入",DARK,WHITE,this::finish);
        if(state==null&&!granted())requestPermissions(new String[]{Manifest.permission.CAMERA},PERMISSION);
    }
    private boolean granted(){return checkSelfPermission(Manifest.permission.CAMERA)==PackageManager.PERMISSION_GRANTED;}
    @Override public void onRequestPermissionsResult(int id,String[] names,int[] results){
        super.onRequestPermissionsResult(id,names,results);
        if(id==PERMISSION){if(granted())open();else unavailable();}
    }
    private void unavailable(){status.setText("无法使用相机。可从相册选择二维码，或返回手动输入网址。");}
    @Override protected void onResume(){super.onResume();active=true;if(granted())open();else unavailable();}
    @Override protected void onPause(){active=false;stop();super.onPause();}
    @Override protected void onDestroy(){stop();worker.quitSafely();super.onDestroy();}
    @Override public void onSurfaceTextureAvailable(SurfaceTexture s,int w,int h){open();}
    @Override public boolean onSurfaceTextureDestroyed(SurfaceTexture s){stop();return true;}
    @Override public void onSurfaceTextureSizeChanged(SurfaceTexture s,int w,int h){stop();open();}
    @Override public void onSurfaceTextureUpdated(SurfaceTexture s){}
    private void stop(){
        generation++;opening=false;
        if(session!=null){session.close();session=null;}
        if(camera!=null){camera.close();camera=null;}
        if(display!=null){display.release();display=null;}
        if(frames!=null){ImageReader old=frames;frames=null;decode.post(old::close);}
    }
    private void open(){
        if(!active||found||opening||!preview.isAvailable()||camera!=null||!granted())return;
        int n=++generation;opening=true;
        try{
            CameraManager manager=getSystemService(CameraManager.class);
            String id=null;
            for(String candidate:manager.getCameraIdList()){
                Integer facing=manager.getCameraCharacteristics(candidate).get(CameraCharacteristics.LENS_FACING);
                if(id==null)id=candidate;
                if(facing!=null&&facing==CameraCharacteristics.LENS_FACING_BACK){id=candidate;break;}
            }
            if(id==null)throw new IllegalStateException();
            CameraCharacteristics cc=manager.getCameraCharacteristics(id);
            StreamConfigurationMap map=cc.get(CameraCharacteristics.SCALER_STREAM_CONFIGURATION_MAP);
            Size size=null;
            for(Size v:map.getOutputSizes(ImageFormat.YUV_420_888)){
                if(v.getWidth()>1280||v.getHeight()>960||!Arrays.asList(map.getOutputSizes(SurfaceTexture.class)).contains(v))continue;
                if(size==null||v.getWidth()*v.getHeight()>size.getWidth()*size.getHeight())size=v;
            }
            if(size==null)throw new IllegalStateException();
            int w=size.getWidth(),h=size.getHeight();
            SurfaceTexture texture=preview.getSurfaceTexture();texture.setDefaultBufferSize(w,h);
            Integer orientation=cc.get(CameraCharacteristics.SENSOR_ORIENTATION);
            float ratio=(orientation!=null&&orientation%180!=0)?(float)h/w:(float)w/h;
            float diff=ratio*preview.getHeight()/preview.getWidth();
            Matrix matrix=new Matrix();matrix.setScale(Math.max(1f,diff),Math.max(1f,1/diff),preview.getWidth()/2f,preview.getHeight()/2f);
            preview.setTransform(matrix);
            display=new Surface(texture);
            frames=ImageReader.newInstance(w,h,ImageFormat.YUV_420_888,3);
            frames.setOnImageAvailableListener(reader->frame(reader,n),decode);
            manager.openCamera(id,new CameraDevice.StateCallback(){
                @Override public void onOpened(CameraDevice d){
                    if(generation!=n||!active){d.close();return;}
                    opening=false;camera=d;
                    try{
                        Surface image=frames.getSurface();
                        CaptureRequest.Builder req=d.createCaptureRequest(CameraDevice.TEMPLATE_PREVIEW);
                        req.addTarget(display);req.addTarget(image);
                        int[] modes=cc.get(CameraCharacteristics.CONTROL_AF_AVAILABLE_MODES);
                        if(modes!=null)for(int mode:modes)if(mode==CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_PICTURE)
                            req.set(CaptureRequest.CONTROL_AF_MODE,mode);
                        d.createCaptureSession(Arrays.asList(display,image),new CameraCaptureSession.StateCallback(){
                            @Override public void onConfigured(CameraCaptureSession s){
                                if(generation!=n||!active){s.close();return;}
                                session=s;
                                try{
                                    s.setRepeatingRequest(req.build(),null,null);
                                    status.setText("请对准网站「手机连接码」页面的二维码");
                                }catch(Exception e){stop();unavailable();}
                            }
                            @Override public void onConfigureFailed(CameraCaptureSession s){
                                s.close();if(generation==n){stop();unavailable();}
                            }
                        },null);
                    }catch(Exception e){stop();unavailable();}
                }
                @Override public void onDisconnected(CameraDevice d){d.close();if(generation==n){stop();unavailable();}}
                @Override public void onError(CameraDevice d,int code){onDisconnected(d);}
            },null);
        }catch(Exception e){stop();unavailable();}
    }
    private void frame(ImageReader reader,int n){
        if(n!=generation)return;
        try(Image image=reader.acquireLatestImage()){
            long now=SystemClock.elapsedRealtime();
            if(image==null||now-lastFrame<200)return;
            lastFrame=now;
            int width=image.getWidth(),height=image.getHeight();
            Image.Plane plane=image.getPlanes()[0];
            if(plane.getPixelStride()!=1)return;
            ByteBuffer bytes=plane.getBuffer();int start=bytes.position();
            byte[] y=new byte[width*height];
            for(int r=0;r<height;r++){
                bytes.position(start+r*plane.getRowStride());bytes.get(y,r*width,width);
            }
            String raw=read(new PlanarYUVLuminanceSource(y,width,height,0,0,width,height,false));
            if(raw!=null&&n==generation)runOnUiThread(()->{if(n==generation)result(raw);});
        }catch(RuntimeException ignored){}
    }
    private static String read(LuminanceSource source){
        try{return new QRCodeReader().decode(new BinaryBitmap(new HybridBinarizer(source))).getText();}
        catch(Exception invalid){return null;}
    }
    private void result(String raw){
        if(found||isFinishing()||isDestroyed())return;
        if(SiteAddress.parse(raw,true)==null){
            if(raw==null||SystemClock.elapsedRealtime()-lastInvalid>1500){
                lastInvalid=SystemClock.elapsedRealtime();
                status.setText("没有识别到服务器连接码，请使用网站「手机连接码」页面的二维码。");
            }
            return;
        }
        found=true;setResult(RESULT_OK,new Intent().putExtra("site",raw));finish();
    }
    private void photo(){
        try{startActivityForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE).setType("image/*"),PHOTO);}
        catch(ActivityNotFoundException e){status.setText("相册不可用，请返回手动输入网址。");}
    }
    @Override protected void onActivityResult(int request,int code,Intent intent){
        super.onActivityResult(request,code,intent);
        if(request!=PHOTO||code!=RESULT_OK||intent==null)return;
        Uri uri=intent.getData();
        if(uri==null||!"content".equals(uri.getScheme()))return;
        status.setText("正在本机识别…");
        decode.post(()->{
            String text=null;
            try{
                BitmapFactory.Options o=new BitmapFactory.Options();o.inJustDecodeBounds=true;
                try(InputStream in=getContentResolver().openInputStream(uri)){BitmapFactory.decodeStream(in,null,o);}
                o.inJustDecodeBounds=false;o.inSampleSize=1;
                while(Math.max(o.outWidth,o.outHeight)/o.inSampleSize>2048)o.inSampleSize*=2;
                Bitmap bmp;
                try(InputStream in=getContentResolver().openInputStream(uri)){bmp=BitmapFactory.decodeStream(in,null,o);}
                if(bmp!=null){
                    int w=bmp.getWidth(),h=bmp.getHeight();int[] rgb=new int[w*h];
                    bmp.getPixels(rgb,0,w,0,0,w,h);bmp.recycle();
                    text=read(new RGBLuminanceSource(w,h,rgb));
                }
            }catch(Exception|OutOfMemoryError ignored){}
            String raw=text;runOnUiThread(()->result(raw));
        });
    }
}
