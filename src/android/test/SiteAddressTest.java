package cn.benchuat.mujian;

/** Host-side regression checks. No SDK, DNS, server, user data or signing key. */
final class Build {
    static final String ORIGIN="https://official.example.org";
    static boolean TEST=false;
}
public class SiteAddressTest {
    static int tests;
    static void eq(String expected,String actual){
        tests++;
        if(!java.util.Objects.equals(expected,actual))throw new AssertionError("case "+tests+": "+actual);
    }
    public static void main(String[] args){
        String good="https://slides.example.org:8443";
        eq(good,SiteAddress.parse("Slides.example.org:8443",false));
        eq(good,SiteAddress.parse(" "+good+"/ ",false));
        eq(good,SiteAddress.parse(good+"/app/connect",true));
        eq("https://example.org",SiteAddress.parse("https://EXAMPLE.org:443/",false));
        eq(null,SiteAddress.parse(good,true));
        eq(null,SiteAddress.parse("slides.example.org/app/connect",true));
        for(String value:new String[]{"",null,"http://slides.example.org","https://guest@example.invalid",
                "https://example.org@another.org","https://example.org/#room","https://example.org/tv",
                "https://example.org/app/connect?token=fake","https://example.org/app/connect#fake",
                "https://example.org//app/connect","https://example.org\\@elsewhere",
                "https://example.org:0","https://example.org:65536","https://example.org:",
                "https://a..org","https://example.org.","https://127.1","https://0127.0.0.1",
                "http://127.0.0.1:8083","https://host/%2e/app/connect","https://\u202espoof.org","file:///etc/test",
                "javascript:alert(1)","mailto:abc@example.org","https://another\n.example.org"}){
            eq(null,SiteAddress.parse(value,false));eq(null,SiteAddress.parse(value,true));
        }
        eq("native_session",SiteAddress.key("native_session",Build.ORIGIN));
        String a=SiteAddress.key("native_session",good);
        eq(a,SiteAddress.key("native_session",good));
        if(a.equals(SiteAddress.key("native_session","https://slides.example.org:8444"))||
                a.equals(SiteAddress.key("controls",good)))throw new AssertionError("storage overlap");
        Build.TEST=true;
        eq("http://127.0.0.1:8083",SiteAddress.parse("http://127.0.0.1:8083/app/connect",true));
        eq(null,SiteAddress.parse("http://localhost:8083",false));
        eq(null,SiteAddress.parse("http://slides.example.org:8083/app/connect",true));
        System.out.println(tests+" address cases plus domain, port and namespace isolation OK");
    }
}
