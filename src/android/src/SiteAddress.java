package cn.benchuat.mujian;

import java.net.URI;
import java.util.Locale;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;

/** Strict origin parser, shared by typed, saved and scanned addresses. */
final class SiteAddress {
    private SiteAddress(){}
    static String parse(String value,boolean qr){
        String clean=value==null?"":value.trim();
        if(clean.length()>320||clean.isEmpty()||clean.contains("\\")||clean.contains("%"))return null;
        if(!qr&&!clean.contains("://"))clean="https://"+clean;
        try{
            URI u=new URI(clean);
            String host=u.getHost(),path=u.getRawPath(),scheme=u.getScheme(),authority=u.getRawAuthority();
            if(host==null||scheme==null||authority==null||authority.endsWith(":")||host.endsWith(".")
                    ||host.length()>253||u.getRawUserInfo()!=null||u.getRawFragment()!=null
                    ||u.getRawQuery()!=null||u.getPort()==0||u.getPort()>65535)return null;
            if(!"/app/connect".equals(path)&&(qr||!(path.isEmpty()||"/".equals(path))))return null;
            host=host.toLowerCase(Locale.ROOT);
            scheme=scheme.toLowerCase(Locale.ROOT);
            if(!"https".equals(scheme)&&!(Build.TEST&&"http".equals(scheme)&&"127.0.0.1".equals(host)))return null;
            if(!host.matches("[a-z0-9.-]+"))return null;
            for(String label:host.split("\\.",-1)){
                if(label.isEmpty()||label.length()>63||label.startsWith("-")||label.endsWith("-"))return null;
            }
            // Avoid platform-dependent interpretations of shorthand numeric addresses.
            if(host.matches("[0-9.]+")){
                String[] parts=host.split("\\.");
                if(parts.length!=4)return null;
                for(String part:parts)if((part.length()>1&&part.startsWith("0"))||Integer.parseInt(part)>255)return null;
            }
            int port=u.getPort();
            if(!authority.equalsIgnoreCase(host+(port<0?"":":"+port)))return null;
            boolean standard=port<0||port==("https".equals(scheme)?443:80);
            return scheme+"://"+host+(standard?"":":"+port);
        }catch(Exception invalid){return null;}
    }
    static String key(String kind,String origin){
        if(Build.ORIGIN.equals(origin))return kind; // keep existing official sessions on upgrade
        try{
            byte[] bytes=MessageDigest.getInstance("SHA-256").digest(origin.getBytes(StandardCharsets.US_ASCII));
            StringBuilder key=new StringBuilder(kind).append('_');
            for(byte b:bytes)key.append(Integer.toHexString((b&255)+256).substring(1));
            return key.toString();
        }catch(NoSuchAlgorithmException impossible){throw new AssertionError(impossible);}
    }
}
