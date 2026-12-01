'use strict';
// Isolated Chromium, synthetic HTTPS responses only. Does not use any real account.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {chromium}=require('playwright');
const root=path.resolve(__dirname,'..'),out=path.resolve(root,'..','MetaAI_v21_test_evidence');
fs.mkdirSync(out,{recursive:true});
const colors=['#ff0070','#069a99','#6677cc','#c77d11','#247541','#845792'];
const pngs=[];
const html=`<!doctype html><html lang="tr"><meta charset="utf-8"><title>Sentetik Meta AI testi — gerçek hesap kullanılmaz</title><style>body{margin:0;background:#ddd;font:16px system-ui}nav{width:160px;position:fixed}main{margin-left:170px;height:100vh;overflow-y:auto;padding:10px;box-sizing:border-box}.grid{display:grid;grid-template-columns:repeat(3,180px);gap:10px}img{width:180px;height:220px;object-fit:cover}h1{font-size:24px}.card{position:relative}</style><nav>Sentetik hesap<br>offline-test</nav><main data-scroll-container="true"><h1>Oluşturulanlar</h1><div class="grid">${[0,1,2,3,4,5,6].map(i=>`<div class="card"><img data-testid="generated-image" src="https://fixture.fbcdn.net/image${i}.png" alt="Sentetik görsel ${i}"><button aria-label="İndir">İndir</button></div>`).join('')}</div><img src="https://fixture.fbcdn.net/recommended.png" alt="Kütüphane dışı öneri"></main></html>`;
(async()=>{
  const server=require('node:https').createServer({key:fs.readFileSync(path.join(out,'fixture-key.pem')),cert:fs.readFileSync(path.join(out,'fixture-cert.pem'))},(req,res)=>{
    if(req.url==='/bad.pdf'){res.writeHead(200,{'Content-Type':'application/pdf'});return res.end('%PDF-1.7 synthetic');}
    if(req.url==='/broken.png'){res.writeHead(200,{'Content-Type':'image/png'});return res.end(Buffer.from([137,80,78,71,13,10,26,10,0,0]));}
    const match=req.url.match(/image(\d+)\.png/);const index=match?Number(match[1])%6:0;
    res.writeHead(200,{'Content-Type':'image/png','Access-Control-Allow-Origin':'*'});res.end(Buffer.from(pngs[index]||'','base64'));
  });
  await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(443,'127.0.0.1',resolve);});
  const context=await chromium.launchPersistentContext(fs.mkdtempSync(path.join(out,'chromium-profile-')),{channel:'chromium',headless:true,acceptDownloads:true,downloadsPath:path.join(out,'downloads'),viewport:{width:1100,height:850},args:[`--disable-extensions-except=${root}`,`--load-extension=${root}`,'--ignore-certificate-errors','--no-proxy-server','--host-resolver-rules=MAP fixture.fbcdn.net 127.0.0.1']});
  let errors=[],downloads=[];
  try{
    const fixture=await context.newPage();
    for(const color of colors){pngs.push(await fixture.evaluate(color=>{const c=document.createElement('canvas');c.width=640;c.height=960;const x=c.getContext('2d');x.fillStyle=color;x.fillRect(0,0,640,960);x.fillStyle='white';x.font='48px sans-serif';x.fillText('OFFLINE TEST',50,450);return c.toDataURL('image/png').split(',')[1];},color));}
    await fixture.close();
    await context.route('**/*',async route=>{
      const u=new URL(route.request().url());
      if(u.hostname==='www.meta.ai')return route.fulfill({contentType:'text/html',body:html});
      if(u.hostname==='fixture.fbcdn.net'){
        const match=u.pathname.match(/image(\d+)\.png/);const index=match?Number(match[1])%6:0;
        return route.fulfill({contentType:'image/png',body:Buffer.from(pngs[index],'base64')});
      }
      return route.abort();
    });
    const worker=context.serviceWorkers()[0]||await context.waitForEvent('serviceworker');
    const savedCount=()=>worker.evaluate(async()=> (await chrome.downloads.search({})).filter(x=>x.byExtensionId===chrome.runtime.id&&x.state==='complete').length);
    const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));
    page.on('download',d=>downloads.push(d));
    await page.goto('https://www.meta.ai/create');
    const panel=page.locator('#metaai-bulk-v21');await panel.waitFor();
    await panel.locator('#scanButton').click();
    await page.waitForFunction(()=>document.querySelector('#metaai-bulk-v21').shadowRoot.querySelector('#total').textContent==='7');
    assert.equal(downloads.length,0,'Scan-only must not download');
    await panel.locator('#pauseButton').click();await panel.locator('#testButton').waitFor({state:'visible'});
    await page.waitForTimeout(1000);
    await panel.locator('#testButton').click();
    await page.waitForFunction(()=>document.querySelector('#metaai-bulk-v21').shadowRoot.querySelector('#completed').textContent==='3',null,{timeout:30000});
    await page.waitForFunction(()=>document.querySelector('#metaai-bulk-v21').shadowRoot.querySelector('#testButton').disabled===false);
    assert.equal(await savedCount(),3,'Test must save exactly three files');
    await page.waitForTimeout(1800);
    await panel.locator('#allButton').click();
    await page.waitForFunction(()=>document.querySelector('#metaai-bulk-v21').shadowRoot.querySelector('#completed').textContent==='6',null,{timeout:30000});
    await page.waitForFunction(()=>document.querySelector('#metaai-bulk-v21').shadowRoot.querySelector('#scan').textContent.includes('listenin sonu gözlendi'),null,{timeout:45000});
    assert.equal(await savedCount(),6,'Hash duplicate and unrelated recommendation must not save');
    const state=await worker.evaluate(async()=>{await snapshot();return summary();});
    assert.equal(state.counts.total,7);assert.equal(state.counts.completed,6);assert.equal(state.counts.duplicate,1);assert.equal(state.enabled,false);
    await page.reload();await page.waitForFunction(()=>document.querySelector('#metaai-bulk-v21')?.shadowRoot.querySelector('#completed').textContent==='6');
    await panel.locator('#scanButton').click();await page.waitForTimeout(1200);assert.equal(await savedCount(),6,'Later scan-only must not restart downloads');await panel.locator('#pauseButton').click();
    const report=await worker.evaluate(async()=>handle({type:'GET_REPORT',scope:'meta.ai/create|offline-test'},{id:chrome.runtime.id}));
    assert(report.items.filter(i=>i.status==='completed').every(i=>i.width===640&&i.height===960&&i.sha256.length===64&&i.url===''));
    await page.screenshot({path:path.join(out,'synthetic-panel.png')});
    for(const item of report.items.filter(i=>i.status==='completed')){const buffer=fs.readFileSync(item.filename);assert.equal(require('node:crypto').createHash('sha256').update(buffer).digest('hex'),item.sha256);}
    const validation=await worker.evaluate(async()=>{
      const a=await offscreen({type:'VERIFY',token:'test-pdf',url:'https://fixture.fbcdn.net/bad.pdf',settings:db.meta.settings});
      const b=await offscreen({type:'VERIFY',token:'test-broken',url:'https://fixture.fbcdn.net/broken.png',settings:db.meta.settings});
      await release('test-pdf');await release('test-broken');return {pdf:a,brokenImage:b};
    });
    assert.equal(validation.pdf.ok,false);assert.equal(validation.brokenImage.ok,false);
    await fs.promises.writeFile(path.join(out,'browser-results.json'),JSON.stringify({kind:'isolated Chromium synthetic integration; no real account',passed:true,savedFiles:await savedCount(),state,report:report.items,validation,errors},null,2));
    assert.equal(errors.length,0,errors.join('\n'));
    console.log(JSON.stringify({passed:true,files:await savedCount(),total:state.counts.total,duplicates:state.counts.duplicate,errors,evidence:out}));
  }catch(error){
    const pages=context.pages();const page=pages.find(p=>p.url().includes('meta.ai'));
    if(page){await page.screenshot({path:path.join(out,'failure.png')});console.error('PANEL',await page.locator('#metaai-bulk-v21').innerText());}
    const worker=context.serviceWorkers()[0];if(worker)console.error('STATE',JSON.stringify(await worker.evaluate(async()=>{const d=await snapshot();return {meta:d.meta,items:[...d.items.values()]};})));
    throw error;
  }finally{await context.close();await new Promise(resolve=>server.close(resolve));}
})().catch(e=>{console.error(e);process.exitCode=1;});
