package cn.benchuat.mujian;

import java.util.Arrays;

public class PaceModelTest {
    static void check(boolean ok){if(!ok)throw new AssertionError();}
    public static void main(String[] args){
        check(Arrays.equals(PaceModel.distribute(301,3,null),new long[]{100000,101000,100000}));
        check(Arrays.equals(PaceModel.distribute(7,3,new long[]{1000,-1,3000}),new long[]{2000,2000,3000}));
        check(Arrays.equals(PaceModel.distribute(20,2,new long[]{0,0}),new long[]{10000,10000}));
        check(PaceModel.distribute(599,600,null).length==0&&PaceModel.distribute(86401,2,null).length==0);
        for(int count=1;count<=600;count++){
            long[] ref=new long[count];
            for(int i=0;i<count;i++)ref[i]=i%7==0?-1:i*123;
            long[] plan=PaceModel.distribute(86400,count,ref);
            check(PaceModel.sum(plan)==86400000);
            for(long ms:plan)check(ms>=1000&&ms%1000==0);
        }
        long[] plan={30000,60000,20000};
        PaceModel.Status status=new PaceModel.Status(plan,new long[]{10000,-1,10000},2,1000);
        check(status.drift==-20000&&status.remaining==89000&&status.left==9000&&status.state==0);
        check(new PaceModel.Status(plan,new long[]{30000,-1,16000},2,0).state==1);
        check(new PaceModel.Status(plan,new long[]{35000,-1,0},2,0).state==2);
        check(new PaceModel.Status(plan,new long[]{32000,30000,-1},0,1000).left==-3000);
        PaceModel.Difference stats=new PaceModel.Difference(new long[]{10000,-1,8000,0},new long[]{3000,40000,-1,0});
        check(stats.matched==2&&stats.delta==7000&&stats.largest==0);
        System.out.println("PaceModel checks passed");
    }
}
