// Run with Node 22+ from the project root. No web server or timers needed.
import assert from 'node:assert/strict';
import {comparison,distribute,paceStatus} from '../../static/pace.js';
const sum=x=>x.reduce((a,b)=>a+b,0);
assert.deepEqual(distribute(301,3),[100000,101000,100000]);
assert.deepEqual(distribute(7,3,[1000,null,3000]),[2000,2000,3000]);
assert.deepEqual(distribute(20,2,[0,0]),[10000,10000]);
assert.equal(distribute(599,600).length,0);
assert.equal(distribute(86401,2).length,0);
for (let count=1;count<=600;count++){
  const plan=distribute(86400,count,Array.from({length:count},(_,i)=>i%7===0?null:i*123));
  assert.equal(sum(plan),86400000);
  assert.ok(plan.every(ms=>ms>=1000&&ms%1000===0));
}
const plan=[30000,60000,20000];
assert.equal(paceStatus([],{},0),null);
let result=paceStatus(plan,{0:10000,2:10000},2,1000);
assert.equal(result.drift,-20000);
assert.equal(result.remaining,89000);
assert.equal(result.left,9000);
assert.equal(result.state,'ok');
assert.equal(paceStatus(plan,{0:30000,2:16000},2).state,'near');
assert.equal(paceStatus(plan,{0:35000,2:0},2).state,'over');
assert.equal(paceStatus(plan,{0:32000,1:30000},0,1000).left,-3000);
assert.equal(paceStatus(plan,{0:13000,1:99000,2:21000},1,1000,[0,2,3]).remaining,75000);
assert.deepEqual(comparison([10000,null,8000,0],[3000,40000,null,0]),{
  matched:2,delta:7000,largest:0,differences:[7000,null,null,0]
});
console.log("PASS 600 allocations, hidden/skipped and revisited pages, tolerance and partial comparisons");
