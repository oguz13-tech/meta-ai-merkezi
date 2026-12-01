'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {chromium}=require('playwright');
const source=path.resolve(__dirname,'..','production.js'),out=path.resolve(__dirname,'..','..','Merkez_test_kanitlari','production-dom-result.json');
const fixturePrompt='YATAY CAM TABLO\n20 adet daha\nKilitli kurallar';
(async()=>{const browser=await chromium.launch({headless:true});try{
 const page=await browser.newPage();
 await page.route('https://fixture.test/**',route=>route.fulfill({body:'<!doctype html><main></main>'}));await page.goto('https://fixture.test/');
 await page.setContent(`<nav><div data-testid="user-menu-button">fixture</div></nav><main><div id="messages"></div><textarea>Yanlış yedek alan</textarea><div contenteditable="true" role="textbox" data-testid="composer-input"><p><span data-lexical-decorator="true" contenteditable="false"><button>Eki kaldır</button><img alt="reference"></span><span data-lexical-text="true"></span></p></div><button id="send" data-testid="composer-send-button" aria-label="Gönder">Gönder</button></main>`);
 await page.evaluate(()=>{
  window.results=[];window.listener=null;window.stopClicks=0;window.prefillOnce=false;window.targetCounts=[];window.revealed=0;
  document.querySelector('[contenteditable]').addEventListener('input',()=>{if(window.prefillOnce)return;window.prefillOnce=true;setTimeout(()=>{const editor=document.querySelector('[contenteditable]');for(const node of [...editor.childNodes])if(!node.querySelector?.('[data-lexical-decorator]')&&!node.matches?.('[data-lexical-decorator]'))node.remove();editor.append(document.createTextNode('Bana bu görsel hakkında bilgi ver.'));},250);});
  window.chrome={runtime:{id:'fixture',onMessage:{addListener(fn){window.listener=fn;}},async sendMessage(m){if(m.type==='CENTER_RESULT')window.results.push(m.result);return {ok:true};}}};
  document.querySelector('#send').onclick=()=>{
   if(document.querySelector('#send').getAttribute('aria-label')==='Durdur'){window.stopClicks++;return;}
   const editor=document.querySelector('[contenteditable]'),copy=editor.cloneNode(true);if(window.results.length===0)window.attachmentPreserved=Boolean(copy.querySelector('[data-lexical-decorator]'));const value=editor.innerText.replace('Eki kaldır','').trim();editor.replaceChildren();
   const showResponse=()=>{
   if(window.results.length){const old=document.querySelector('[data-testid="assistant-message"]'),copy=old.cloneNode(true);const stale=copy.querySelector('[data-testid="ur-image-tile"]');stale.removeAttribute('src');stale.scrollIntoView=()=>{window.staleResponseTouched=true;};old.replaceWith(copy);}
   const user=document.createElement('div');user.dataset.messageRole='user';user.dataset.messageId=String(Date.now())+'-'+Math.random();user.innerHTML='<div data-message-type="user"><span data-slot="text"></span><span data-slot="text">23 Kas 2026</span></div>';user.querySelector('span').textContent=value;document.getElementById('messages').append(user);
   const assistant=document.createElement('div');assistant.dataset.testid='assistant-message';assistant.dataset.streamingComplete='false';assistant.textContent='Üretim tamamlandı.';
   const addImage=()=>{const img=document.createElement('img');img.dataset.testid='generated-image';img.src='https://fixture.invalid/'+Date.now()+'-'+Math.random()+'.png';Object.defineProperty(img,'currentSrc',{get:()=> 'data:image/png;base64,stale-preview'});assistant.append(img);};
   const lazy=document.createElement('img');lazy.dataset.testid='ur-image-tile';lazy.scrollIntoView=()=>{window.revealed++;lazy.src='https://fixture.invalid/lazy-'+Date.now()+'.png';};assistant.append(lazy);document.getElementById('messages').append(assistant);
   setTimeout(()=>{window.targetCounts.push(window.results.length);addImage();assistant.dataset.streamingComplete='true';},13500);
   };
   if(!window.followedChat){const link=document.createElement('a');link.href='/prompt/fixture-conversation';link.textContent='Yeni oluşturulan sohbet';link.onclick=event=>{event.preventDefault();window.followedChat=true;history.pushState(null,'',link.href);showResponse();};document.querySelector('nav').append(link);}else showResponse();
  };
  document.querySelector('#send').setAttribute('aria-label','Durdur');
  setTimeout(()=>document.querySelector('#send').setAttribute('aria-label','Gönder'),1000);
 });
 await page.addScriptTag({path:source});
 await page.evaluate(fixturePrompt=>window.listener({type:'CENTER_EXECUTE',command:{id:'prefill-check',kind:'send_prompt',payload:{text:fixturePrompt,produces_images:true,expected:2}}},{id:'fixture'},()=>{}),fixturePrompt);
 await page.waitForFunction(()=>window.results.length===1,null,{timeout:10000});
 assert.equal(await page.evaluate(()=>window.results[0].before_send),true);assert.equal(await page.locator('[data-message-role="user"]').count(),0);
 await page.evaluate(()=>{window.results=[];const editor=document.querySelector('[contenteditable]'),attachment=editor.querySelector('[data-lexical-decorator]').cloneNode(true);editor.replaceChildren(attachment);});
 for(let n=0;n<2;n++){
  await page.evaluate(({n,fixturePrompt})=>window.listener({type:'CENTER_EXECUTE',command:{id:'test-'+n,kind:'send_prompt',payload:{text:fixturePrompt,produces_images:true,expected:2}}},{id:'fixture'},()=>{}),{n,fixturePrompt});
  await page.waitForFunction(count=>window.results.length===count,n+1,{timeout:25000});
 }
 const results=await page.evaluate(()=>window.results);assert(results.every(x=>x.outcome==='ok'&&x.generated_count===2&&x.message_confirmed&&x.response_complete));assert.equal(await page.evaluate(()=>window.stopClicks),0);assert.equal(await page.evaluate(()=>window.attachmentPreserved),true);assert.equal(await page.evaluate(()=>window.revealed),2);assert.deepEqual(await page.evaluate(()=>window.targetCounts),[0,1]);assert.deepEqual(await page.locator('[data-message-role="user"] [data-slot="text"]:first-child').allTextContents(),[fixturePrompt,fixturePrompt]);
 assert.equal(await page.evaluate(()=>window.followedChat),true);
 assert.equal(await page.evaluate(()=>Boolean(window.staleResponseTouched)),false);
 fs.writeFileSync(out,JSON.stringify({passed:true,kind:'synthetic DOM using live-observed Meta selectors; no real messages',cases:results.length,wrongPrefillBlocked:true,multilineAndAttachmentPreserved:true,newConversationFollowed:true,delayedLastImageWaited:true,lazyImagesRevealed:true,results},null,2));console.log(JSON.stringify({passed:true,cases:results.length}));
}catch(e){fs.writeFileSync(out,JSON.stringify({passed:false,error:e.stack},null,2));throw e;}finally{await browser.close();}})().catch(e=>{console.error(e);process.exitCode=1;});
