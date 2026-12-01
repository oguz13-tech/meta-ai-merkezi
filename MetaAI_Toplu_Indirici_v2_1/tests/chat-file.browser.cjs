'use strict';
const {test}=require('node:test');
const assert=require('node:assert/strict');
const {createHash}=require('node:crypto');
const path=require('node:path');
const {chromium}=require('playwright');

test('offscreen verifies the actual reply file bytes and preserves the original JPEG',async()=>{
  const browser=await chromium.launch({headless:true});
  try{
    const page=await browser.newPage();
    await page.route('**/*',route=>route.fulfill({contentType:'text/html',body:'<!doctype html><title>Local fixture</title>'}));
    await page.goto('https://fixture.test/');
    await page.evaluate(()=>{
      window.chrome={runtime:{id:'local-test',onMessage:{addListener(handler){window.receive=handler;}}}};
      const frame=document.createElement('canvas');frame.width=180;frame.height=270;
      const ctx=frame.getContext('2d');ctx.fillStyle='#738';ctx.fillRect(0,0,180,270);
      window.fileData=frame.toDataURL('image/jpeg').split(',')[1];
      window.call=(type,extra={})=>new Promise(resolve=>window.receive({target:'offscreen',type,token:'edit-test',settings:{minEdge:128},...extra},{id:'local-test'},resolve));
    });
    await page.addScriptTag({path:path.resolve(__dirname,'../common.js')});
    await page.addScriptTag({path:path.resolve(__dirname,'../offscreen.js')});
    const chatUrl='https://cdn.fbsbx.com/v/t65.102178-21/demo.jpg?oh=test';
    const source=await page.evaluate(()=>window.fileData);
    await page.route(chatUrl,route=>route.fulfill({contentType:'image/jpeg',body:Buffer.from(source,'base64'),headers:{'Access-Control-Allow-Origin':'https://fixture.test','Access-Control-Allow-Credentials':'true'}}));
    const cdn=await page.evaluate(async url=>{
      const settings={minEdge:128,maxMB:32};
      const classic=await call('VERIFY',{url,settings});
      await call('RELEASE');
      const result=await call('VERIFY_CHAT_URL',{url,settings});
      await call('RELEASE');
      return {classic:classic.ok,chat:result.ok,sha:result.sha256,error:result.error};
    },chatUrl);
    assert.equal(cdn.classic,false);
    assert.equal(cdn.chat,true,cdn.error);
    assert.equal(cdn.sha,createHash('sha256').update(Buffer.from(source,'base64')).digest('hex'));
    const result=await page.evaluate(async()=>{
      const valid=await call('VERIFY_CHAT_FILE',{data:fileData});
      const bytes=await (await fetch(valid.blobUrl)).arrayBuffer();
      const downloaded=btoa(String.fromCharCode(...new Uint8Array(bytes)));
      await call('RELEASE');
      const invalid=await call('VERIFY_CHAT_FILE',{data:btoa('<html>Not an image</html>')});
      return {valid,invalid,downloaded,original:fileData};
    });
    assert.equal(result.valid.ok,true);
    assert.deepEqual([result.valid.width,result.valid.height],[180,270]);
    assert.equal(result.valid.ext,'jpg');
    assert.equal(result.downloaded,result.original);
    assert.equal(result.valid.sha256,createHash('sha256').update(Buffer.from(result.original,'base64')).digest('hex'));
    assert.equal(result.invalid.ok,false);
  }finally{await browser.close();}
});

test('Chrome records the clicked chat blob and the bridge resolves only that exact file',async t=>{
  const fs=require('node:fs'),os=require('node:os');
  const root=path.resolve(__dirname,'..'),dir=fs.mkdtempSync(path.join(os.tmpdir(),'meta-native-test-'));
  const downloads=path.join(dir,'downloads');fs.mkdirSync(downloads);
  const context=await chromium.launchPersistentContext(path.join(dir,'profile'),{
    headless:true,channel:'chromium',args:['--disable-extensions-except='+root,'--load-extension='+root]});
  try{
    const page=await context.newPage();
    await context.route('https://www.meta.ai/**',route=>route.fulfill({contentType:'text/html',
      body:'<!doctype html><button id="save">İndir</button>'}));
    const chat='https://www.meta.ai/prompt/native-fixture';
    await page.goto(chat);
    const cdp=await context.newCDPSession(page);
    await cdp.send('Browser.setDownloadBehavior',{behavior:'allow',downloadPath:downloads});
    const worker=context.serviceWorkers()[0]||await context.waitForEvent('serviceworker');
    const expected=await page.evaluate(()=>{
      const canvas=document.createElement('canvas');canvas.width=180;canvas.height=270;
      const ctx=canvas.getContext('2d');ctx.fillStyle='#387';ctx.fillRect(0,0,180,270);
      const data=canvas.toDataURL('image/jpeg').split(',')[1],bytes=Uint8Array.from(atob(data),c=>c.charCodeAt(0));
      const blob=URL.createObjectURL(new Blob([bytes],{type:'image/jpeg'}));
      document.querySelector('#save').onclick=()=>{
        const a=document.createElement('a');a.href=blob;a.download='paten_1200x1800.jpg';a.click();
      };
      return data;
    });
    const receipt={started:Date.now(),filename:'paten_1200x1800.jpg'};
    await page.locator('#save').click();
    const item=await worker.evaluate(async ({chat,receipt})=>{
      const asset='https://cdn.fbsbx.com/v/t65.102178-21/result.jpg';
      const [tab]=await chrome.tabs.query({url:chat});
      return centerFindNativeEdit({tabId:tab.id,payload:{chat_url:chat,output_key:MetaCore.identity(asset)}},asset,receipt);
    },{chat,receipt});
    assert.match(item.url,/^blob:https:\/\/www\.meta\.ai\//);
    assert.equal(path.basename(item.filename),'paten_1200x1800.jpg');
    assert.deepEqual(fs.readFileSync(item.filename),Buffer.from(expected,'base64'));
  }finally{
    await context.close();
    // All paths in this directory belong to this isolated fixture.
    fs.rmSync(dir,{recursive:true,force:true,maxRetries:5,retryDelay:300});
  }
});

test('Chrome closes only the work conversation and reopens the exact saved URL for recovery',async()=>{
  const fs=require('node:fs'),os=require('node:os');
  const root=path.resolve(__dirname,'..'),dir=fs.mkdtempSync(path.join(os.tmpdir(),'meta-tab-test-'));
  const context=await chromium.launchPersistentContext(path.join(dir,'profile'),{
    headless:true,channel:'chromium',args:['--disable-extensions-except='+root,'--load-extension='+root]});
  try{
    await context.route('https://www.meta.ai/**',route=>route.fulfill({body:'<title>Local conversation fixture</title>',contentType:'text/html'}));
    const worker=context.serviceWorkers()[0]||await context.waitForEvent('serviceworker');
    const chat='https://www.meta.ai/prompt/local-fixture';
    const keep=context.pages()[0]||await context.newPage();await keep.goto('about:blank');
    const journal={id:'command',kind:'save_edit',state:'acked',
      payload:{mode:'background_edit',run_id:'run',target_message_id:'turn',output_key:'result',chat_url:chat},
      result:{outcome:'error'}};
    const run=async()=>worker.evaluate(async j=>{
      j.tabId=await centerTab(j);return j.tabId;
    },journal);
    const first=await run();
    const ready=async id=>{
      const limit=Date.now()+8000;
      while(Date.now()<limit){
        const ok=await worker.evaluate(async ({id,chat})=>{const tab=await chrome.tabs.get(id);return tab.url===chat&&!tab.pendingUrl&&tab.status==='complete';},{id,chat});
        if(ok)return;
        await new Promise(r=>setTimeout(r,50));
      }
      assert.fail('fixture conversation did not finish loading');
    };
    await ready(first);
    await worker.evaluate(async j=>centerCloseFinishedChat(j),{...journal,tabId:first});
    assert.equal(keep.isClosed(),false);
    assert.equal(await worker.evaluate(async()=> (await chrome.tabs.query({})).length),1);
    const second=await run();assert.notEqual(second,first);await ready(second);
    await keep.close();
    await worker.evaluate(async j=>centerCloseFinishedChat(j),{...journal,tabId:second});
    const tabs=await worker.evaluate(async()=> (await chrome.tabs.query({})).map(t=>t.pendingUrl||t.url));
    assert.equal(tabs.length,1);assert.match(tabs[0],/^chrome-extension:\/\/[^/]+\/popup\.html$/);
  }finally{
    await context.close();fs.rmSync(dir,{recursive:true,force:true,maxRetries:5,retryDelay:300});
  }
});


