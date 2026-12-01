'use strict';
const test=require('node:test'),assert=require('node:assert/strict'),vm=require('node:vm'),fs=require('node:fs'),path=require('node:path');
function setup(url){
 const state={meta_center_tabs:{chat:1}},created=[],removed=[],injected=[];let reloads=0,rejectReceiver=false;
 const event={addListener(){}};
 const chrome={storage:{local:{get:async key=>key==='meta_center_link'?{}:{[key]:state[key]},set:async obj=>Object.assign(state,obj)}},runtime:{onMessage:event,getURL:x=>'chrome-extension://fixture/'+x},alarms:{onAlarm:event,create:async()=>{}},windows:{getAll:async()=>[{id:10},{id:20}],remove:async id=>removed.push(id)},tabs:{get:async()=>({id:1,url,status:'complete'}),create:async options=>{created.push(options);return {id:2,url:options.url};},update:async()=>{},reload:async()=>{reloads++;},sendMessage:async()=>{if(rejectReceiver&&!reloads)throw Error('Receiving end does not exist');return {accepted:true};}}};
 chrome.tabs.query=async()=>[{id:1,url}];
 chrome.scripting={executeScript:async options=>{injected.push(options);rejectReceiver=false;}};
 const meta={settings:{}};
 const context=vm.createContext({chrome,URL,console,setTimeout,clearTimeout,fetch,AbortController,crypto:require('node:crypto').webcrypto,TextEncoder,MetaCore:require('../common.js'),mutate:async fn=>fn({meta})});
 vm.runInContext(fs.readFileSync(path.join(__dirname,'..','bridge.js'),'utf8')+'\nglobalThis.api={centerTab,centerPair,centerDispatch,centerTick,centerSaveEdit,centerScopedCleanup,centerWakeUnpairedConnection,stopPolling:()=>clearTimeout(centerTimer),centerCloseOwnedWindows,putLink:value=>centerLinkCache=value};',context);
 return {context,created,removed,injected,state,meta,get reloads(){return reloads;},rejectReceiver(){rejectReceiver=true;}};
}
test('reused tab id pointing to extension manager cannot become a signup tab',async()=>{const {context,created}=setup('chrome://extensions/');const id=await context.api.centerTab({kind:'signup',payload:{}});assert.equal(id,2);assert.equal(created[0].url,'https://www.meta.ai/');});
test('signup can continue in its current auth page without opening another account',async()=>{const {context,created}=setup('https://auth.meta.com/register');const id=await context.api.centerTab({kind:'signup',payload:{}});assert.equal(id,1);assert.equal(created.length,0);});
test('new chat starts in a fresh document rather than a leftover unsent draft',async()=>{const {context,created}=setup('https://www.meta.ai/');const id=await context.api.centerTab({kind:'open_chat',payload:{}});assert.equal(id,2);assert.equal(created.length,1);});
test('a new image opens a clean home even if classic or product payload retains an old chat',async()=>{
 for(const mode of ['classic','background_edit']){
  const chat='https://www.meta.ai/prompt/previous',e=setup(chat);
  await e.context.api.centerTab({kind:'open_chat',payload:{mode,run_id:'next',chat_url:chat}});
  assert.equal(e.created.length,1);assert.equal(e.created[0].url,'https://www.meta.ai/');
 }
});

test('interrupted product send checks its recorded message without another send',async t=>{
 const chat='https://www.meta.ai/prompt/recorded',f=setup(chat),ctx=f.context;
 await new Promise(setImmediate);
 t.after(()=>ctx.api.stopPolling());
 ctx.api.putLink({accountId:'a',base:'http://127.0.0.1:8766',token:'fixture'});
 const command={id:'interrupted',kind:'send_edit',payload:{run_id:'product',mode:'background_edit',text:'Preserve the product'}};
 f.state.meta_center_command={...command,state:'started',tabId:1,started:Date.now()-30000,
   sentMessage:{chat_url:chat,target_message_id:'recorded_1_user'}};
 ctx.fetch=async url=>({ok:true,json:async()=>({ok:true,command:url.endsWith('/poll')?command:null})});
 const executed=[];
 ctx.chrome.tabs.sendMessage=async (_id,message)=>{
   if(message.type==='CENTER_EXECUTE')executed.push(message.command);
   return {accepted:true};
 };
 await ctx.api.centerTick();
 assert.equal(executed.length,1);
 assert.equal(executed[0].kind,'observe_edit');
 assert.equal(executed[0].payload.chat_url,chat);
 assert.equal(executed[0].payload.target_message_id,'recorded_1_user');
 assert.equal(f.state.meta_center_command.kind,'send_edit');
});

function packageFixture(t){
 const fixture=setup('https://www.meta.ai/'),ctx=fixture.context,build=vm.runInContext('centerWorkerVersion',ctx);
 const local={meta:{enabled:false,scan:null,run:null},disk:'2.10.1',installed:build,fetches:[],reloads:0,polls:0,transfers:[]};
 ctx.snapshot=async()=>({meta:local.meta});ctx.activeIds=new Set();ctx.verifyingJobs=new Set();ctx.pumping=false;ctx.chain=Promise.resolve();
 Object.assign(ctx.chrome.runtime,{id:'fixture',getManifest:()=>({version:local.installed}),reload:()=>{local.reloads++;}});
 ctx.chrome.downloads={search:async()=>local.transfers};
 ctx.fetch=async(url,options)=>{
   if(url==='chrome-extension://fixture/manifest.json'){
     local.fetches.push([url,options.cache,options.redirect]);return {ok:true,json:async()=>({version:local.disk})};
   }
   assert.equal(url,'http://127.0.0.1:8766/bridge/poll');assert.equal(JSON.parse(options.body).scoped_cleanup,true);local.polls++;return {ok:true,json:async()=>({ok:true,command:null})};
 };
 t.after(()=>ctx.api.stopPolling());
 return {fixture,ctx,build,local};
}
test('worker build matches the packaged extension manifest',()=>{
 const fixture=setup('https://www.meta.ai/');
 assert.equal(vm.runInContext('centerWorkerVersion',fixture.context),require('../manifest.json').version);
});
test('stale worker reloads once when Chrome already reports the new disk version',async t=>{
 const {fixture:f,ctx,local,build}=packageFixture(t);local.installed=local.disk;
 await new Promise(setImmediate);assert.equal(local.reloads,1);
 assert.equal(f.state.meta_center_package_reload.target,local.disk);assert.equal(f.state.meta_center_package_reload.worker,build);
 ctx.api.putLink({base:'http://127.0.0.1:8766',token:'fixture'});await Promise.all([ctx.api.centerTick(),ctx.api.centerTick()]);
 assert.equal(local.reloads,1);assert.equal(local.polls,0);
 assert.deepEqual(local.fetches,[['chrome-extension://fixture/manifest.json','no-store','error']]);
 const next=packageFixture(t);next.local.installed=next.local.disk;
 next.fixture.state.meta_center_package_reload=f.state.meta_center_package_reload;
 await new Promise(setImmediate);assert.equal(next.local.reloads,0);
});
test('version checks compare numeric fields conservatively and are throttled',async t=>{
 const {ctx,build,local}=packageFixture(t);local.disk=build;
 await new Promise(setImmediate);ctx.api.putLink({base:'http://127.0.0.1:8766',token:'fixture'});
 for(const disk of [build+'.0','2.2.2','2.100000','02.19','2.3.beta','0.0.0']){
   local.disk=disk;vm.runInContext('centerNextPackageCheck=0',ctx);await ctx.api.centerTick();
 }
 const before=local.fetches.length;await ctx.api.centerTick();assert.equal(local.fetches.length,before);assert.equal(local.reloads,0);
 local.disk='2.10.1';local.installed='2.10.2';vm.runInContext('centerNextPackageCheck=0',ctx);await ctx.api.centerTick();
 assert.equal(local.reloads,0);
 local.installed=build;vm.runInContext('centerNextPackageCheck=0',ctx);await ctx.api.centerTick();assert.equal(local.reloads,1);
});
test('active journal, gallery work, native transfers and pending tab cleanup prevent a reload',async t=>{
 const {fixture:f,ctx,local}=packageFixture(t);
 f.state.meta_center_command={id:'held',kind:'save_edit',state:'started',payload:{}};await new Promise(setImmediate);
 for(const state of ['received','started','done']){
   f.state.meta_center_command.state=state;
   ctx.centerTestJournal=f.state.meta_center_command;
   assert.equal(await vm.runInContext('centerCheckPackage(centerTestJournal)',ctx),false);
 }
 f.state.meta_center_command={id:'held',kind:'upload_reference',state:'acked',result:{outcome:'ok'}};
 await ctx.api.centerTick();assert.equal(local.fetches.length,0);
 f.state.meta_center_command={id:'held',state:'acked',closeFinishedChat:true};await ctx.api.centerTick();assert.equal(local.reloads,0);
 f.state.meta_center_command={id:'held',state:'acked'};
 for(const busy of ['enabled','scan','pumping','active','verifying','native']){
   local.meta.enabled=busy==='enabled';local.meta.scan={running:busy==='scan'};ctx.pumping=busy==='pumping';
   ctx.activeIds.clear();ctx.verifyingJobs.clear();if(busy==='active')ctx.activeIds.add('id');if(busy==='verifying')ctx.verifyingJobs.add('id');
   local.transfers=busy==='native'?[{id:1}]:[];await ctx.api.centerTick();assert.equal(local.reloads,0);
 }
 local.transfers=[];await ctx.api.centerTick();assert.equal(local.reloads,1);assert.equal(local.fetches.length,1);
});
test('missing queue support leaves an older host operational',async t=>{
 const {ctx,local}=packageFixture(t);ctx.snapshot=undefined;await new Promise(setImmediate);
 ctx.api.putLink({base:'http://127.0.0.1:8766',token:'fixture'});await ctx.api.centerTick();
 assert.equal(local.reloads,0);assert.equal(local.fetches.length,0);assert.equal(local.polls,1);
});
test('a gallery start during the durable marker write clears an unattempted reload',async t=>{
 const {fixture:f,ctx,local}=packageFixture(t);
 const write=ctx.chrome.storage.local.set;let interrupt=true;
 ctx.chrome.storage.local.set=async values=>{await write(values);if(interrupt&&values.meta_center_package_reload){local.meta.enabled=true;interrupt=false;}};
 await new Promise(setImmediate);assert.equal(local.reloads,0);assert.equal(f.state.meta_center_package_reload,null);
 local.meta.enabled=false;await ctx.api.centerTick();assert.equal(local.reloads,1);
});

test('final Media cleanup uses the library tab rather than the conversation',async()=>{
 const e=setup('https://www.meta.ai/chat/fixture');await new Promise(setImmediate);
 await e.context.api.centerTab({kind:'cleanup_media',payload:{run_id:'fixture',chat_url:'https://www.meta.ai/chat/fixture'}});
 assert.equal(e.created[0].url,'https://www.meta.ai/create');assert.equal(e.state.meta_center_tabs.archive,2);
});

test('media downloads use the category name across all its accounts and runs',async()=>{
 for(const run of ['first-run','next-run']){
  const e=setup('https://www.meta.ai/create');await new Promise(setImmediate);
  const j={id:'archive-'+run,kind:'archive',payload:{run_id:run,flow_name:'Botanik',archive_folder:'Botanik'},state:'received'};
  e.state.meta_center_command=j;
  await e.context.api.centerDispatch(j);
  assert.equal(e.meta.settings.folder,'MetaAI_Akislar/Botanik');
 }
 const e=setup('https://www.meta.ai/create');await new Promise(setImmediate);
 await assert.rejects(e.context.api.centerDispatch({kind:'archive',payload:{archive_folder:'../Botanik'}}),/geçersiz/);
});
test('pairing refuses remote or credential-bearing server URLs',async()=>{const {context}=setup('https://www.meta.ai/');for(const base of ['https://evil.test','http://localhost:8766','http://user:pass@127.0.0.1:8766'])await assert.rejects(context.api.centerPair('test',base));});

test('only an app-managed pairing can close its own profile windows',async()=>{const e=setup('https://www.meta.ai/');await new Promise(setImmediate);e.context.api.putLink({managed:false});assert.equal(await e.context.api.centerCloseOwnedWindows(),false);assert.deepEqual(e.removed,[]);e.context.api.putLink({managed:true});assert.equal(await e.context.api.centerCloseOwnedWindows(),true);assert.deepEqual(e.removed,[10,20]);});
test('missing signup receiver restores the script without erasing the form',async()=>{const e=setup('https://auth.meta.com/');await new Promise(setImmediate);const journal={id:'fixture',kind:'signup',payload:{},state:'received'};e.state.meta_center_command=journal;e.rejectReceiver();await e.context.api.centerDispatch(journal);assert.equal(e.reloads,0);assert.equal(e.injected.length,1);assert.deepEqual(Array.from(e.injected[0].files),['common.js','production.js']);assert.equal(e.state.meta_center_command.state,'received');});
test('missing production receiver preserves unsent attachment and editor state',async()=>{const e=setup('https://www.meta.ai/');await new Promise(setImmediate);const journal={id:'fixture',kind:'send_prompt',payload:{},state:'received'};e.state.meta_center_command=journal;e.rejectReceiver();await e.context.api.centerDispatch(journal);assert.equal(e.reloads,0);assert.equal(e.injected.length,1);});
test('first signup in a fresh profile dispatches without a previous journal',async t=>{
 const e=setup('https://www.meta.ai/');await new Promise(setImmediate);
 t.after(()=>e.context.api.stopPolling());
 e.context.api.putLink({base:'http://127.0.0.1:8766',token:'fixture'});
 e.context.fetch=async()=>({ok:true,json:async()=>({ok:true,command:{id:'first-signup',kind:'signup',payload:{email:'fixture@example.test'}}})});
 await e.context.api.centerTick();
 assert.equal(e.state.meta_center_error,undefined);
 assert.equal(e.state.meta_center_command?.id,'first-signup');
 assert.equal(e.state.meta_center_command?.state,'received');
 assert.equal(e.state.meta_center_command?.signup,undefined);
});
test('resuming signup preserves state only from the explicitly named previous command',async t=>{
 for(const resume of [true,false]){
  const e=setup('https://auth.meta.com/register');await new Promise(setImmediate);
  t.after(()=>e.context.api.stopPolling());
  e.state.meta_center_command={id:'previous',kind:'signup',state:'acked',signup:{emailSent:true}};
  e.context.api.putLink({base:'http://127.0.0.1:8766',token:'fixture'});
  e.context.fetch=async()=>({ok:true,json:async()=>({ok:true,command:{id:'next',kind:'signup',payload:resume?{resume_from:'previous'}:{}}})});
  await e.context.api.centerTick();
  assert.equal(e.state.meta_center_error,undefined);
  assert.equal(e.state.meta_center_command.id,'next');
  assert.equal(e.state.meta_center_command.signup?.emailSent,resume?true:undefined);
 }
});
test('a lost pairing acknowledgement can be retried without rotating the account token or restarting signup',async t=>{
 const e=setup('https://www.meta.ai/');await new Promise(setImmediate);t.after(()=>e.context.api.stopPolling());
 let pairRequests=0;
 e.context.fetch=async url=>({ok:true,json:async()=>url.endsWith('/pair')?(pairRequests++,{ok:true,token:'fixture-token',account_id:'account',label:'fixture',managed:true}):{ok:true,command:null}});
 const first=await e.context.api.centerPair('same-pairing-code','http://127.0.0.1:8766');
 e.state.meta_center_command={id:'signup-already-started',state:'started'};
 const second=await e.context.api.centerPair('same-pairing-code','http://127.0.0.1:8766');
 assert.equal(first.accountId,second.accountId);assert.equal(pairRequests,1);
 assert.equal(e.state.meta_center_command.id,'signup-already-started');
 await assert.rejects(e.context.api.centerPair('different-code','http://127.0.0.1:8766'),/Bitmemiş/);
 assert.equal(pairRequests,1);
});
test('cold connection reload is bounded and never touches a linked profile or Meta registration',async()=>{
 const e=setup('http://127.0.0.1:8766/connect#fixture-pairing-code');await new Promise(setImmediate);
 await e.context.api.centerWakeUnpairedConnection();await e.context.api.centerWakeUnpairedConnection();await e.context.api.centerWakeUnpairedConnection();
 assert.equal(e.reloads,2);
 e.context.api.putLink({accountId:'fixture'});await e.context.api.centerWakeUnpairedConnection();assert.equal(e.reloads,2);
 const auth=setup('https://auth.meta.com/register');await new Promise(setImmediate);await auth.context.api.centerWakeUnpairedConnection();assert.equal(auth.reloads,0);
});
test('pilot downloads the verified response from its own tab and commits only its run',async t=>{
 const e=setup('https://www.meta.ai/chat/demo');await new Promise(setImmediate);
 t.after(()=>e.context.api.stopPolling());
 const url='https://cdn.fbsbx.com/v/t65.102178-21/pilot.jpg?oh=signed';
 const key=e.context.MetaCore.identity(url),commit=[],downloads=[],released=[];
 const journal={id:'save-command',state:'started',kind:'save_edit',tabId:11,
   payload:{mode:'background_edit',run_id:'run42',reference_id:'original',output_key:key,chat_url:'https://www.meta.ai/chat/demo'}};
 e.state.meta_center_command=journal;e.context.api.putLink({base:'http://127.0.0.1:8766',token:'test'});
 e.context.offscreen=async message=>{assert.equal(message.url,url);assert.equal(message.type,'VERIFY_CHAT_URL');return {ok:true,blobUrl:'blob:fixture',width:1200,height:1800,ext:'png',sha256:'different'};};
 e.context.release=async token=>released.push(token);
 e.context.chrome.downloads={download:async options=>{downloads.push(options);return 123;},search:async({id})=>{
   assert.equal(id,123);return [{id,state:'complete',exists:true,filename:'local-result.png'}];
 }};
 e.context.fetch=async (endpoint,options)=>{
   if(endpoint.endsWith('/bridge/download-space'))return {ok:true,json:async()=>({ok:true,available:true})};
   assert.ok(endpoint.endsWith('/bridge/commit'));commit.push(JSON.parse(options.body));
   return {ok:true,json:async()=>({ok:true,artifact:{sha256:'different'}})};
 };
 const msg={id:journal.id,url},sender={tab:{id:11}};
 await assert.rejects(e.context.api.centerSaveEdit({...msg,url:'https://cdn.fbcdn.net/other.jpg'},sender));
 await assert.rejects(e.context.api.centerSaveEdit(msg,{tab:{id:12}}));
 const saved=await e.context.api.centerSaveEdit(msg,sender);
 assert.equal(saved.sha256,'different');assert.equal(released.length,1);
 assert.equal(downloads[0].url,'blob:fixture');
 assert.deepEqual(commit,[{command_id:'save-command',run_id:'run42',source_key:'edit:run42',sha256:'different',filename:'local-result.png'}]);
 journal.payload.reference_id='different';
 await assert.rejects(e.context.api.centerSaveEdit(msg,sender),/aynısını/);
 assert.equal(downloads.length,1);
});
test('chat file bytes are verified, bound to one exact reply tab and coalesced across concurrent requests',async t=>{
 const chat='https://www.meta.ai/prompt/trial-one',e=setup(chat);await new Promise(setImmediate);t.after(()=>e.context.api.stopPolling());
 const key='artifact:file-one',hash='a'.repeat(64),run='run-special',id='save-file',tabId=5;
 e.state.meta_center_command={id,kind:'save_edit',state:'started',tabId,payload:{mode:'background_edit',run_id:run,chat_url:chat,reference_id:'source',output_key:key}};
 e.context.api.putLink({base:'http://127.0.0.1:8766',token:'test'});
 const downloaded=[],commits=[],verified=[];
 e.context.offscreen=async msg=>{verified.push(msg);await new Promise(setImmediate);return {ok:true,blobUrl:'blob:test-original',width:1200,height:1800,ext:'jpg',sha256:hash};};
 e.context.release=async()=>{};
 e.context.chrome.downloads={download:async opts=>{downloaded.push(opts);return 777;},search:async({id})=>id===777?[{id,state:'complete',exists:true,filename:'file.jpg'}]:[]};
 let diskFull=true,archiveFull=true;
 e.context.fetch=async(endpoint,options)=>{
   if(endpoint.endsWith('/bridge/download-space'))return {ok:true,json:async()=>({ok:true,available:!diskFull,detail:'Disk bekleniyor.'})};
   assert.ok(endpoint.endsWith('/bridge/commit'));commits.push(JSON.parse(options.body));
   return {ok:true,json:async()=>archiveFull?{ok:true,storage_wait:'Arşiv diski bekleniyor.'}:{ok:true,artifact:{sha256:hash}}};
 };
 const msg={id,data:'YWJj',sha256:hash,output_key:key},sender={tab:{id:tabId},frameId:0};
 await assert.rejects(e.context.api.centerSaveEdit({...msg,output_key:'other'},sender));
 await assert.rejects(e.context.api.centerSaveEdit(msg,{...sender,frameId:1}));
 await assert.rejects(e.context.api.centerSaveEdit({...msg,data:''},sender));
 await assert.rejects(e.context.api.centerSaveEdit({...msg,sha256:'b'.repeat(64)},sender),/değişti/);
  await assert.rejects(e.context.api.centerSaveEdit(msg,sender),/Disk bekleniyor/);
  assert.equal(downloaded.length,0);assert.equal(commits.length,0);diskFull=false;
  await assert.rejects(e.context.api.centerSaveEdit(msg,sender),/Arşiv diski bekleniyor/);
  assert.equal(e.state.meta_center_command.pendingArchive.id,777);archiveFull=false;
 const [a,b]=await Promise.all([e.context.api.centerSaveEdit(msg,sender),e.context.api.centerSaveEdit(msg,sender)]);
 assert.equal(a.sha256,hash);assert.equal(b.sha256,hash);assert.equal(downloaded.length,1);assert.equal(commits.length,2);
 assert.ok(verified.every(req=>req.type==='VERIFY_CHAT_FILE'&&req.data==='YWJj'&&req.url===undefined));
 e.context.chrome.tabs.get=async()=>({id:tabId,url:'https://www.meta.ai/prompt/other'});
 await assert.rejects(e.context.api.centerSaveEdit(msg,sender));assert.equal(downloaded.length,1);
});
test('pilot recovery opens only its known conversation and never visits the library',async t=>{
 const e=setup('https://www.meta.ai/prompt/unrelated');await new Promise(setImmediate);t.after(()=>e.context.api.stopPolling());
 const payload={mode:'background_edit',run_id:'run',chat_url:'https://www.meta.ai/prompt/this-product'};
 e.state.meta_center_tabs['edit:run']=1;
 await e.context.api.centerTab({kind:'observe_edit',payload});
 assert.equal(e.created.length,1);assert.equal(e.created[0].url,payload.chat_url);
 for(const bad of ['', 'https://www.meta.ai/', 'https://www.meta.ai/create']){
   await assert.rejects(e.context.api.centerTab({kind:'observe_edit',payload:{...payload,chat_url:bad}}));
 }
 await assert.rejects(e.context.api.centerDispatch({kind:'archive',payload}),/kendi sohbetini/);
});

async function nativeFixture(t){
 const chat='https://www.meta.ai/prompt/pilot',e=setup(chat),url='https://cdn.fbsbx.com/v/t65.102178-21/demo.jpg?oh=proof';
 await new Promise(setImmediate);
 const hash='a'.repeat(64),filename='paten_1200x1800.jpg',key=e.context.MetaCore.identity(url);
 const journal={id:'native-save',kind:'save_edit',state:'started',tabId:11,
   payload:{mode:'background_edit',run_id:'r1',reference_id:'source',output_key:key,chat_url:chat}};
 e.state.meta_center_command=journal;
 e.context.api.putLink({accountId:'account',base:'http://127.0.0.1:8766',token:'test'});
 e.context.offscreen=async()=>({ok:true,sha256:hash,width:1200,height:1800,blobUrl:'blob:extension-download',ext:'jpg'});
 e.context.release=async()=>{};
 const state={clicks:0,commits:[],fallbacks:0,items:[],queries:[],ack:{ok:true,clicked:true}};
 const sender={tab:{id:11},frameId:0},message={id:journal.id,url,native:true,filename};
 e.context.chrome.tabs.sendMessage=async (tab,action,frame)=>{
   assert.equal(tab,11);assert.equal(frame.frameId,0);
   assert.equal(action.type,'CENTER_CLICK_EDIT_DOWNLOAD');
   assert.deepEqual([action.id,action.run_id,action.chat_url,action.output_key,action.url],[journal.id,'r1',chat,key,url]);
   assert.ok(e.state.meta_center_command.nativeEdit.started);
   state.clicks++;return state.ack;
 };
 e.context.chrome.downloads={
   download:async()=>{state.fallbacks++;return 71;},
   search:async q=>{
     if(q.id===71)return [{id:71,state:'complete',exists:true,filename:'fallback.jpg'}];
     assert.ok(q.startedAfter&&q.startedBefore&&(q.urlRegex||q.finalUrlRegex));state.queries.push(q);
     const started=e.state.meta_center_command.nativeEdit.started;
     return state.items.map(item=>({startTime:new Date(started+5).toISOString(),state:'complete',exists:true,...item}));
   }};
 e.context.fetch=async(endpoint,options)=>{
   if(endpoint.endsWith('/bridge/download-space'))return {ok:true,json:async()=>({ok:true,available:true})};
   if(endpoint.endsWith('/bridge/chat-button-file'))return {ok:true,json:async()=>({ok:true,native:state.native})};
   assert.ok(endpoint.endsWith('/bridge/commit'));const body=JSON.parse(options.body);state.commits.push(body);
   if(state.rejectDisk)return {ok:false,json:async()=>({ok:false,error:'Diskteki dosya özeti uyuşmuyor.'})};
   return {ok:true,json:async()=>({ok:true,artifact:{sha256:state.native?.sha256||hash}})};
 };
 t.after(()=>e.context.api.stopPolling());
 return {e,state,message,sender,chat,url,hash,filename,journal,call:()=>e.context.api.centerSaveEdit(message,sender)};
}
test('native chat control commits only its exact file and never clicks it twice on replay',async t=>{
 const f=await nativeFixture(t);
 f.state.items=[
   {id:98,url:f.url,tabId:42,filename:'wrong-tab.jpg'},
   {id:99,url:f.url,referrer:'https://www.meta.ai/prompt/other',filename:'wrong-chat.jpg'},
   {id:100,url:f.url,byExtensionId:'another',filename:'extension.jpg'},
   {id:101,url:f.url,startTime:'2001-01-01T00:00:00Z',filename:'old.jpg'},
   {id:102,url:'https://cdn.fbsbx.com/v/t65.102178-21/else.jpg',filename:'unrelated.jpg'},
   {id:103,url:f.url,referrer:'https://www.meta.ai/',filename:'picked.jpg'}];
 const first=await f.call(),second=await f.call();
 assert.equal(first.method,'chat_button');assert.equal(second.sha256,f.hash);
 assert.equal(f.state.clicks,1);assert.equal(f.state.fallbacks,0);
 assert.ok(f.state.commits.every(it=>it.command_id==='native-save'&&it.filename==='picked.jpg'&&it.sha256===f.hash&&it.source_key==='edit:r1'));
});
test('native blob accepts only the exact origin, card basename, click window and independently verified disk SHA',async t=>{
 const f=await nativeFixture(t);
 const blob='blob:https://www.meta.ai/5d600a7c-0c11-4e62-b029-55455e0e0bf9';
 f.state.items=[
   {id:101,url:blob,filename:'C:\\Downloads\\other.jpg'},
   {id:102,url:'blob:https://meta.ai/uuid',filename:'C:\\Downloads\\paten_1200x1800.jpg'},
   {id:103,url:blob,filename:'C:\\Downloads\\paten_1200x1800 (2).jpg'}];
 f.state.rejectDisk=true;
 await assert.rejects(f.call(),/özeti/);
 assert.equal(f.state.clicks,1);assert.equal(f.state.fallbacks,0);
 assert.equal(f.state.commits[0].filename,'C:\\Downloads\\paten_1200x1800 (2).jpg');
 f.state.rejectDisk=false;assert.equal((await f.call()).method,'chat_button');assert.equal(f.state.clicks,1);
});
test('two matching native downloads are left uncommitted; explicit missing button uses only the verified file',async t=>{
 const f=await nativeFixture(t);
 f.state.items=[{id:45,url:f.url,filename:'first.jpg'},{id:46,url:f.url,filename:'second.jpg'}];
 await assert.rejects(f.call(),/birden fazla/);assert.equal(f.state.fallbacks,0);assert.equal(f.state.commits.length,0);
 const g=await nativeFixture(t);g.state.ack={ok:false,clicked:false};
 assert.equal((await g.call()).method,'chat_file');assert.equal(g.state.fallbacks,1);assert.equal(g.state.clicks,1);
});

test('chat button exporting JPEG from a WebP preview needs the exact originating conversation and disk receipt',async t=>{
 const f=await nativeFixture(t),sha='9'.repeat(64),filename='C:\\Downloads\\different (1).jpg';
 f.message.filename='image_20261129_141854.webp';
 const blob='blob:https://www.meta.ai/3cfa6a03-d379-4608-b2c5-e0002c88af28';
 f.state.items=[{id:5,url:blob,filename},{id:6,url:'blob:https://www.meta.ai/another',filename:'wrong.jpg'}];
 f.e.context.offscreen=async()=>({ok:true,sha256:f.hash,width:240,height:240,blobUrl:'blob:small-tile',ext:'webp'});
 f.state.native={download_id:5,chat_url:f.chat,blob_url:blob,filename,sha256:sha,width:1280,height:1920};
 assert.equal((await f.call()).sha256,sha);assert.equal(f.state.commits[0].sha256,sha);
 f.state.native.chat_url='https://www.meta.ai/prompt/other';
 await assert.rejects(f.call(),/eşleşmedi/);assert.equal(f.state.commits.length,1);assert.equal(f.state.clicks,1);
});

test('240 pixel anonymous product fallback and real Meta thinking logo bytes cannot be committed',async t=>{
 for(const sha of ['2'.repeat(64),'3db3fa9c7542d64c46f548429f5bd473d3917e873109449c3b5d9577c7032355']){
   const f=await nativeFixture(t);f.message.native=false;
   f.e.context.offscreen=async()=>({ok:true,sha256:sha,width:240,height:240,blobUrl:'blob:small-png',ext:'png'});
   await assert.rejects(f.call(),/durum simgesi/);assert.equal(f.state.commits.length,0);assert.equal(f.state.fallbacks,0);
 }
});

test('new image never closes tabs using a previous unacknowledged legacy marker',async()=>{
 const saved='https://www.meta.ai/prompt/complete';
 for(const [owner,old,shouldClose] of [
   [{id:1,windowId:5,completedUrl:saved},{windowId:5,url:saved},false],
   [{id:1,windowId:5},{windowId:5,url:saved},false],
   [{id:1,windowId:5,completedUrl:saved},{windowId:5,url:'https://www.meta.ai/prompt/user-opened'},false],
   [{id:1,windowId:5,completedUrl:saved},{windowId:9,url:saved},false],
   [{id:1,windowId:5,completedUrl:saved},{windowId:5,url:saved,pendingUrl:'https://www.meta.ai/'},false]
 ]){
   const e=setup(saved),st={meta_center_owned_chat:owner},closed=[];
   e.context.chrome.storage.session={get:async k=>({[k]:st[k]}),set:async o=>Object.assign(st,o)};
   e.context.chrome.tabs.get=async()=>({id:1,...old});
   e.context.chrome.tabs.remove=async id=>closed.push(id);
   e.state.meta_center_tabs['edit:old-run']=1;
   await e.context.api.centerTab({kind:'open_chat',payload:{mode:'background_edit',run_id:'new'}});
   assert.deepEqual(closed,shouldClose?[1]:[]);assert.equal(st.meta_center_owned_chat.id,2);
   assert.deepEqual(e.state.meta_center_tabs,{chat:1,edit:2});
 }
});
test('archive commit retains the item account and run when a later command is polled',async()=>{
 const e=setup('https://www.meta.ai/create');await new Promise(setImmediate);
 e.context.api.putLink({accountId:'one',base:'http://127.0.0.1:8766',token:'test'});
 e.state.meta_center_command={payload:{run_id:'different'}};
 const payloads=[];
 e.context.fetch=async(endpoint,options)=>{payloads.push(JSON.parse(options.body));return {ok:true,json:async()=>({ok:true,artifact:{}})};};
 const item={scope:'meta.ai/create|center:one|run:original',key:'image',sha256:'hash'};
 await vm.runInContext('centerCommit',e.context)(item,'download.jpg');
 assert.equal(payloads[0].run_id,'original');
 await assert.rejects(vm.runInContext('centerCommit',e.context)({...item,scope:'meta.ai/create|center:two|run:original'},'other.jpg'));
 assert.equal(payloads.length,1);
});

async function closingFixture(t,{result,kind='save_edit',saved=true,more=true,ownerChanges={},tabChanges={},payloadChanges={},native,review,transfers=[]}={}){
 const chat='https://www.meta.ai/prompt/one',hash='a'.repeat(64),e=setup(chat);await new Promise(setImmediate);
 t.after(()=>e.context.api.stopPolling());
 const j={id:'cmd',state:'done',kind,tabId:10,payload:{mode:'background_edit',run_id:'run',target_message_id:'turn',chat_url:chat,output_key:'key',...payloadChanges},
   result:result||{outcome:'ok',output_key:'key',sha256:hash},nativeEdit:native};
 if(saved)j.savedEdit={sha256:hash,output_key:'key'};
 e.state.meta_center_command=j;
 const owner={id:10,windowId:5,run:'run',sequence:null,...ownerChanges},session={meta_center_owned_chat:owner},events=[];
 const current={id:10,windowId:5,url:chat,...tabChanges};
 e.context.chrome.storage.session={get:async k=>({[k]:session[k]}),set:async o=>Object.assign(session,o)};
 e.context.chrome.tabs.get=async()=>current;
 e.context.chrome.tabs.query=async()=>more?[current,{id:2,windowId:5,url:'https://user.example/'}]:[current];
 e.context.chrome.downloads={search:async query=>{assert.equal(query.state,'in_progress');return transfers;}};
 e.context.chrome.tabs.create=async opts=>{events.push(['keep',opts.url]);return {id:11};};
 e.context.chrome.tabs.remove=async id=>events.push(['close',id]);
 e.context.api.putLink({accountId:'account',base:'http://127.0.0.1:8766',token:'test',managed:true});
 let ack=true;
 e.context.fetch=async endpoint=>{
   if(endpoint.endsWith('/bridge/result')){events.push(['ack']);if(!ack)throw Error('server unavailable');}
   return {ok:true,json:async()=>({ok:true,accepted:true,command:null,review_chat:review})};
 };
 return {e,j,chat,events,tick:()=>e.context.api.centerTick(),ack:b=>ack=b};
}
test('finished production tab closes immediately only after the server accepts its result',async t=>{
 const f=await closingFixture(t);f.ack(false);await f.tick();assert.deepEqual(f.events,[['ack']]);
 assert.equal(f.e.state.meta_center_command.state,'done');f.ack(true);await f.tick();
 assert.deepEqual(f.events,[['ack'],['ack'],['close',10]]);assert.equal(f.e.state.meta_center_command.state,'acked');
 await f.tick();assert.equal(f.events.filter(([name])=>name==='close').length,1);
});
test('last work tab gets one lightweight management tab before close; user tabs stay open',async t=>{
 const f=await closingFixture(t,{more:false});await f.tick();
 assert.deepEqual(f.events,[['ack'],['keep','chrome-extension://fixture/popup.html'],['close',10]]);
 for(const changes of [{saved:false},{ownerChanges:{id:99}},{ownerChanges:{run:'other'}},{ownerChanges:{sequence:55}},
   {tabChanges:{windowId:9}},{tabChanges:{url:'https://www.meta.ai/prompt/user'}},{tabChanges:{pinned:true}},
   {tabChanges:{pendingUrl:'https://user.example/'}}]){
   const x=await closingFixture(t,changes);await x.tick();assert.deepEqual(x.events,[['ack']]);
 }
});
test('settled refusal and finished save errors release the exact conversation, pending or uncertain work keeps it',async t=>{
 const result={outcome:'error',provider_refusal:true,response_complete:true,message_confirmed:true,target_message_id:'turn',chat_url:'https://www.meta.ai/prompt/one'};
 for(const [options,close] of [
   [{kind:'send_edit',result,review:{command_id:'cmd',run_id:'run',target_message_id:'turn',chat_url:'https://www.meta.ai/prompt/one'}},true],
   [{kind:'send_edit',result},false],
   [{kind:'save_edit',result:{outcome:'error'}},true],
   [{kind:'save_edit',native:{started:99},result:{outcome:'error'}},false],
   [{kind:'send_edit',result:{...result,outcome:'uncertain'}},false],
   [{kind:'send_edit',result:{...result,response_complete:false}},false],
   [{kind:'observe_edit',result:{...result,chat_url:'https://www.meta.ai/prompt/other'}},false],
   [{kind:'send_edit',result:{outcome:'ok',output_key:'key',response_complete:true}},false],
   [{kind:'upload_reference',result:{outcome:'ok'}},false],
   [{kind:'observe_edit',result:{outcome:'challenge'}},false]
 ]){
   const f=await closingFixture(t,options);await f.tick();assert.equal(f.events.some(([name])=>name==='close'),close);
 }
});


test('confirmed unreadable review retires only the server-attested idle owned tab',async t=>{
 const url='https://www.meta.ai/prompt/one', result={outcome:'uncertain',message_confirmed:true,target_message_id:'turn',chat_url:url,observed_text_only:true};
 const review={command_id:'cmd',run_id:'run',target_message_id:'turn',chat_url:url};
 for(const [changes,close] of [[{},true],[{review:null},false],[{review:{...review,run_id:'other'}},false],
   [{review:{...review,command_id:'other'}},false],[{review:{...review,target_message_id:'different'}},false],
   [{review:{...review,chat_url:url+'2'}},false],[{payloadChanges:{target_message_id:'other'}},false],
   [{result:{...result,message_confirmed:false}},false],[{ownerChanges:{id:4}},false],
   [{tabChanges:{pinned:true}},false],[{transfers:[{id:55}]},false],[{native:{started:5}},false],
   [{tabChanges:{pendingUrl:'https://example.org/'}},false],[{tabChanges:{url:url+'2'}},false]]){
   const f=await closingFixture(t,{kind:'observe_edit',result,review,...changes});
   await f.tick();assert.equal(f.events.some(([name])=>name==='close'),close);
 }
});
test('a persisted terminal review rechecks the original ACK after worker restart',async t=>{
 const url='https://www.meta.ai/prompt/one',result={outcome:'uncertain',message_confirmed:true,target_message_id:'turn',chat_url:url};
 const review={command_id:'cmd',run_id:'run',target_message_id:'turn',chat_url:url};
 const f=await closingFixture(t,{kind:'observe_edit',result});
 Object.assign(f.j,{state:'acked',closeFinishedChat:true,reviewChat:review});
 await f.tick();assert.deepEqual(f.events,[['ack']]);assert.equal(f.j.reviewChat,null);
});

test('legacy send with no start receipt cannot replay after an upgrade',async t=>{
 for(const previous of [null,{id:'old',kind:'send_prompt',state:'received',payload:{}},{id:'other',state:'acked'}]){
   const e=setup('https://www.meta.ai/prompt/old');await new Promise(setImmediate);t.after(()=>e.context.api.stopPolling());
   e.state.meta_center_command=previous;e.context.api.putLink({accountId:'a',base:'http://127.0.0.1:8766',token:'test'});
   const answers=[];
   e.context.fetch=async(endpoint,opt)=>{
     if(endpoint.endsWith('/bridge/result'))answers.push(JSON.parse(opt.body));
     return {ok:true,json:async()=>({ok:true,command:endpoint.endsWith('/poll')?{kind:'send_prompt',id:'old',payload:{}}:null})};
   };
   await e.context.api.centerTick();
   assert.equal(answers.length,1);assert.equal(answers[0].result.outcome,'uncertain');assert.equal(e.created.length,0);
 }
});




test('same-chat prompt uses the pinned conversation and rejects a lost dispatch receipt',async t=>{
 const chat='https://www.meta.ai/chat/series';
 for(const first_dispatch of [true,false]){
   const e=setup(chat);await new Promise(setImmediate);t.after(()=>e.context.api.stopPolling());
   e.context.api.putLink({accountId:'a',base:'http://127.0.0.1:8766',token:'test'});
   const delivered=[],replies=[];
   e.context.chrome.tabs.sendMessage=async(id,message)=>{delivered.push({id,message});return {accepted:true};};
   e.context.fetch=async(endpoint,opt)=>{
     if(endpoint.endsWith('/bridge/result'))replies.push(JSON.parse(opt.body).result);
     return {ok:true,json:async()=>({ok:true,command:{id:'series-first',kind:'send_prompt',first_dispatch,
       payload:{mode:'same_chat',run_id:'series',chat_url:chat,text:'20 adet daha'}}})};
   };
   await e.context.api.centerTick();
   assert.equal(e.created.length,0);
   if(first_dispatch){
     assert.equal(e.state.meta_center_command.state,'received');
     assert.equal(delivered.length,1);
     assert.equal(delivered[0].id,1);
     assert.equal(delivered[0].message.command.payload.chat_url,chat);
     assert.deepEqual(replies,[]);
   }else{
     assert.equal(delivered.length,0);
     assert.equal(replies[0].outcome,'uncertain');
   }
 }
});


test('scoped cleanup accepts only the active gallery tab and its explicitly authorized key',async t=>{
 const e=setup('https://www.meta.ai/create'),ctx=e.context;
 t.after(()=>ctx.api.stopPolling());
 await new Promise(setImmediate);
 ctx.api.putLink({base:'http://127.0.0.1:8766',token:'fixture',accountId:'account'});
 e.state.meta_center_command={id:'clean-A',kind:'cleanup_media',state:'started',tabId:8,
   payload:{run_id:'run',scoped_cleanup:true,source_keys:['fixture.fbcdn.net/one.png']}};
 const sender={tab:{id:8},url:'https://www.meta.ai/create'},requests=[];
 ctx.fetch=async(url,options)=>{
  requests.push([url,JSON.parse(options.body)]);
  return {ok:true,json:async()=>({ok:true,authorized:true,accepted:true})};
 };
 const message={id:'clean-A',source_key:'fixture.fbcdn.net/one.png'};
 const file={...message,type:'CENTER_CLEANUP_FILE'},receipt={...message,type:'CENTER_CLEANUP_RECEIPT'};
 await assert.rejects(ctx.api.centerScopedCleanup({...file,source_key:'fixture.fbcdn.net/old.png'},sender),/ait değil/);
 await assert.rejects(ctx.api.centerScopedCleanup(file,{...sender,tab:{id:9}}),/ait değil/);
 await assert.rejects(ctx.api.centerScopedCleanup(file,{...sender,url:'https://www.meta.ai/chat/no'}),/ait değil/);
 await assert.rejects(ctx.api.centerScopedCleanup(receipt,sender),/yetkilendirilmedi/);
 assert.deepEqual(requests,[]);
 assert.equal((await ctx.api.centerScopedCleanup(file,sender)).authorized,true);
 await ctx.api.centerScopedCleanup(receipt,sender);
 assert.deepEqual(requests.map(([url,body])=>[new URL(url).pathname,body.command_id,body.source_key]),[
   ['/bridge/cleanup-file','clean-A',message.source_key],['/bridge/cleanup-receipt','clean-A',message.source_key]]);
 assert.deepEqual(JSON.parse(JSON.stringify(e.state.meta_center_command.cleanupVerified)),[message.source_key]);
});

test('a proved removal retries its receipt with the original command after a new journal',async t=>{
 const e=setup('https://www.meta.ai/create'),ctx=e.context;
 t.after(()=>ctx.api.stopPolling());
 await new Promise(setImmediate);
 ctx.api.putLink({base:'http://127.0.0.1:8766',token:'fixture',accountId:'account'});
 const key='fixture.fbcdn.net/one.png', sender={tab:{id:8},url:'https://www.meta.ai/create'};
 e.state.meta_center_command={id:'clean-A',kind:'cleanup_media',state:'started',tabId:8,cleanupAuthorized:[key],
   payload:{run_id:'run',scoped_cleanup:true,source_keys:[key]}};
 ctx.fetch=async()=>{throw Error('local receipt connection lost');};
 await assert.rejects(ctx.api.centerScopedCleanup({id:'clean-A',source_key:key,type:'CENTER_CLEANUP_RECEIPT'},sender),/connection lost/);
 assert.equal(e.state.meta_center_cleanup_receipts.length,1);
 e.state.meta_center_command={id:'clean-B',kind:'cleanup_media',state:'acked',tabId:8,
   payload:{run_id:'run',scoped_cleanup:true,source_keys:[key]}};
 const calls=[];
 ctx.fetch=async(url,options)=>{
  calls.push([new URL(url).pathname,JSON.parse(options.body)]);
  return {ok:true,json:async()=>({ok:true,accepted:true,command:null})};
 };
 await ctx.api.centerTick();
 assert.deepEqual(calls[0],['/bridge/cleanup-receipt',{command_id:'clean-A',source_key:key}]);
 assert.equal(calls[1][0],'/bridge/poll');
 assert.equal(calls[1][1].scoped_cleanup,true);
 assert.equal(calls[1][1].recovery_protocol,true);
 assert.equal(calls[1][1].bridge_protocol,1);
 assert.equal(calls[1][1].worker_version,require('../manifest.json').version);
 assert.equal(e.state.meta_center_cleanup_receipts.length,0);
});

test('a redelivered product send or save cannot replay without its receipt',async t=>{
 for(const kind of ['send_edit','save_edit']){
  const e=setup('https://www.meta.ai/create'),ctx=e.context;
  t.after(()=>ctx.api.stopPolling());
  await new Promise(setImmediate);
  ctx.api.putLink({base:'http://127.0.0.1:8766',token:'fixture',accountId:'account'});
  const calls=[];
  ctx.fetch=async(url,options)=>{
   const name=new URL(url).pathname;
   calls.push([name,JSON.parse(options.body)]);
   return {ok:true,json:async()=>name==='/bridge/poll'
    ?{ok:true,command:{id:'receipt-missing',kind,first_dispatch:false,payload:{mode:'background_edit',run_id:'run',chat_url:'https://www.meta.ai/chat/original'}}}
    :{ok:true,accepted:true}};
  };
  await ctx.api.centerTick();
  assert.equal(calls.length,2);
  assert.equal(calls[1][0],'/bridge/result');
  assert.equal(calls[1][1].result.outcome,'uncertain');
  assert.equal(e.created.length,0);
  assert.equal(e.state.meta_center_command,undefined);
 }
});
