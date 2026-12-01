'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path'),crypto=require('node:crypto');
const root=path.resolve(__dirname,'..'),C=require('../common.js');
const source=fs.readFileSync(path.join(root,'background.js'),'utf8');
const clone=x=>structuredClone(x),settle=async()=>{for(let i=0;i<250;i++)await Promise.resolve();};
const scope='meta.ai/create|offline-test';
async function setup(saved={}){
  const env={stored:clone(saved),now:1900000000000,calls:[],writes:[],downloads:new Map(),alarms:new Map(),timers:new Map(),failWrite:false,nextId:1,verify:null};
  let listener,timerId=0;const event=()=>({addListener(){}});
  const chrome={storage:{local:{get:async()=>clone(env.stored),set:async value=>{if(env.failWrite)throw Error('synthetic disk failure');env.writes.push(Object.keys(value));Object.assign(env.stored,clone(value));},remove:async keys=>{for(const k of keys)delete env.stored[k];}}},
    runtime:{id:'test-extension',getURL:p=>'chrome-extension://test-extension/'+p,getContexts:async()=>[{}],onMessage:{addListener(fn){listener=fn;}},onInstalled:event(),onStartup:event(),
      sendMessage:async m=>{if(m.type==='RELEASE')return {ok:true};if(m.type==='STATUS')return {ok:false};if(env.verify)return env.verify(m);
        return {ok:true,blobUrl:'blob:chrome-extension://test-extension/'+m.token,width:1280,height:1920,bytes:1200,mime:'image/webp',ext:'webp',sha256:crypto.createHash('sha256').update(C.identity(m.url)).digest('hex'),verifiedAt:env.now};}},
    offscreen:{createDocument:async()=>{}},alarms:{create:async(k,v)=>env.alarms.set(k,v),onAlarm:event()},
    downloads:{onChanged:event(),onErased:event(),showDefaultFolder:async()=>{},download:async opt=>{const id=env.nextId++;env.calls.push(clone(opt));env.downloads.set(id,{id,url:opt.url,state:'in_progress',fileSize:1200,exists:true,filename:'C:/downloads/'+opt.filename,byExtensionId:'test-extension'});return id;},
      search:async q=>(q.id===undefined?[...env.downloads.values()]:[env.downloads.get(q.id)].filter(Boolean)).filter(x=>q.url===undefined||x.url===q.url).map(clone)}};
  class FakeDate extends Date{constructor(...args){super(...(args.length?args:[env.now]));}static now(){return env.now;}}
  const ctx=vm.createContext({chrome,console,URL,URLSearchParams,Date:FakeDate,structuredClone,crypto:crypto.webcrypto,MetaCore:C,
    importScripts(){},centerKnown:async()=>env.known??null,centerHash:async(item,sha)=>env.centerHash?env.centerHash(item,sha):null,setTimeout(fn,delay){const id=++timerId;env.timers.set(id,{at:env.now+delay,fn});return id;},clearTimeout:id=>env.timers.delete(id)});
  vm.runInContext(source+'\nglobalThis.review={snapshot,mutate,reconcileAll,reconcileDownload,schedulePump};',ctx);
  env.api=ctx.review;await settle();
  env.message=async(m,sender={id:'test-extension',url:'https://www.meta.ai/create',tab:{id:1}})=>{
    const r=await new Promise(resolve=>{const handled=listener({scope,...m},sender,resolve);if(handled===false)resolve(undefined);});await settle();return r;};
  env.begin=async(mode='scan')=>{const r=await env.message({type:'BEGIN_SCAN',mode});assert.equal(r.ok,true,r.error);env.scanId=r.scanId;return r;};
  env.add=async(urls)=>env.message({type:'ADD_MEDIA',scanId:env.scanId,items:urls.map(u=>typeof u==='string'?{url:u,width:512}:u)});
  env.advance=async(ms=2000)=>{env.now+=ms;const due=[...env.timers].filter(([,v])=>v.at<=env.now);for(const [id,v]of due){env.timers.delete(id);v.fn();}await settle();};
  env.complete=async(id)=>{env.downloads.get(id).state='complete';await env.api.reconcileDownload(id);await settle();};
  return env;
}
test('URL filter rejects spoofing, credentials, HTTP and foreign ports',()=>{
  for(const u of ['https://meta.ai.evil.test/a','https://evilfbcdn.net/a','http://meta.ai/a','https://user:pass@meta.ai/a','https://meta.ai:8443/a'])assert.equal(C.goodUrl(u),false,u);
  assert.equal(C.goodUrl('https://scontent.example.fbcdn.net/a'),true);
});

test('two slow verifications overlap only after the configured start gap, with a strict two-slot limit',async()=>{
 const e=await setup(),calls=[];
 e.verify=m=>new Promise(resolve=>calls.push({m,resolve,at:e.now}));
 await e.begin('download');await e.add([1,2,3,4].map(n=>'https://x.fbcdn.net/concurrent'+n+'.jpg'));
 assert.equal(calls.length,1);
 await e.advance(1499);assert.equal(calls.length,1);
 await e.advance(1);assert.equal(calls.length,2);assert.equal(calls[1].at-calls[0].at,1500);
 await e.advance(1500);assert.equal(calls.length,2);
 calls[0].resolve({ok:false,http:429,error:'HTTP 429',retryAfter:'60'});await settle();
 calls[1].resolve({ok:true,blobUrl:'blob:slow',sha256:'slow',ext:'jpg',width:100,height:100,bytes:1200});await settle();
 await e.advance(60000);assert.equal(calls.length,2);assert.equal(e.calls.length,0);
 assert.equal((await e.api.snapshot()).meta.halted,true);
});
test('15,000 queued sources drain with exact identities and zero full-history scans per file',async()=>{
 const size=15000,saved={[C.META]:{...C.fresh(),nextSeq:size+1}};
 for(let i=1;i<=size;i++){
   const url='https://x.fbcdn.net/bulk-'+i+'.jpg';
   saved[C.ITEM+i]={id:String(i),seq:i,generation:1,scope,key:C.identity(url),url,status:'waiting',attempts:0};
 }
 const e=await setup(saved);await e.message({type:'START'});
 const db=await e.api.snapshot(),values=db.items.values.bind(db.items);
 let fullScans=0;db.items.values=()=>{fullScans++;return values();};
 for(let id=1;id<=size;id++){assert.equal(e.downloads.get(id)?.id,id);await e.complete(id);await e.advance(1500);}
 assert.equal(fullScans,0);assert.equal(db.meta.enabled,false);
 const completed=[...values()].filter(x=>x.status==='completed'&&x.attempts===1);
 assert.equal(completed.length,size);assert.equal(new Set(completed.map(x=>x.sha256)).size,size);
 assert.equal(e.calls.length,size);assert.equal(Object.keys(e.stored).filter(k=>k.startsWith('metaai_v21_receipt_')).length,size);
});


test('standalone downloads preserve Media, including after completed downloads',async()=>{
  const e=await setup();await e.begin('download');await e.add(['https://x.fbcdn.net/cleanup.jpg']);
  let r=await e.message({type:'CLEANUP_CANDIDATES',keys:[C.identity('https://x.fbcdn.net/cleanup.jpg')]});assert.equal(r.ok,false);
  await e.complete(1);await e.message({type:'END_SCAN',scanId:e.scanId,reason:'end-observed'});
  const keys=[C.identity('https://x.fbcdn.net/cleanup.jpg')];
  r=await e.message({type:'CLEANUP_CANDIDATES',keys});assert.equal(r.keys.length,0);
  r=await e.message({type:'CLEANUP_CANDIDATES',keys},{id:'test-extension',url:'https://www.meta.ai/create',tab:{id:2}});assert.equal(r.keys.length,0);
  e.downloads.get(1).exists=false;r=await e.message({type:'CLEANUP_CANDIDATES',keys});assert.equal(r.keys.length,0);
  e.downloads.get(1).exists=true;await e.message({type:'PAUSE'});r=await e.message({type:'CLEANUP_CANDIDATES',keys});assert.equal(r.ok,false);
});

test('Chrome disk-full preserves the interrupted item and stops new downloads',async()=>{
  const e=await setup();await e.begin('download');
  await e.add(['https://x.fbcdn.net/first.jpg','https://x.fbcdn.net/next.jpg']);
  Object.assign(e.downloads.get(1),{state:'interrupted',error:'FILE_NO_SPACE'});
  await e.api.reconcileDownload(1);await e.advance(2000);
  const db=await e.api.snapshot();
  assert.equal(e.calls.length,1);assert.equal(db.items.get('1').status,'waiting');
  assert.equal(db.items.get('2').status,'waiting');assert.equal(db.meta.halted,true);
  assert.match(db.meta.storageWait.detail,/diski dolu/);
  await e.message({type:'END_SCAN',scanId:e.scanId,reason:'download-paused'});
  await e.message({type:'START'});
  assert.equal(e.calls.length,2);
});

test('persistent download receipts alone never authorize Media deletion',async()=>{
  const e=await setup();await e.begin('download');await e.add(['https://x.fbcdn.net/receipt-only.jpg']);await e.complete(1);
  await e.message({type:'END_SCAN',scanId:e.scanId,reason:'end-observed'});e.downloads.clear();
  const r=await e.message({type:'CLEANUP_CANDIDATES',keys:[C.identity('https://x.fbcdn.net/receipt-only.jpg')]});assert.equal(r.ok,true);assert.equal(r.keys.length,0);
});
test('identity ignores signatures but preserves meaningful unknown parameters',()=>{
  assert.equal(C.identity('https://x.fbcdn.net/a.jpg?oh=old&oe=1&media=3'),C.identity('https://x.fbcdn.net/a.jpg?oh=new&oe=2&media=3'));
  assert.notEqual(C.identity('https://meta.ai/image?asset=1'),C.identity('https://meta.ai/image?asset=2'));
});
test('Windows reserved names and traversal are sanitized; CSV formulas escaped',()=>{
  for(const name of ['CON','NUL.txt','com1','..','../bad/name']){const s=C.safePart(name,'fallback');assert(!/[/\\]/.test(s));assert(!/^(con|nul|com1)(\.|$)/i.test(s));}
  assert(C.csv('=1+1').startsWith('"\''));assert(C.csv(' @SUM(A1)').startsWith('"\''));
});

test('managed baseline never queues old images or resumes a stale download',async()=>{
  const e=await setup();await e.begin();await e.add(['https://x.fbcdn.net/stale.jpg']);
  await e.message({type:'END_SCAN',scanId:e.scanId,reason:'end-observed'});
  const start=await e.message({type:'BEGIN_SCAN',mode:'scan',baseline:true,managed:true,scope:scope+'|run:new'});
  e.scanId=start.scanId;assert.equal(start.ok,true);
  const added=await e.message({type:'ADD_MEDIA',scope:scope+'|run:new',scanId:e.scanId,items:[{url:'https://x.fbcdn.net/old.jpg'}]});
  assert.equal(added.added,0);assert.equal(e.calls.length,0);
  assert.equal((await e.api.snapshot()).items.size,1);
});

test('managed archive excludes baseline and cannot drain the previous flow queue',async()=>{
  const e=await setup();await e.begin();await e.add(['https://x.fbcdn.net/stale.jpg']);
  await e.message({type:'END_SCAN',scanId:e.scanId,reason:'end-observed'});
  const next=scope+'|run:new',start=await e.message({type:'BEGIN_SCAN',mode:'download',managed:true,scope:next,excludeKeys:[C.identity('https://x.fbcdn.net/old.jpg')]});
  assert.equal(start.ok,true);
  await e.message({type:'ADD_MEDIA',scope:next,scanId:start.scanId,items:[{url:'https://x.fbcdn.net/old.jpg?oh=fresh'},{url:'https://x.fbcdn.net/new.jpg'}]});
  const db=await e.api.snapshot();
  assert.equal(db.items.size,2);assert.equal(e.calls.length,1);
  assert.equal(db.items.get('1').status,'waiting');assert.equal(db.items.get('1').attempts,0);
  assert.equal(db.items.get('2').key,C.identity('https://x.fbcdn.net/new.jpg'));
  assert.equal(db.meta.run.autoRefresh,false);
});

test('a global download receipt cannot bypass the physical copy for a new category',async()=>{
  const e=await setup();
  e.verify=async m=>({ok:true,blobUrl:'blob:'+m.token,width:1280,height:1920,bytes:1200,mime:'image/webp',ext:'webp',sha256:'same-category-bytes',verifiedAt:e.now});
  await e.begin('download');await e.add(['https://x.fbcdn.net/old-category.jpg']);await e.complete(1);await e.message({type:'PAUSE'});
  await e.advance(2000);
  let asked=0;e.centerHash=async()=>{asked++;return {path:'D:/archive/Manzara/image.webp'};};
  const next=scope+'|run:new-category',scan=await e.message({type:'BEGIN_SCAN',mode:'download',managed:true,scope:next});
  await e.message({type:'ADD_MEDIA',scope:next,scanId:scan.scanId,items:[{url:'https://x.fbcdn.net/new-category.jpg'}]});
  const db=await e.api.snapshot();assert.equal(asked,1);assert.equal(e.calls.length,1);
  assert.equal(db.items.get('2').filename,'D:/archive/Manzara/image.webp');assert.equal(db.items.get('2').central,true);
});

test('a missing category copy cannot cause an already downloaded image to be saved again',async()=>{
  const e=await setup();
  e.verify=async m=>({ok:true,blobUrl:'blob:'+m.token,width:1280,height:1920,bytes:1200,mime:'image/webp',ext:'webp',sha256:'prior-download',verifiedAt:e.now});
  await e.begin('download');await e.add(['https://x.fbcdn.net/old.jpg']);await e.complete(1);await e.message({type:'PAUSE'});
  await e.advance(2000);e.centerHash=async()=>null;
  const next=scope+'|run:missing-copy',scan=await e.message({type:'BEGIN_SCAN',mode:'download',managed:true,scope:next});
  await e.message({type:'ADD_MEDIA',scope:next,scanId:scan.scanId,items:[{url:'https://x.fbcdn.net/new-url.jpg'}]});
  assert.equal(e.calls.length,1);assert.equal((await e.api.snapshot()).items.get('2').status,'review');
});
test('same-size fresh signed URLs replace old waiting URLs',async()=>{
  const e=await setup();await e.begin();await e.add(['https://x.fbcdn.net/a.jpg?oh=old']);await e.add(['https://x.fbcdn.net/a.jpg?oh=new']);
  const x=[...(await e.api.snapshot()).items.values()][0];assert.match(x.url,/oh=new/);assert.equal(e.calls.length,0);
});
test('failed expired URL can be refreshed regardless of old resolution',async()=>{
  const e=await setup();await e.begin();await e.add([{url:'https://x.fbcdn.net/a.jpg?oh=old',width:2048}]);
  await e.api.mutate(tx=>{const x=tx.edit('1');x.status='failed';x.needsRefresh=true;});
  await e.add([{url:'https://x.fbcdn.net/a.jpg?oh=new',width:512}]);const x=(await e.api.snapshot()).items.get('1');assert.equal(x.status,'waiting');assert.equal(x.needsRefresh,false);assert.match(x.url,/new/);
});
test('scan-only does not start downloads; stale scan ID and other tab rejected',async()=>{
  const e=await setup();await e.begin();await e.add(['https://x.fbcdn.net/a.jpg']);assert.equal(e.calls.length,0);
  assert.equal((await e.message({type:'ADD_MEDIA',scanId:'wrong',items:[]})).ok,false);
  assert.equal((await e.message({type:'ADD_MEDIA',scanId:e.scanId,items:[]},{id:'test-extension',url:'https://www.meta.ai/create',tab:{id:2}})).ok,false);
});
test('three-attempt budget launches exactly three and stops',async()=>{
  const e=await setup();await e.begin('test');await e.add([1,2,3,4,5].map(n=>`https://x.fbcdn.net/${n}.jpg`));
  assert.equal(e.calls.length,1);await e.complete(1);await e.advance();await e.complete(2);await e.advance();await e.complete(3);await e.advance();
  assert.equal(e.calls.length,3);const db=await e.api.snapshot();assert.equal(db.meta.enabled,false);assert.equal(db.items.get('4').status,'waiting');
});
test('double test start cannot reset budget while scanning',async()=>{
  const e=await setup();await e.begin('test');const r=await e.message({type:'BEGIN_SCAN',mode:'test'});assert.equal(r.ok,false);assert.equal((await e.api.snapshot()).meta.budget,3);
});
test('test end does not cancel already reserved third verification',async()=>{
  const e=await setup();await e.begin('test');await e.add([1,2,3].map(n=>`https://x.fbcdn.net/${n}.jpg`));await e.complete(1);await e.advance();await e.complete(2);
  let resolve;e.verify=()=>new Promise(r=>resolve=r);await e.advance();assert.equal((await e.api.snapshot()).meta.budget,0);
  await e.message({type:'END_SCAN',scanId:e.scanId,reason:'test-limit'});
  resolve({ok:true,blobUrl:'blob:third',width:1280,height:1920,bytes:1200,mime:'image/webp',ext:'webp',sha256:'third',verifiedAt:e.now});await settle();
  assert.equal(e.calls.length,3);
});
test('explicit pause during verification prevents starting a new download',async()=>{
  const e=await setup();await e.begin('test');let resolve;e.verify=()=>new Promise(r=>resolve=r);await e.add(['https://x.fbcdn.net/a.jpg']);await e.message({type:'PAUSE'});
  resolve({ok:true,blobUrl:'blob:x',width:1280,height:1920,bytes:1200,mime:'image/webp',ext:'webp',sha256:'x',verifiedAt:e.now});await settle();assert.equal(e.calls.length,0);
});
test('completed batch disables downloading; later scan-only stays read-only',async()=>{
  const e=await setup();await e.begin('download');await e.add(['https://x.fbcdn.net/a.jpg']);await e.message({type:'END_SCAN',scanId:e.scanId,reason:'end-observed'});await e.complete(1);await e.advance();
  assert.equal((await e.api.snapshot()).meta.enabled,false);await e.begin();await e.add(['https://x.fbcdn.net/b.jpg']);assert.equal(e.calls.length,1);
});
test('HTTP 403 pauses, requires URL refresh and does not drain queue',async()=>{
  const e=await setup();e.verify=async()=>({ok:false,http:403,error:'HTTP 403'});await e.begin('test');await e.add(['https://x.fbcdn.net/a.jpg','https://x.fbcdn.net/b.jpg']);
  const db=await e.api.snapshot();assert.equal(db.meta.enabled,false);assert.equal(db.items.get('1').needsRefresh,true);assert.equal(db.items.get('2').attempts,0);assert.equal(e.calls.length,0);
});
test('HTTP 429 respects Retry-After and rejects early restart',async()=>{
  const e=await setup();e.verify=async()=>({ok:false,http:429,error:'HTTP 429',retryAfter:'120'});await e.begin('download');await e.add(['https://x.fbcdn.net/a.jpg']);
  assert((await e.api.snapshot()).meta.nextAllowed>=e.now+120000);await e.message({type:'PAUSE'});assert.equal((await e.message({type:'START'})).ok,false);
});
test('lost active download frees slot and becomes review; no deadlock on reset',async()=>{
  const e=await setup();await e.begin('download');await e.add(['https://x.fbcdn.net/a.jpg']);e.downloads.clear();await e.api.reconcileDownload(1);await settle();
  assert.equal((await e.api.snapshot()).items.get('1').status,'review');await e.message({type:'PAUSE'});assert.equal((await e.message({type:'CLEAR_HISTORY'})).ok,true);assert.equal((await e.api.snapshot()).items.size,0);
});
test('storage failure does not publish an unpersisted queue mutation',async()=>{
  const e=await setup();e.failWrite=true;await assert.rejects(e.api.mutate(tx=>tx.meta.nextSeq=999));assert.equal((await e.api.snapshot()).meta.nextSeq,1);
});
test('mutations write only metadata and the changed item',async()=>{
  const e=await setup();await e.begin();await e.add(['https://x.fbcdn.net/a.jpg','https://x.fbcdn.net/b.jpg']);e.writes=[];
  await e.api.mutate(tx=>tx.edit('1').error='changed');assert.deepEqual(e.writes[0].sort(),[C.META,C.ITEM+'1'].sort());
});
test('restart retains queued records; stale scan is interrupted and paused',async()=>{
  const e=await setup();await e.begin('download');await e.message({type:'PAUSE'});await e.begin();await e.add(['https://x.fbcdn.net/a.jpg']);const saved=clone(e.stored);saved[C.META].scan.heartbeat-=60000;
  const restarted=await setup(saved);const db=await restarted.api.snapshot();assert.equal(db.items.size,1);assert.equal(db.meta.enabled,false);assert.equal(db.meta.scan.reason,'interrupted');
});
test('different URLs with identical verified bytes are not saved twice',async()=>{
  const e=await setup();e.verify=async m=>({ok:true,blobUrl:'blob:'+m.token,width:1280,height:1920,bytes:1200,mime:'image/webp',ext:'webp',sha256:'same-image',verifiedAt:e.now});
  await e.begin('download');await e.add(['https://x.fbcdn.net/a.jpg','https://x.fbcdn.net/b.jpg']);await e.complete(1);await e.advance();assert.equal(e.calls.length,1);assert.equal((await e.api.snapshot()).items.get('2').status,'duplicate');
  assert.equal((await e.message({type:'GET_STATE'})).state.counts.uniqueDownloaded,1);
});

test('unique downloaded total accumulates across scans and survives restart',async()=>{
  const e=await setup(),a='https://x.fbcdn.net/a.jpg',b='https://x.fbcdn.net/b.jpg';
  const total=async env=>(await env.message({type:'GET_STATE'})).state.counts.uniqueDownloaded;
  await e.begin('download');await e.add([a]);assert.equal(await total(e),0);
  await e.complete(1);await e.message({type:'PAUSE'});assert.equal(await total(e),1);
  await e.begin();await e.add([a,b]);assert.equal(await total(e),1);assert.equal(e.calls.length,1);
  await e.message({type:'PAUSE'});await e.advance();await e.begin('download');await e.add([a,b]);await e.advance();
  assert.equal(await total(e),1);await e.complete(2);await e.message({type:'PAUSE'});assert.equal(await total(e),2);
  const restarted=await setup(e.stored);assert.equal(await total(restarted),2);
  await restarted.begin();await restarted.add([a,b]);assert.equal(await total(restarted),2);assert.equal(restarted.calls.length,0);
});

test('central archive rescans preserve the total and identical archived bytes count once',async()=>{
  const e=await setup(),a='https://x.fbcdn.net/a.jpg',b='https://x.fbcdn.net/b.jpg';
  await e.begin('download');await e.add([a]);await e.complete(1);await e.message({type:'PAUSE'});
  const item=(await e.api.snapshot()).items.get('1'),artifact={sha256:item.sha256,width:item.width,height:item.height,path:'C:/archive/a.webp'};
  e.known={[C.identity(a)]:artifact,[C.identity(b)]:artifact};
  await e.begin();await e.add([a,b]);
  const state=(await e.message({type:'GET_STATE'})).state;
  assert.equal(state.counts.completed,0);assert.equal(state.counts.duplicate,2);assert.equal(state.counts.uniqueDownloaded,1);
  await e.api.mutate(tx=>{const x=tx.edit('2');x.scope='another-account';x.sha256='other-image';});
  assert.equal((await e.message({type:'GET_STATE'})).state.counts.uniqueDownloaded,1);
  assert.equal(e.calls.length,1);
});
test('report contains verified dimensions, hash, actual filename and no URLs by default',async()=>{
  const e=await setup();await e.begin('test');await e.add(['https://x.fbcdn.net/a.jpg']);await e.complete(1);const r=await e.message({type:'GET_REPORT'});assert.equal(r.items[0].width,1280);assert.equal(r.items[0].sha256.length,64);assert.equal(r.items[0].url,'');assert.match(r.items[0].filename,/C:\/downloads/);
});
test('content sender outside own library cannot mutate queue',async()=>{
  const e=await setup();assert.equal((await e.message({type:'START'},{id:'test-extension',url:'https://www.meta.ai/chat/123',tab:{id:1}})).ok,false);
});
test('signature sniff rejects PDF, HTML, empty file and identifies PNG',()=>{
  assert.equal(C.sniff(Buffer.from('%PDF-1.7')),null);assert.equal(C.sniff(Buffer.from('<html>')),null);assert.equal(C.sniff(new Uint8Array()),null);
  assert.equal(C.sniff(Uint8Array.from([137,80,78,71,13,10,26,10,0])).ext,'png');
});
test('moved or renamed previous copy still suppresses the same bytes at a new URL',async()=>{
  const e=await setup();e.verify=async m=>({ok:true,blobUrl:'blob:'+m.token,width:1280,height:1920,bytes:1200,mime:'image/webp',ext:'webp',sha256:'same-image',verifiedAt:e.now});
  await e.begin('download');await e.add(['https://x.fbcdn.net/a.jpg','https://x.fbcdn.net/b.jpg']);await e.complete(1);
  e.downloads.get(1).exists=false;await e.advance();assert.equal(e.calls.length,1);assert.equal((await e.api.snapshot()).items.get('1').status,'completed');
  assert.equal((await e.api.snapshot()).items.get('2').status,'duplicate');
});

test('file check, missing central path and erased Chrome history never requeue a successful download',async()=>{
  const e=await setup(),url='https://x.fbcdn.net/a.jpg';
  await e.begin('download');await e.add([url]);await e.complete(1);await e.message({type:'PAUSE'});
  e.downloads.clear();e.known={};
  assert.equal((await e.message({type:'CHECK_FILES'})).missing,1);
  assert.equal((await e.api.snapshot()).items.get('1').status,'completed');
  await e.advance();await e.begin('download');await e.add([url+'?oh=new']);await e.advance();
  assert.equal(e.calls.length,1);assert.equal((await e.api.snapshot()).items.get('1').attempts,1);
});

test('queue reset and restart preserve receipts for both original source and changed source with identical bytes',async()=>{
  const e=await setup(),a='https://x.fbcdn.net/a.jpg',b='https://x.fbcdn.net/b.jpg';
  await e.begin('download');await e.add([a]);await e.complete(1);await e.message({type:'PAUSE'});
  const sha=(await e.api.snapshot()).items.get('1').sha256;
  await e.message({type:'CLEAR_HISTORY'});assert.equal((await e.api.snapshot()).items.size,0);
  const restarted=await setup(e.stored);let verifies=0;
  restarted.verify=async m=>{verifies++;return {ok:true,blobUrl:'blob:'+m.token,width:1280,height:1920,bytes:1200,mime:'image/webp',ext:'webp',sha256:sha};};
  await restarted.advance();await restarted.begin('download');await restarted.add([a+'?oh=fresh',b]);await restarted.advance();
  assert.equal(restarted.calls.length,0);assert.equal(verifies,1);
  assert([... (await restarted.api.snapshot()).items.values()].every(x=>x.status==='duplicate'));
  assert.equal((await restarted.message({type:'GET_STATE'})).state.counts.uniqueDownloaded,1);
});

test('legacy successful and missing-file review records migrate without marking failed writes downloaded',async()=>{
  const meta=C.fresh();meta.nextSeq=4;const saved={[C.META]:meta};
  for(const [id,status,finished]of [['1','completed',123],['2','review',124],['3','review',undefined]]){
    saved[C.ITEM+id]={id,seq:+id,generation:1,scope,key:'legacy-'+id,url:`https://x.fbcdn.net/${id}.png`,
      status,sha256:'sha-'+id,filename:finished?'C:/old/name.png':undefined,finished,attempts:1};
  }
  const e=await setup(saved);
  assert.equal(Object.keys(e.stored).filter(k=>k.startsWith('metaai_v21_receipt_')).length,2);
  await e.message({type:'CLEAR_HISTORY'});const restarted=await setup(e.stored);
  assert.equal((await restarted.message({type:'GET_STATE'})).state.counts.uniqueDownloaded,2);
  assert.equal(Object.values(restarted.stored).filter(x=>x.sha256==='sha-3').length,0);
});

test('failed download does not create a receipt and can be retried',async()=>{
  const e=await setup();await e.begin('download');await e.add(['https://x.fbcdn.net/a.jpg']);
  e.downloads.get(1).state='interrupted';await e.api.reconcileDownload(1);await e.message({type:'PAUSE'});
  assert.equal(Object.keys(e.stored).filter(k=>k.startsWith('metaai_v21_receipt_')).length,0);
  await e.advance(6000);await e.message({type:'RETRY_FAILED'});await e.message({type:'START'});
  assert.equal(e.calls.length,2);await e.complete(2);
  assert.equal(Object.keys(e.stored).filter(k=>k.startsWith('metaai_v21_receipt_')).length,1);
});
test('large queue retains per-item writes at 25000 records',async()=>{
  const meta=C.fresh();meta.nextSeq=25001;const saved={[C.META]:meta};
  for(let i=1;i<=25000;i++)saved[C.ITEM+i]={id:String(i),seq:i,generation:1,scope,key:'large-'+i,url:`https://x.fbcdn.net/${i}.png`,status:'waiting',attempts:0};
  const e=await setup(saved);assert.equal((await e.api.snapshot()).items.size,25000);e.writes=[];
  await e.api.mutate(tx=>tx.edit('25000').error='checked');assert.equal(e.writes[0].length,2);
});
test('AVIF compatible brand recognized when major brand is mif1',()=>{
  const bytes=Buffer.from('00000020667479706d69663100000000617669666d696631','hex');assert.equal(C.sniff(bytes).mime,'image/avif');
});

test('continue tries older saved links instead of requiring another manual scan',async()=>{
  const e=await setup();await e.begin();await e.add(['https://x.fbcdn.net/old.jpg']);await e.message({type:'PAUSE'});await e.advance(3600000);
  assert.equal((await e.message({type:'START'})).ok,true);assert.equal(e.calls.length,1);
  await e.complete(1);assert.equal((await e.message({type:'GET_STATE'})).state.counts.uniqueDownloaded,1);
});

test('expired link automatically requests renewal and continues without saving completed images again',async()=>{
  const e=await setup(),a='https://x.fbcdn.net/a.jpg',b='https://x.fbcdn.net/b.jpg';
  e.verify=async m=>m.url.includes('oh=old')?{ok:false,http:403,error:'HTTP 403'}:{ok:true,blobUrl:'blob:'+m.token,width:1280,height:1920,bytes:1200,mime:'image/webp',ext:'webp',sha256:C.identity(m.url),verifiedAt:e.now};
  await e.begin('download');await e.add([a,b+'?oh=old']);await e.complete(1);await e.advance();
  assert.equal(e.calls.length,1);assert.equal((await e.api.snapshot()).items.get('2').needsRefresh,true);
  await e.message({type:'END_SCAN',scanId:e.scanId,reason:'end-observed'});await e.advance(6000);
  const before=(await e.message({type:'GET_STATE'})).state,runId=before.run.id;
  assert.equal(before.halted,false);assert.equal(before.enabled,true);assert(before.run.refresh);
  const claim=await e.message({type:'BEGIN_SCAN',mode:'download',refreshId:before.run.refresh.id});assert.equal(claim.ok,true);e.scanId=claim.scanId;
  await e.add([a+'?oh=new',b+'?oh=new']);assert.equal(e.calls.length,2);
  await e.complete(2);await e.message({type:'END_SCAN',scanId:e.scanId,reason:'end-observed'});await e.advance();
  const after=(await e.message({type:'GET_STATE'})).state;
  assert.equal(after.run.id,runId);assert.equal(after.enabled,false);assert.equal(after.counts.uniqueDownloaded,2);assert.equal(e.calls.length,2);
});

test('automatic renewal honors server wait and cannot be claimed by another tab or account',async()=>{
  const e=await setup();await e.begin();await e.add(['https://x.fbcdn.net/a.jpg']);await e.message({type:'PAUSE'});
  await e.api.mutate(tx=>tx.edit('1').needsRefresh=true);await e.message({type:'START'});
  const request=(await e.message({type:'GET_STATE'})).state.run.refresh;assert(request);
  const message={type:'BEGIN_SCAN',mode:'download',refreshId:request.id};
  assert.equal((await e.message(message,{id:'test-extension',url:'https://www.meta.ai/create',tab:{id:2}})).ok,false);
  assert.equal((await e.message({...message,scope:'another-account'})).ok,false);
  await e.api.mutate(tx=>tx.meta.nextAllowed=e.now+60000);assert.equal((await e.message(message)).ok,false);
  await e.advance(60000);const claim=await e.message(message);assert.equal(claim.ok,true);
  assert.equal((await e.message(message)).ok,false);assert.equal(e.calls.length,0);
});

test('pause cancels a pending automatic renewal and a late claim cannot resume downloading',async()=>{
  const e=await setup();await e.begin();await e.add(['https://x.fbcdn.net/a.jpg']);await e.message({type:'PAUSE'});
  await e.api.mutate(tx=>tx.edit('1').needsRefresh=true);await e.message({type:'START'});
  const request=(await e.message({type:'GET_STATE'})).state.run.refresh;assert(request);
  await e.message({type:'PAUSE'});await e.advance(60000);
  assert.equal((await e.message({type:'BEGIN_SCAN',mode:'download',refreshId:request.id})).ok,false);
  const state=(await e.message({type:'GET_STATE'})).state;assert.equal(state.enabled,false);assert.equal(state.run.refresh,null);assert.equal(e.calls.length,0);
});

test('automatic renewal request survives service worker restart without starting a second download',async()=>{
  const e=await setup();await e.begin();await e.add(['https://x.fbcdn.net/a.jpg']);await e.message({type:'PAUSE'});
  await e.api.mutate(tx=>tx.edit('1').needsRefresh=true);await e.message({type:'START'});
  const request=(await e.message({type:'GET_STATE'})).state.run.refresh;assert(request);
  const restarted=await setup(e.stored),state=(await restarted.message({type:'GET_STATE'})).state;
  assert.equal(state.run.refresh.id,request.id);assert.equal(state.enabled,true);assert.equal(restarted.calls.length,0);
});

test('links absent from automatic scans stop after two passes instead of looping forever',async()=>{
  const e=await setup();await e.begin();await e.add(['https://x.fbcdn.net/removed.jpg']);await e.message({type:'PAUSE'});
  await e.api.mutate(tx=>tx.edit('1').needsRefresh=true);await e.message({type:'START'});
  for(let pass=0;pass<2;pass++){
    const state=(await e.message({type:'GET_STATE'})).state;assert(state.run.refresh);
    const claim=await e.message({type:'BEGIN_SCAN',mode:'download',refreshId:state.run.refresh.id});assert.equal(claim.ok,true);
    await e.message({type:'END_SCAN',scanId:claim.scanId,reason:'end-observed'});
  }
  const state=(await e.message({type:'GET_STATE'})).state;assert.equal(state.enabled,false);assert.equal(state.halted,true);assert.equal(state.counts.waiting,1);assert.match(state.lastEvent,/otomatik yenilemelerde bulunamadı/);assert.equal(e.calls.length,0);
});

test('repeated expired responses have a bounded retry count and login errors still pause',async()=>{
  const e=await setup();e.verify=async()=>({ok:false,http:403,error:'HTTP 403'});
  await e.begin('download');await e.add(['https://x.fbcdn.net/expired.jpg']);await e.message({type:'END_SCAN',scanId:e.scanId,reason:'end-observed'});
  for(let pass=0;pass<2;pass++){
    await e.advance(20000);const state=(await e.message({type:'GET_STATE'})).state;assert(state.run.refresh);
    const claim=await e.message({type:'BEGIN_SCAN',mode:'download',refreshId:state.run.refresh.id});assert.equal(claim.ok,true);e.scanId=claim.scanId;
    await e.add(['https://x.fbcdn.net/expired.jpg']);await e.message({type:'END_SCAN',scanId:e.scanId,reason:'end-observed'});
  }
  const state=(await e.message({type:'GET_STATE'})).state;assert.equal(state.halted,true);assert.equal(state.enabled,false);assert.equal((await e.api.snapshot()).items.get('1').attempts,3);assert.equal(e.calls.length,0);
  const login=await setup();login.verify=async()=>({ok:false,http:401,error:'HTTP 401'});await login.begin('download');await login.add(['https://x.fbcdn.net/private.jpg']);
  assert.equal((await login.message({type:'GET_STATE'})).state.halted,true);assert.equal((await login.message({type:'GET_STATE'})).state.run.refresh,undefined);
});
