'use strict';
const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs'),path=require('node:path'),vm=require('node:vm');
const bridge=fs.readFileSync(path.join(__dirname,'..','bridge.js'),'utf8').split('function centerFinishedChatUrl')[0];
const chat='https://www.meta.ai/prompt/fake-chat',messageId='fake-chat_7532772244815625240_user';
const hash='a'.repeat(64),reference='b'.repeat(64),start=1795954234000;
const blob='blob:https://www.meta.ai/ec0486f0-6dcb-4588-91b7-f913e1fdfe2e';
const file='D:\\Downloads\\img-u7532772244815625240-1-kutu.jpg';
function fixture(){
  const p={mode:'background_edit',run_id:'run',reference_id:reference,chat_url:chat,target_message_id:messageId,
    output_key:'scontent.xx.fbcdn.net/path/pinned.webp',text:'A fixture product'};
  const s={journal:{id:'command',kind:'save_edit',state:'started',tabId:14,payload:p},now:start,clicks:0,commits:0,history:0};
  s.native={download_id:42,filename:file,sha256:hash,bytes:210000,width:1280,height:1920,blob_url:blob,chat_url:chat};
  s.row={id:42,url:blob,finalUrl:blob,filename:file,bytesReceived:210000,totalBytes:210000,fileSize:210000,
    state:'complete',exists:true,startTime:new Date(start+4700).toISOString(),tabId:14};
  const sender={tab:{id:14},frameId:0,url:chat};
  const message={id:'command',nativeOnly:true,run_id:p.run_id,reference_id:reference,chat_url:chat,target_message_id:messageId,output_key:p.output_key};
  function boot(){
    const chrome={storage:{local:{get:async()=>({meta_center_command:structuredClone(s.journal)}),
      set:async obj=>{s.journal=structuredClone(obj.meta_center_command);}}},tabs:{
      get:async()=>({id:14,url:chat}),sendMessage:async(tab,action,frame)=>{
        assert.equal(tab,14);assert.equal(frame.frameId,0);assert.equal(action.type,'CENTER_CLICK_EDIT_DOWNLOAD');
        assert.equal(action.nativeOnly,true);assert.equal(action.target_message_id,messageId);assert.ok(!('url' in action));
        assert.equal(s.journal.nativeEdit.account,'account');assert.equal(s.journal.nativeEdit.reference_id,reference);
        s.clicks++;if(s.lostAck)throw Error('Lost click ACK');return {clicked:!s.noButton};}},
      downloads:{search:async filter=>{assert.equal(filter.id,42);return s.rows??[s.row];}}};
    async function rpc(endpoint,body){
      if(endpoint==='/bridge/download-space')return {available:true};
      if(endpoint==='/bridge/chat-button-file'){
        assert.ok(s.now>start+18000);assert.equal(body.output_key,p.output_key);assert.equal(body.native_only,true);
        assert.equal(body.target_message_id,messageId);assert.equal(body.reference_id,reference);s.history++;
        if(s.ambiguous)throw Error('Birden fazla indirme.');return s.pending?{pending:true}:{native:s.native};
      }
      assert.equal(endpoint,'/bridge/commit');assert.equal(body.command_id,'command');assert.equal(body.source_key,'edit:run');
      assert.equal(body.filename,file);assert.equal(body.sha256,hash);s.commits++;return {artifact:{sha256:hash}};
    }
    const ctx=vm.createContext({URL,chrome,rpc,MetaCore:require('../common.js'),Date:class extends Date{static now(){return s.now;}},
      setTimeout(fn,ms){s.now+=ms;queueMicrotask(fn);},clearTimeout(){},centerTick(){}});
    vm.runInContext(bridge+"\ncenterCall=rpc;centerLinkCache={accountId:'account'};globalThis.api={centerSaveEdit,centerResumeNative,centerFinish};",ctx);
    return ctx.api;
  }
  const api=boot();
  return {s,sender,message,api,boot,call:()=>api.centerSaveEdit(message,sender)};
}
test('exact chat receipt commits the original after a lost click ACK and worker restart never clicks again',async()=>{
  const f=fixture();f.s.lostAck=true;
  const saved=await f.call();
  assert.equal(saved.sha256,hash);assert.equal(f.s.clicks,1);
  const api=f.boot();
  await api.centerResumeNative(structuredClone(f.s.journal));
  await api.centerFinish('command',{outcome:'ok',output_key:f.message.output_key,sha256:hash});
  assert.equal(f.s.clicks,1);assert.equal(f.s.journal.result.native_history_verified,true);
  assert.equal(f.s.journal.result.download_id,42);assert.equal(f.s.journal.result.click_ms,start);
});
test('changed bindings or a URL in a native-only message are rejected before the click',async()=>{
  for(const mutation of [f=>f.message.target_message_id='wrong',f=>f.message.reference_id=hash,
      f=>f.message.output_key='wrong',f=>f.message.run_id='other',f=>f.message.chat_url=chat+'#extra',
      f=>f.message.url='https://www.meta.ai/',f=>f.s.journal.payload.single_image=true,
      f=>f.sender.frameId=1,f=>f.sender.tab.id=88,f=>f.sender.url=chat+'/other']){
    const f=fixture();mutation(f);await assert.rejects(f.call());assert.equal(f.s.clicks,0);
  }
});
test('unavailable button, ambiguous or incomplete history, and inconsistent Chrome downloads never commit',async()=>{
  for(const mutate of [s=>s.noButton=true,s=>s.ambiguous=true,s=>s.pending=true,s=>s.native=null,
      s=>s.native.chat_url=chat+'-other',s=>s.native.sha256=reference,s=>s.native.sha256='invalid',
      s=>s.native.width=240,s=>s.native.height='1920',s=>s.native.filename=file.replace('7532772244815625240','7532770000'),
      s=>s.native.blob_url='blob:https://www.meta.ai/not-a-uuid',s=>s.row.bytesReceived--,
      s=>s.row.totalBytes--,s=>s.row.tabId=77,s=>s.row.finalUrl='https://example.org',
      s=>s.row.id=96,s=>s.row.state='interrupted',s=>s.row.startTime=new Date(start-1).toISOString(),s=>s.rows=[]]){
    const f=fixture();mutate(f.s);await assert.rejects(f.call());assert.equal(f.s.commits,0);
    assert.equal(f.s.clicks,1);
    await assert.rejects(f.boot().centerResumeNative(structuredClone(f.s.journal)));
    assert.equal(f.s.clicks,1);
  }
});
