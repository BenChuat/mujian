package cn.benchuat.mujian;

import android.view.View;
import android.widget.*;
import static cn.benchuat.mujian.R.drawable.*;

final class Guide extends Page {
    Guide(Controller a){super(a);}
    @Override View build(){
        LinearLayout body=pad(col(),edge(),10,edge(),30);
        LinearLayout hero=add(body,pad(col(),19,20));hero.setBackground(bg(GREEN,24));
        LinearLayout headline=add(hero,row());
        LinearLayout title=grow(headline,col());
        add(title,text("先练一遍",23,WHITE,true));gap(title,6);
        add(title,text("三页示例 · 离线可用",13,0xffcfe6d7,false));
        add(headline,new Home.Artwork(a),88,73);gap(hero,14);
        add(hero,btn("用示例练习",ic_book,GREEN,LIME,()->Reader.demo(a)));
        section(body,"用手机控制电脑");
        LinearLayout steps=add(body,card(16));
        step(steps,1,"选择文稿","点封面查看文稿，点「放映」生成本场链接。未登录也能使用站点已开放的公共作品。");
        step(steps,2,"连接屏幕","把放映链接发给电脑，打开后自动连接。公共电脑也可以访问下方固定网址，输入手机上的 8 位放映码。");
        LinearLayout tv=add(steps,pad(row(),10,5,3,5));tv.setBackground(bg(PALE,15));
        TextView link=grow(tv,text(a.tv(),14,GREEN,true));link.setTextIsSelectable(true);
        add(tv,action("复制接收网址",ic_copy,GREEN,CLEAR,()->a.share(a.tv(),true)),44,44);
        gap(steps,20);step(steps,3,"开始遥控","等到屏幕显示第一页即可翻页。讲稿只显示在手机上，切到「同步」可以在画面上指示和标注。");
        section(body,"常见问题");
        LinearLayout answers=add(body,card(3));
        question(answers,"如何连接自建服务器？","在「我的 → 服务器」点扫码连接，扫描自己网站上的手机连接码，或粘贴 HTTPS 网址。核对地址，再点「检查地址」并确认。各站数据互相独立，切换前请先结束放映。");
        question(answers,"只想练习，怎么操作？","点文稿旁的「练习」，在同一屏查看幻灯片与讲稿。拖动分隔条调整比例，点计时按钮开始。退出前可以查看每页用时。个人库中的文稿支持保存记录。");
        question(answers,"手机上的文件怎么放映？","登录后从「文件」选择 PPTX、PPT 或 PDF，也可以从文件管理器分享给幕间。上传前选择临时稿或存入个人库。临时稿会在放映结束或闲置后清理。");
        question(answers,"怎样保留复杂公式和演讲稿？","从同一版 PPTX 按原顺序导出 PDF，每页一张幻灯片。上传时一起选中两份文件，或先选一份再添加另一份。双文件使用 PDF 静态画面，不播放动画和视频。");
        question(answers,"如何设置演讲节奏？","在讲稿区点「设置演讲节奏」，输入总时长并逐页调整。可按保存的排练记录分配。手机发起放映时点「计时」开始。临近本页目标时提示变为琥珀色，超时转红。观众屏看不到提示。");
        question(answers,"如何对比两次练习？","点「重新练习」后再次计时，可与上一轮对比。个人库记录可用作对比基准并同步节奏计划。同版本的两次记录只比较共同计时的页面。");
        question(answers,"怎样用激光笔、批注和缩放？","在「同步」中选择激光笔，按住拖动可留下逐渐消失的轨迹。画笔用于标注，橡皮可擦除笔画。选择移动工具，双指缩放，放大后拖动画面。");
        question(answers,"公共电脑上如何保护资料？","开启「我的 → 先确认屏幕」。只把本场链接发给目标设备，不要信任公共电脑。结束后在手机上点「结束放映」。需要更换电脑时，请重新生成连接入口。");
        question(answers,"如何找回放映记录？","个人库文稿结束时可选择保存或放弃。点封面进入「放映与练习记录」，选择某一页即可查看讲稿和批注。临时稿和公共作品不会保存记录。");
        question(answers,"连接不上或断网怎么办？","请检查两台设备能否访问幕间。网络恢复后，手机会重新同步放映画面。如果放映码过期，重新生成后再输入。断网时仍可查看本指南并用内置示例练习。");
        question(answers,"讲稿为什么是空白的？","部分文件没有演讲者备注。公共作品仅显示作者选择公开的备注，隐藏页不会进入放映或练习。");
        question(answers,"怎样更新应用？","在「我的」点「检查更新」。下载并校验后，按系统提示安装。若系统需要安装授权，可在安装后关闭该授权。");
        return page("使用指南",body);
    }
    private void step(LinearLayout p,int n,String title,String copy){
        if(n==2)gap(p,19);
        LinearLayout h=add(p,row());
        TextView chip=add(h,align(text(String.valueOf(n),14,GREEN,true)),28,28);
        chip.setBackground(bg(LIME,14));gap(h,11);grow(h,text(title,17,INK,true));
        gap(p,8);TextView desc=add(p,text(copy,15,MUTED,false));desc.setLineSpacing(dp(5),1);
        if(n==2)gap(p,10);
    }
    private void question(LinearLayout p,String name,String copy){
        LinearLayout q=menu(p,0,name,null,null);
        ImageView sign=add(q,glyph(ic_down,GREEN,17),27,28);
        TextView answer=add(p,pad(text(copy,15,MUTED,false),14,0,14,16));
        answer.setLineSpacing(dp(5),1);answer.setVisibility(View.GONE);
        tap(q,CLEAR,14,()->{
            boolean open=answer.getVisibility()==View.GONE;
            answer.setVisibility(open?View.VISIBLE:View.GONE);
            sign.animate().rotation(open?180:0).setDuration(165).start();
            q.setSelected(open);
        });
    }
    static final class About extends Page{
        About(Controller a){super(a);}
        @Override View build(){
            LinearLayout body=pad(col(),edge(),20,edge(),35);
            add(body,title("幕间  "+Build.VERSION));gap(body,10);
            add(body,sub("Android 手机控制器 · 放映与练习"));gap(body,26);
            add(body,text("由 benchuat 发起",18,INK,true));gap(body,6);
            TextView source=add(body,sub("原项目官网  https://ppt.benchuat.cn:9696/"));
            source.setTextIsSelectable(true);gap(body,14);
            add(body,sub("非商业使用免费。对外发布修改版或以修改版提供在线服务，须公开对应源码并注明来源。商业使用需另获书面授权。"));
            gap(body,17);
            LinearLayout options=add(body,card(3));
            for(String[] entry:new String[][]{{"使用许可","LICENSE"},{"来源与署名","NOTICE"},{"第三方软件","THIRD_PARTY_NOTICES.md"},{"Apache License 2.0","apache"}}){
                menu(options,ic_book,entry[0],null,()->a.push(new License(a,entry[0],entry[1])));
            }
            return page("关于与许可",body);
        }
    }
    static final class License extends Page{
        private final String title,file;
        License(Controller a,String title,String file){super(a);this.title=title;this.file=file;}
        @Override View build(){
            LinearLayout body=pad(col(),edge(),10,edge(),35);
            String copy="文本不可用";
            if("apache".equals(file))copy=raw(a,R.raw.apache);
            else try(java.util.Scanner scanner=new java.util.Scanner(a.getAssets().open(file),"UTF-8").useDelimiter("\\A")){
                if(scanner.hasNext())copy=scanner.next();
            }catch(java.io.IOException ignored){}
            TextView text=add(body,text(copy,15,INK,false));
            text.setLineSpacing(dp(4),1);text.setTextIsSelectable(true);
            return page(title,body);
        }
    }
}
