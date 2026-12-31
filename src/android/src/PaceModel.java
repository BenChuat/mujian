package cn.benchuat.mujian;

/** Milliseconds in visible page order. -1 means unvisited, including in a reference. */
final class PaceModel {
    private PaceModel(){}
    static long sum(long[] values){
        long total=0;
        if(values!=null)for(long ms:values)if(ms>0)total+=ms;
        return total;
    }
    static long[] distribute(int seconds,int count,long[] reference){
        if(count<1||seconds<count||seconds>86400)return new long[0];
        int measured=0;
        if(reference!=null&&reference.length==count)for(long ms:reference)if(ms>0)measured++;
        if(measured==0)reference=null;
        double mean=reference==null?1:(double)sum(reference)/measured;
        double[] weights=new double[count];
        double total=0,weight=0;
        for(int i=0;i<count;i++){
            weights[i]=(reference==null||reference[i]<0)?mean:reference[i];
            total+=weights[i];
        }
        long previous=0;
        long[] values=new long[count];
        for(int i=0;i<count;i++){
            weight+=weights[i];
            long end=Math.round((seconds-count)*weight/total);
            values[i]=(end-previous+1)*1000;
            previous=end;
        }
        return values;
    }
    static final class Status {
        final long drift,left,remaining,goal;
        final int state;
        Status(long[] plan,long[] spent,int page,long extra){
            long offset=0,total=0;
            for(int i=0;i<plan.length;i++){
                if(spent[i]<0&&i!=page)continue;
                long value=Math.max(0,spent[i])+(i==page?extra:0);
                total+=value;
                offset+=i==page?Math.max(0,value-plan[i]):value-plan[i];
            }
            goal=plan[page];
            left=goal-Math.max(0,spent[page])-extra;
            remaining=sum(plan)-total;
            drift=offset;
            state=remaining<=0||left<=0||drift>=5000?2:left<=goal*.2?1:0;
        }
    }
    static final class Difference {
        int matched,largest=-1;
        long delta;
        Difference(long[] current,long[] reference){
            long max=0;
            for(int i=0;i<current.length;i++){
                if(reference[i]<0||current[i]<0)continue;
                long change=current[i]-reference[i];
                matched++;delta+=change;
                if(change>max){max=change;largest=i;}
            }
        }
    }
}
