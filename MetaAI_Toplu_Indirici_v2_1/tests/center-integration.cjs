'use strict';
// Fully isolated fixture: NO Meta or mailbox requests, no real account, no paid API.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),https=require('node:https');
const {chromium}=require('playwright');
const root=path.resolve(__dirname,'..'),base='http://127.0.0.1:18766',out=process.env.META_CENTER_TEST_OUT||path.resolve(root,'..','Merkez_test_kanitlari');
const key=fs.readFileSync(path.join(out,process.env.META_CENTER_TEST_STATE||'state','panel.key'),'utf8').trim(),downloads=path.join(out,'downloads');
fs.mkdirSync(downloads,{recursive:true});
async function api(route,data){const r=await fetch(base+route,{method:data===undefined?'GET':'POST',headers:{Authorization:'Bearer '+key,'Content-Type':'application/json'},body:data===undefined?undefined:JSON.stringify(data)});const j=await r.json();if(!r.ok||!j.ok)throw Error(JSON.stringify(j));return j;}
const html=`<!doctype html><html lang="tr"><meta charset="utf-8"><title>Sentetik Meta fixture — gerçek hesap değildir</title><style>body{margin:0;font:15px system-ui;background:#eee}nav{width:120px;position:fixed}main{margin-left:130px;padding:14px;height:100vh;overflow:auto;box-sizing:border-box}.grid{display:grid;grid-template-columns:repeat(4,100px);gap:10px}img{width:100px;height:125px}textarea{display:block;width:500px;min-height:50px}.ref{width:60px;height:60px}</style><nav><button aria-label="Profile">fixture-account</button><button id="new" aria-label="New chat">New chat</button></nav><main data-scroll-container="true" id="main"></main><script>
 const main=document.getElementById('main');let count=Number(localStorage.getItem('generated')||3);
 function image(i){return '<img data-testid="generated-image" src="https://fixture.fbcdn.net/image'+i+'.png" alt="Fixture '+i+'">';}
 if(location.pathname==='/create'){main.innerHTML='<h1>Oluşturulanlar</h1>'+(count?'<div class="grid">'+Array.from({length:count},(_,i)=>image(i+1)).join('')+'</div>':'<p>No creations yet</p>');}
 else{main.innerHTML='<div id="messages"></div><textarea aria-label="Message"></textarea><input type="file"><button aria-label="Send message" id="send">Send message</button>';
 document.querySelector('input[type=file]').onchange=e=>{const img=document.createElement('img');img.src=URL.createObjectURL(e.target.files[0]);img.className='ref';main.append(img);};
 document.getElementById('new').onclick=()=>{document.getElementById('messages').replaceChildren();history.replaceState(null,'','/');};
 document.getElementById('send').onclick=()=>{const t=document.querySelector('textarea'),value=t.value;t.value='';const messages=document.getElementById('messages');const user=document.createElement('div');user.dataset.messageAuthorRole='user';user.textContent=value;messages.append(user);const response=document.createElement('div');response.dataset.messageAuthorRole='assistant';response.setAttribute('aria-busy','true');response.textContent='Preparing';messages.append(response);history.replaceState(null,'','/chat/fixture');setTimeout(()=>{response.textContent='Ready '+value;if(value==='P3'||value==='MORE'){response.innerHTML+='<div class="grid">'+Array.from({length:20},(_,i)=>image(count+i+1)).join('')+'</div>';count+=20;localStorage.setItem('generated',count);}response.removeAttribute('aria-busy');},300);};}
 </script></html>`;
(async()=>{
 const pngs=[];let context,server,errors=[];
 try{
  const certDir=path.resolve(root,'..','MetaAI_v21_test_evidence');
  server=https.createServer({key:fs.readFileSync(path.join(certDir,'fixture-key.pem')),cert:fs.readFileSync(path.join(certDir,'fixture-cert.pem'))},(req,res)=>{
   const index=Number(req.url.match(/image(\d+)/)?.[1]||0);res.writeHead(200,{'Content-Type':'image/png','Access-Control-Allow-Origin':'*'});res.end(Buffer.from(pngs[index%pngs.length]||'','base64'));
  });
  await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(443,'127.0.0.1',resolve);});
  const profile=fs.mkdtempSync(path.join(out,'profile-'));
  context=await chromium.launchPersistentContext(profile,{channel:'chromium',headless:true,acceptDownloads:true,downloadsPath:downloads,viewport:{width:1200,height:850},args:[`--disable-extensions-except=${root}`,`--load-extension=${root}`,'--ignore-certificate-errors','--no-proxy-server','--host-resolver-rules=MAP fixture.fbcdn.net 127.0.0.1']});
  // This disposable test profile uses Chrome's own toggle, not copied secure prefs.
  const manager=await context.newPage();await manager.goto('chrome://extensions/');
  await manager.locator('#devMode').waitFor();if(!await manager.locator('#devMode').evaluate(element=>element.checked))await manager.locator('#devMode').click();
  assert.equal(await manager.locator('#devMode').evaluate(element=>element.checked),true);await manager.close();
  context.on('page',page=>page.on('pageerror',error=>errors.push(error.message)));
  const fixture=await context.newPage();
  for(let i=0;i<42;i++)pngs.push(await fixture.evaluate(i=>{const c=document.createElement('canvas');c.width=256;c.height=320;const x=c.getContext('2d');x.fillStyle='hsl('+(i*31%360)+' 70% 40%)';x.fillRect(0,0,256,320);x.fillStyle='white';x.font='32px sans-serif';x.fillText('TEST '+i,10,100);return c.toDataURL('image/png').split(',')[1];},i));
  await fixture.close();
  await context.route('**/*',route=>{const u=new URL(route.request().url());if(u.hostname==='www.meta.ai'||u.hostname==='meta.ai')return route.fulfill({contentType:'text/html',body:html});if(u.hostname==='127.0.0.1'||u.hostname==='fixture.fbcdn.net')return route.continue();return route.abort();});
  await api('/ui/settings',{download_root:downloads,archive_root:path.join(out,'archive')});
  const account=(await api('/ui/account',{label:'Fixture account'})).account_id;
  const code=(await api('/ui/pair',{account_id:account})).code;
  let worker=context.serviceWorkers()[0]||await context.waitForEvent('serviceworker');
  await worker.evaluate(({code,base})=>centerPair(code,base),{code,base});
  await api('/ui/check',{account_id:account});
  const until=async(fn,timeout=30000)=>{const end=Date.now()+timeout;while(Date.now()<end){const value=await fn();if(value)return value;await new Promise(r=>setTimeout(r,500));}throw Error('Fixture timeout');};
  await until(async()=>{await worker.evaluate(()=>centerTick());return (await api('/ui/state')).accounts.find(a=>a.id===account)?.state==='ready';});
  const replacement=context.waitForEvent('serviceworker',{timeout:20000});
  await worker.evaluate(()=>chrome.runtime.reload()).catch(()=>{});
  worker=await replacement;
  const reference=await api('/ui/reference',{data:pngs[0]});
  // Leave a waiting item from an earlier flow. A new flow must not drain it.
  await worker.evaluate(async account=>{const scope='meta.ai/create|center:'+account,sender={tab:{id:999}};const scan=await handle({type:'BEGIN_SCAN',mode:'scan',scope},sender);await handle({type:'ADD_MEDIA',scope,scanId:scan.scanId,items:[{url:'https://fixture.fbcdn.net/stale-old.png'}]},sender);await handle({type:'END_SCAN',scope,scanId:scan.scanId,reason:'end-observed'},sender);},account);
  const recipe={reference_id:reference.reference_id,prompts:['P1','P2','P3','MORE'],batch_size:20,max_cycles:2};
  const flow1=(await api('/ui/flow-save',{name:'TEST Botanik',recipe})).flow_id;
  const run=(await api('/ui/start',{flow_id:flow1,account_ids:[account]})).runs[0];
  let latest,lastPhase='';
  await until(async()=>{
   await worker.evaluate(()=>centerTick());latest=await api('/ui/state');const r=latest.runs.find(r=>r.id===run);
   const phase=r.state+':'+r.phase+':'+r.cycle;if(phase!==lastPhase){console.log(phase);lastPhase=phase;}
   if(r.detail.includes('Yeniden')){const diagnostics=await worker.evaluate(async()=>({journal:await centerJournal(),tabs:await chrome.tabs.query({}),error:(await chrome.storage.local.get('meta_center_error')).meta_center_error}));fs.writeFileSync(path.join(out,'diagnostics.json'),JSON.stringify(diagnostics,null,2));}
   if(r.state==='review'){const diagnostics=await worker.evaluate(async()=>({journal:await centerJournal(),tabs:await chrome.tabs.query({}),error:(await chrome.storage.local.get('meta_center_error')).meta_center_error}));fs.writeFileSync(path.join(out,'diagnostics.json'),JSON.stringify(diagnostics,null,2));throw Error('Run review: '+r.detail);}
   return r.state==='completed';
  },240000);
  assert.equal(latest.runs.find(r=>r.id===run).generated,40);assert.equal(latest.counts.files,40);assert.equal(latest.counts.sources,40);
  const isolation=await worker.evaluate(async()=>{await snapshot();return [...db.items.values()].map(x=>({key:x.key,status:x.status,scope:x.scope,attempts:x.attempts}));});
  const stale=isolation.find(x=>x.key.includes('stale-old.png'));
  assert.equal(stale.status,'waiting');assert.equal(stale.attempts,0);
  assert.equal(isolation.filter(x=>/\/image[123]\.png$/.test(x.key)).length,0,'Baseline images must never enter the new download queue');
  const before=(await worker.evaluate(()=>chrome.downloads.search({}))).filter(x=>x.state==='complete').length;
  // A second full scan must retrieve zero image files: central source identities survive runs.
  // Invoke the existing scanner in its isolated content world through a second one-cycle run:
  // its baseline must skip all 40 verified prior images before sending another prompt.
  const flow2=(await api('/ui/flow-save',{name:'TEST Manzara',recipe:{...recipe,max_cycles:1}})).flow_id;
  const run2=(await api('/ui/start',{flow_id:flow2,account_ids:[account]})).runs[0];
  await until(async()=>{await worker.evaluate(()=>centerTick());const r=(await api('/ui/state')).runs.find(x=>x.id===run2);return r.phase==='open';},45000);
  await api('/ui/control',{run_id:run2,action:'pause'});
  const after=(await worker.evaluate(()=>chrome.downloads.search({}))).filter(x=>x.state==='complete').length;
  assert.equal(after,before,'Already archived images must not be downloaded a second time');
  const report=await api('/ui/export',{});assert.equal(report.csv.split('\n').filter(Boolean).length,41);
  await api('/ui/control',{run_id:run2,action:'resume'});
  await until(async()=>{await worker.evaluate(()=>centerTick());const r=(await api('/ui/state')).runs.find(x=>x.id===run2);if(r.state==='review')throw Error(r.detail);return r.state==='completed';},180000);
  const firstFolder=path.join(out,'archive','TEST Botanik'),secondFolder=path.join(out,'archive','TEST Manzara');
  const firstFiles=fs.readdirSync(firstFolder).filter(x=>x.endsWith('.png')),secondFiles=fs.readdirSync(secondFolder).filter(x=>x.endsWith('.png'));
  assert.equal(firstFiles.length,40);assert.equal(secondFiles.length,20);
  const shared=secondFiles.filter(x=>firstFiles.includes(x));assert.equal(shared.length,18,'Identical bytes from new media sources must still have a physical copy in each category');
  for(const file of secondFiles)assert.equal(require('node:crypto').createHash('sha256').update(fs.readFileSync(path.join(secondFolder,file))).digest('hex'),file.replace('.png',''));
  // Playwright saves accepted downloads under GUIDs. The extension's durable
  // requestedFilename records the actual Chrome download destination request.
  const paths=await worker.evaluate(async()=>{await snapshot();return [...db.items.values()].filter(x=>x.requestedFilename).map(x=>x.requestedFilename);});
  assert.equal(paths.length,42);
  assert(paths.every(x=>x.startsWith('MetaAI_Akislar/TEST Botanik/')||x.startsWith('MetaAI_Akislar/TEST Manzara/')));
  latest=await api('/ui/state');assert.equal(latest.counts.sources,60);assert.equal(latest.counts.files,42);
  const proof={kind:'isolated Chromium with synthetic Meta pages; real extension and local server; no real account',passed:true,baselineOldImages:3,baselineImagesQueued:0,staleOldQueueAttempts:stale.attempts,extensionReloadRecovered:true,categories:{'TEST Botanik':40,'TEST Manzara':20},sharedBytesCopiedToBoth:shared.length,verifiedFiles:42,verifiedSources:60,repeatedScanAdditionalDownloads:after-before,errors};
  assert.deepEqual(errors,[]);
  fs.writeFileSync(path.join(out,'integration-result.json'),JSON.stringify(proof,null,2));console.log(JSON.stringify(proof));
 }catch(error){fs.writeFileSync(path.join(out,'integration-result.json'),JSON.stringify({passed:false,error:error.stack,errors},null,2));console.error(error);process.exitCode=1;}
 finally{if(context)await context.close();if(server)await new Promise(resolve=>server.close(resolve));}
})();
