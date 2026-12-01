'use strict';
// Isolated MV3 integration: synthetic pages/images only, never a signed-in profile.
const fs=require('node:fs'),path=require('node:path'),https=require('node:https'),assert=require('node:assert/strict');
const {chromium}=require('playwright');
const root=path.resolve(__dirname,'..'),out=path.resolve(root,'..','MetaAI_tekrar_koruma_20261124');
const certs=path.resolve(root,'..','MetaAI_v21_test_evidence'),errors=[],requests=[];
fs.mkdirSync(out,{recursive:true});
const profile=fs.mkdtempSync(path.join(out,'synthetic-profile-'));
let context,server,png,images=['a'];
const html=()=>`<!doctype html><html lang="tr"><meta charset="utf-8"><title>İzole tekrar indirme testi</title><style>body{font:16px system-ui}main{height:95vh;overflow:auto}img{width:150px;height:210px}</style><nav>offline-test</nav><main data-scroll-container="true"><h1>Oluşturulanlar</h1>${images.map(n=>`<img data-testid="generated-image" src="https://fixture.fbcdn.net/${n}.png" alt="Sentetik ${n}">`).join('')}</main></html>`;
async function launch(){
  context=await chromium.launchPersistentContext(profile,{channel:'chromium',headless:true,acceptDownloads:true,downloadsPath:path.join(out,'synthetic-downloads'),viewport:{width:1100,height:850},args:[`--disable-extensions-except=${root}`,`--load-extension=${root}`,'--ignore-certificate-errors','--no-proxy-server',`--host-resolver-rules=MAP fixture.fbcdn.net 127.0.0.1:${server.address().port}`]});
  await context.route('**/*',route=>{
    const url=new URL(route.request().url());
    if(url.hostname==='www.meta.ai')return route.fulfill({contentType:'text/html',body:html()});
    if(url.hostname==='fixture.fbcdn.net')return route.fulfill({contentType:'image/png',body:png});
    return route.abort();
  });
  const worker=context.serviceWorkers()[0]||await context.waitForEvent('serviceworker');
  const page=await context.newPage();page.on('pageerror',e=>errors.push(e.message));
  return {worker,page};
}
async function idle(worker){
  for(let n=0;n<200;n++){
    const state=await worker.evaluate(async()=>{await snapshot();return summary();});
    if(!state.enabled&&!state.counts.active&&!state.scan?.running)return state;
    await new Promise(r=>setTimeout(r,200));
  }
  throw Error('Synthetic queue did not finish');
}
(async()=>{
  try{
    const setup=await chromium.launch({headless:true});const drawing=await setup.newPage();
    png=Buffer.from(await drawing.evaluate(()=>{const c=document.createElement('canvas');c.width=640;c.height=960;const g=c.getContext('2d');g.fillStyle='#187a96';g.fillRect(0,0,640,960);return c.toDataURL('image/png').split(',')[1];}),'base64');await setup.close();
    server=https.createServer({key:fs.readFileSync(path.join(certs,'fixture-key.pem')),cert:fs.readFileSync(path.join(certs,'fixture-cert.pem'))},(req,res)=>{requests.push(req.url);res.writeHead(200,{'Content-Type':'image/png','Access-Control-Allow-Origin':'*'});res.end(png);});
    await new Promise((resolve,reject)=>{server.once('error',reject);server.listen(0,'127.0.0.1',resolve);});
    let {worker,page}=await launch();await page.goto('https://www.meta.ai/create');
    let panel=page.locator('#metaai-bulk-v21');await panel.locator('#allButton').click();
    let state=await idle(worker);assert.equal(state.counts.completed,1);
    const original=await worker.evaluate(async()=>[...(await snapshot()).items.values()][0]);
    const moved=path.join(out,'renamed-and-moved','different-name.png');fs.mkdirSync(path.dirname(moved),{recursive:true});fs.renameSync(original.filename,moved);
    await worker.evaluate(async()=>{await chrome.downloads.erase({});return handle({type:'CHECK_FILES',scope:'meta.ai/create|offline-test'},{});});
    let confirmation='';page.once('dialog',async dialog=>{confirmation=dialog.message();await dialog.accept();});
    await panel.locator('summary').click();await panel.locator('#clearButton').click();
    assert.match(confirmation,/kalıcı geçmişi/);
    assert.equal(await worker.evaluate(async()=> (await snapshot()).items.size),0);
    await context.close();context=null;
    images=['a','renamed-source'];({worker,page}=await launch());await page.goto('https://www.meta.ai/create');panel=page.locator('#metaai-bulk-v21');
    await panel.locator('#allButton').click();state=await idle(worker);
    assert.equal(state.counts.duplicate,2);assert.equal(state.counts.uniqueDownloaded,1);
    const saved=await worker.evaluate(async()=>chrome.downloads.search({}));assert.equal(saved.length,0,'No new file after rename, move, erased history, reset and restart');
    const rows=await worker.evaluate(async()=>[...(await snapshot()).items.values()]);
    assert.equal(rows.find(x=>x.key.endsWith('/a.png')).attempts,0,'Known source skipped before fetching');
    assert.equal(rows.find(x=>x.key.endsWith('/renamed-source.png')).attempts,1,'Unknown source compared by verified SHA-256');
    assert(fs.existsSync(moved));assert.equal(errors.length,0,errors.join('\n'));
    await page.screenshot({path:path.join(out,'synthetic-dedup-panel.png')});
    const result={passed:true,kind:'isolated real Chromium with synthetic Meta AI pages',initialDownloads:1,repeatedDownloads:0,checks:['rename and move','Chrome history erased','queue reset confirmation','browser restart','same source skipped before fetch','changed source blocked by SHA-256'],state,requests,errors};
    fs.writeFileSync(path.join(out,'browser-results.json'),JSON.stringify(result,null,2));console.log(JSON.stringify(result));
  }finally{if(context)await context.close();if(server)await new Promise(r=>server.close(r));}
})().catch(e=>{console.error(e);process.exitCode=1;});
