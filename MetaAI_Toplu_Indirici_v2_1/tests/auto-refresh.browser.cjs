'use strict';
// Isolated real MV3 browser; all image bytes and Meta pages are local fixtures.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),https=require('node:https'),crypto=require('node:crypto');
const {chromium}=require('playwright');
const root=path.resolve(__dirname,'..'),out=path.resolve(root,'..','MetaAI_otomatik_yenileme_20261124'),certs=path.resolve(root,'..','MetaAI_v21_test_evidence');
const scope='meta.ai/create|offline-test',pngs=[],requests=[],errors=[];
const image=name=>`<img data-testid="generated-image" src="https://fixture.fbcdn.net/${name}.png?oh=fresh" alt="Sentetik ${name}">`;
const html=`<!doctype html><html lang="tr"><meta charset="utf-8"><title>İzole otomatik yenileme testi</title><style>body{margin:0;background:#eee;font:16px system-ui}nav{position:fixed;width:120px}main{margin-left:140px;height:100vh;overflow:auto;padding:12px;box-sizing:border-box}img{width:120px;height:160px;margin:4px}</style><nav>offline-test</nav><main data-scroll-container="true"><h1>Oluşturulanlar</h1><div id="images">${image('a')}</div></main></html>`;
(async()=>{
  fs.mkdirSync(out,{recursive:true});let failD=true;
  const server=https.createServer({key:fs.readFileSync(path.join(certs,'fixture-key.pem')),cert:fs.readFileSync(path.join(certs,'fixture-cert.pem'))},(req,res)=>{
    const url=new URL(req.url,'https://fixture.fbcdn.net');requests.push(url.pathname+url.search);
    if(url.searchParams.get('oh')==='expired'||(url.pathname==='/d.png'&&failD)){
      if(url.pathname==='/d.png')failD=false;res.writeHead(403);return res.end('expired synthetic link');
    }
    const index=url.pathname==='/a.png'?0:url.pathname==='/d.png'?2:1;
    res.writeHead(200,{'Content-Type':'image/png','Access-Control-Allow-Origin':'*'});res.end(Buffer.from(pngs[index],'base64'));
  });
  await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(443,'127.0.0.1',resolve);});
  let context;
  try{
    context=await chromium.launchPersistentContext(fs.mkdtempSync(path.join(out,'profile-')),{channel:'chromium',headless:true,acceptDownloads:true,downloadsPath:path.join(out,'downloads'),viewport:{width:1100,height:850},args:[`--disable-extensions-except=${root}`,`--load-extension=${root}`,'--ignore-certificate-errors','--no-proxy-server','--host-resolver-rules=MAP fixture.fbcdn.net 127.0.0.1']});
    const drawing=await context.newPage();
    for(const color of ['#c86440','#268273','#425ba1'])pngs.push(await drawing.evaluate(color=>{const canvas=document.createElement('canvas');canvas.width=640;canvas.height=960;const ctx=canvas.getContext('2d');ctx.fillStyle=color;ctx.fillRect(0,0,640,960);ctx.fillStyle='white';ctx.font='40px sans-serif';ctx.fillText('LOCAL FIXTURE',30,400);return canvas.toDataURL('image/png').split(',')[1];},color));
    await drawing.close();
    await context.route('**/*',route=>{
      const url=new URL(route.request().url());
      if(url.hostname==='www.meta.ai')return route.fulfill({contentType:'text/html',body:html});
      if(url.hostname==='fixture.fbcdn.net')return route.fulfill({contentType:'image/png',body:Buffer.from(pngs[url.pathname==='/a.png'?0:url.pathname==='/d.png'?2:1],'base64')});
      return route.abort();
    });
    const worker=context.serviceWorkers()[0]||await context.waitForEvent('serviceworker'),page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));
    await page.goto('https://www.meta.ai/create');const panel=page.locator('#metaai-bulk-v21');await panel.waitFor();
    const state=()=>worker.evaluate(async scope=>{await snapshot();return summary(scope);},scope);
    const saved=()=>worker.evaluate(async()=> (await chrome.downloads.search({})).filter(x=>x.byExtensionId===chrome.runtime.id&&x.state==='complete'));
    await panel.locator('#testButton').click();
    await page.waitForFunction(()=>document.querySelector('#metaai-bulk-v21').shadowRoot.querySelector('#completed').textContent==='1',null,{timeout:30000});
    await panel.locator('#pauseButton').click();await page.waitForFunction(()=>!document.querySelector('#metaai-bulk-v21').shadowRoot.querySelector('#continueButton').disabled);
    assert.equal((await saved()).length,1);const original=(await saved())[0],originalHash=crypto.createHash('sha256').update(fs.readFileSync(original.filename)).digest('hex');
    // Add old history while the visible fixture has the replacement signed URL.
    await page.evaluate(html=>document.querySelector('#images').insertAdjacentHTML('beforeend',html),image('b')+image('c'));
    await worker.evaluate(async scope=>{
      const tab=(await chrome.tabs.query({url:'https://www.meta.ai/create'}))[0],sender={id:chrome.runtime.id,url:tab.url,tab:{id:tab.id}};
      const scan=await handle({type:'BEGIN_SCAN',scope,mode:'scan'},sender);
      await handle({type:'ADD_MEDIA',scope,scanId:scan.scanId,items:[{url:'https://fixture.fbcdn.net/b.png?oh=expired',width:640}]},sender);
      await handle({type:'END_SCAN',scope,scanId:scan.scanId,reason:'end-observed'},sender);
    },scope);
    // The only user action needed: continue. Renewal is driven by the real content script.
    await panel.locator('#continueButton').click();
    await page.waitForFunction(()=>document.querySelector('#metaai-bulk-v21').shadowRoot.querySelector('#completed').textContent==='2',null,{timeout:45000});
    await page.waitForFunction(()=>!document.querySelector('#metaai-bulk-v21').shadowRoot.querySelector('#continueButton').disabled,null,{timeout:40000});
    const standalone=await state();assert.equal(standalone.counts.uniqueDownloaded,2);assert.equal(standalone.counts.duplicate,1);assert.equal(standalone.counts.waiting,0);assert.equal(standalone.enabled,false);assert.equal(standalone.run.refreshRound,1);assert.equal(standalone.scan.automatic,true);
    assert.equal((await saved()).length,2);assert.equal(crypto.createHash('sha256').update(fs.readFileSync(original.filename)).digest('hex'),originalHash);
    assert.equal(requests.filter(x=>x.startsWith('/a.png')).length,1,'Completed original must not be fetched or saved again');
    assert.equal(requests.filter(x=>x.includes('oh=expired')).length,1);
    console.log('Standalone: expired URL renewed automatically; two unique files, one duplicate, no manual rescan.');
    // The center command must stay alive across automatic scans (no page reload).
    await page.evaluate(html=>document.querySelector('#images').insertAdjacentHTML('beforeend',html),image('d'));
    await worker.evaluate(async()=>{
      const tab=(await chrome.tabs.query({url:'https://www.meta.ai/create'}))[0];
      const command={id:'isolated-managed-archive',kind:'archive',payload:{},tabId:tab.id,state:'received'};
      await chrome.storage.local.set({meta_center_command:command});
      const response=await chrome.tabs.sendMessage(tab.id,{type:'CENTER_EXECUTE',command});if(!response?.accepted)throw Error('Fixture command was not accepted');
    });
    await page.waitForFunction(()=>document.querySelector('#metaai-bulk-v21').shadowRoot.querySelector('#completed').textContent==='3',null,{timeout:65000});
    let journal;
    const deadline=Date.now()+45000;
    while(Date.now()<deadline){journal=await worker.evaluate(async()=>(await chrome.storage.local.get('meta_center_command')).meta_center_command);if(journal.state==='done')break;await page.waitForTimeout(300);}
    assert.equal(journal.state,'done');assert.equal(journal.result.outcome,'ok');
    const managed=await state();assert.equal(managed.counts.uniqueDownloaded,3);assert.equal(managed.counts.waiting,0);assert.equal(managed.run.refreshRound,1);assert.equal((await saved()).length,3);
    assert.equal(requests.filter(x=>x.startsWith('/a.png')).length,1);assert.equal(requests.filter(x=>x.startsWith('/d.png')).length,2);assert.equal(errors.length,0,errors.join('\n'));
    await page.screenshot({path:path.join(out,'automatic-renewal-panel.png')});
    fs.writeFileSync(path.join(out,'browser-results.json'),JSON.stringify({kind:'isolated real MV3 with local synthetic HTTPS; no real Meta account or production database',passed:true,standalone,managed,journal,requests,errors,savedFiles:(await saved()).map(x=>({filename:x.filename,fileSize:x.fileSize}))},null,2));
    console.log(JSON.stringify({passed:true,files:3,automaticRenewals:2,managedCommand:journal.result.outcome,errors,evidence:out}));
  }catch(error){
    if(context){const page=context.pages().find(p=>p.url().includes('meta.ai'));if(page)await page.screenshot({path:path.join(out,'failure.png')});const worker=context.serviceWorkers()[0];if(worker)console.error('STATE',JSON.stringify(await worker.evaluate(async()=>{await snapshot();return summary();})));}
    throw error;
  }finally{if(context)await context.close();await new Promise(resolve=>server.close(resolve));}
})().catch(error=>{console.error(error);process.exitCode=1;});
