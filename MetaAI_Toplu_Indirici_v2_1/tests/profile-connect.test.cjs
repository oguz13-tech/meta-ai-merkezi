'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),fs=require('node:fs'),vm=require('node:vm'),path=require('node:path');
const source=fs.readFileSync(path.resolve(__dirname,'../../meta_ai_center/web/profile-connect.js'),'utf8');
function fixture(saved=new Map(),dataset={}){
 const queue=[],status={textContent:''};let reloads=0,now=1000;
 const location={hash:'#local-fixture-code',reload(){reloads++;}};
 const context=vm.createContext({location,document:{documentElement:{dataset},getElementById:()=>status},sessionStorage:{getItem:k=>saved.get(k),setItem:(k,v)=>saved.set(k,v),removeItem:k=>saved.delete(k)},setTimeout:(f,ms)=>queue.push({f,ms}),Date:{now:()=>now}});
 vm.runInContext(source,context);
 return {saved,status,location,queue,get reloads(){return reloads;},time:value=>now=value,run:()=>queue.shift().f()};
}
test('a missing receiver reloads automatically but never loops beyond eight attempts',()=>{
 const saved=new Map();
 for(let i=0;i<8;i++){const e=fixture(saved);e.run();assert.equal(e.reloads,1);}
 const stopped=fixture(saved);stopped.run();assert.equal(stopped.reloads,0);assert.match(stopped.status.textContent,/kontrol gerekli/);
});
test('an in-flight pairing is allowed to finish before any reload',()=>{
 const e=fixture(new Map(),{metaCenterPairing:'started',metaCenterPairingAt:'900'});
 e.run();assert.equal(e.reloads,0);assert.equal(e.queue.length,1);
 e.time(31000);e.run();assert.equal(e.reloads,1);
});
test('successful pairing cancels retry and a new pairing code gets a fresh retry budget',()=>{
 const saved=new Map([['meta-center-connect-retry',JSON.stringify({code:'old-code',attempt:8})]]);
 const e=fixture(saved);e.location.hash='';e.run();assert.equal(e.reloads,0);assert.equal(saved.size,0);
 const next=fixture(new Map([['meta-center-connect-retry',JSON.stringify({code:'old-code',attempt:8})]]));next.run();assert.equal(next.reloads,1);
});
