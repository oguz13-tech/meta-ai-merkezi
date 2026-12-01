'use strict';
// Real extension, synthetic Meta UI and local bytes; never uses an account.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),https=require('node:https');
const {chromium}=require('playwright');
const root=path.resolve(__dirname,'..'),out=path.resolve(root,'..','MetaAI_medya_temizligi_20261124'),certs=path.resolve(root,'..','MetaAI_v21_test_evidence');
const remaining=new Set(['a','b']),deleted=[],errors=[],pngs=[];
const html=()=>`<!doctype html><meta charset="utf-8"><title>Sentetik Medya temizliği</title><style>main{height:90vh;overflow:auto}img{width:100px;height:140px}.card{display:inline-block}</style><nav>offline-test</nav><main data-scroll-container="true"><h1>Oluşturulanlar</h1>${[...remaining].map(k=>`<div class="card group/media-item" data-key="${k}"><img data-testid="generated-image" src="https://fixture.fbcdn.net/${k}.png"><button aria-label="Diğer seçenekler" onclick="showMenu(this)">...</button></div>`).join('')}<img src="https://fixture.fbcdn.net/recommended.png" alt="Öneri, silinmez"><div id="unknown">İndirilmemiş içerik korunur</div></main><script>
function showMenu(button){const card=button.closest('.card'),menu=document.createElement('div');menu.role='menu';menu.innerHTML='<button role="menuitem">Sil</button>';document.body.append(menu);menu.firstChild.onclick=()=>{menu.remove();const d=document.createElement('div');d.role='alertdialog';d.innerHTML='<h2>Medyayı sil?</h2><button>Sil</button>';document.body.append(d);d.querySelector('button').onclick=async()=>{await fetch('/remove/'+card.dataset.key,{method:'POST'});card.remove();d.remove();};};}
</script>`;
(async()=>{
 fs.mkdirSync(out,{recursive:true});
 const server=https.createServer({key:fs.readFileSync(path.join(certs,'fixture-key.pem')),cert:fs.readFileSync(path.join(certs,'fixture-cert.pem'))},(req,res)=>{
  const index=req.url.includes('/b.png')?1:0;res.writeHead(200,{'Content-Type':'image/png','Access-Control-Allow-Origin':'*'});res.end(Buffer.from(pngs[index]||'','base64'));
 });
 await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(443,'127.0.0.1',resolve);});
 const context=await chromium.launchPersistentContext(fs.mkdtempSync(path.join(out,'profile-')),{channel:'chromium',headless:true,acceptDownloads:true,downloadsPath:path.join(out,'downloads'),viewport:{width:1100,height:800},args:[`--disable-extensions-except=${root}`,`--load-extension=${root}`,'--ignore-certificate-errors','--no-proxy-server','--host-resolver-rules=MAP fixture.fbcdn.net 127.0.0.1']});
 try{
  const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));
  for(const color of ['red','blue'])pngs.push(await page.evaluate(color=>{const c=document.createElement('canvas');c.width=256;c.height=320;c.getContext('2d').fillStyle=color;c.getContext('2d').fillRect(0,0,256,320);return c.toDataURL().split(',')[1];},color));
  await context.route('**/*',route=>{const u=new URL(route.request().url());if(u.hostname==='www.meta.ai'){
   if(u.pathname.startsWith('/remove/')){const key=u.pathname.split('/').at(-1);remaining.delete(key);deleted.push(key);return route.fulfill({body:'ok'});}
   return route.fulfill({contentType:'text/html',body:html()});
  }if(u.hostname==='fixture.fbcdn.net')return route.fulfill({contentType:'image/png',body:Buffer.from(pngs[u.pathname.includes('/b.png')?1:0],'base64')});return route.abort();});
  const worker=context.serviceWorkers()[0]||await context.waitForEvent('serviceworker');
  await page.goto('https://www.meta.ai/create');const panel=page.locator('#metaai-bulk-v21');await panel.waitFor();
  await panel.locator('#allButton').click();
  await page.waitForFunction(()=>{const panel=document.querySelector('#metaai-bulk-v21').shadowRoot;
   return panel.querySelector('#completed').textContent==='2'&&panel.querySelector('#scan').textContent.includes('listenin sonu gözlendi');
  },null,{timeout:75000});
  assert.deepEqual(deleted,[]);assert.equal(remaining.size,2);assert.equal(await page.locator('#unknown').count(),1);assert.equal(await page.locator('img[alt^="Öneri"]').count(),1);
  const state=await worker.evaluate(async()=>{await snapshot();return summary();});assert.equal(state.counts.completed,2);
  const files=await worker.evaluate(async()=> (await chrome.downloads.search({})).filter(x=>x.state==='complete'));assert.equal(files.length,2);assert(files.every(x=>fs.existsSync(x.filename)));
  await page.reload();assert.equal(await page.locator('main img[data-testid="generated-image"]').count(),2);assert.equal(await page.locator('#unknown').count(),1);
  // A stale receipt or denied authorization must not click Delete.
  await page.evaluate(()=>{document.querySelector('main').insertAdjacentHTML('beforeend','<div class="group/media-item" id="protected"><img data-testid="generated-image" src="https://fixture.fbcdn.net/protected.png"><button aria-label="Diğer seçenekler" onclick="showMenu(this)">...</button></div>');});
  await page.addScriptTag({path:path.join(root,'common.js')});await page.addScriptTag({path:path.join(root,'gallery.js')});await page.addScriptTag({path:path.join(root,'cleanup.js')});
  const denied=await page.evaluate(async()=>{try{await MetaMediaCleanup.run(['fixture.fbcdn.net/protected.png'],{authorize:async()=>[],guard:async()=>{}});return '';}catch(e){return e.message;}});
  assert.match(denied,/kopya yok/);assert.equal(await page.locator('#protected').count(),1);assert.equal(await page.locator('[role="alertdialog"]').count(),0);
  await page.locator('[role="menu"]').evaluate(menu=>menu.remove());
  const authorized=await page.evaluate(()=>MetaMediaCleanup.run(['fixture.fbcdn.net/a.png'],{authorize:async keys=>keys.filter(key=>key==='fixture.fbcdn.net/a.png'),guard:async()=>{}}));
  assert.deepEqual(authorized.removed_keys,['fixture.fbcdn.net/a.png']);assert.deepEqual(deleted,['a']);
  assert.deepEqual(errors,[]);
  const result={passed:true,kind:'isolated Chromium synthetic UI, real extension downloads and simulated center authorization',deleted,files:files.map(x=>x.filename),protectedUndownloaded:true,standalonePreservedMedia:true,reloadConfirmed:true,errors};
  fs.writeFileSync(path.join(out,'browser-results.json'),JSON.stringify(result,null,2));console.log(JSON.stringify(result));
 }finally{await context.close();await new Promise(resolve=>server.close(resolve));}
})().catch(e=>{console.error(e);process.exitCode=1;});
