'use strict';
// Continue the completed disposable integration profile's final folder audit.
// No production is repeated and no real Meta profile is accessed.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict'),crypto=require('node:crypto');
const {chromium}=require('playwright');
const root=path.resolve(__dirname,'..'),out=path.resolve(process.argv[2]);
(async()=>{
 const profile=fs.readdirSync(out).find(x=>x.startsWith('profile-'));
 let context;
 try{
  context=await chromium.launchPersistentContext(path.join(out,profile),{channel:'chromium',headless:true,acceptDownloads:true,downloadsPath:path.join(out,'downloads'),args:[`--disable-extensions-except=${root}`,`--load-extension=${root}`,'--host-resolver-rules=MAP * ~NOTFOUND,EXCLUDE 127.0.0.1','--disable-background-networking']});
  await context.route('**/*',route=>new URL(route.request().url()).hostname==='127.0.0.1'?route.continue():route.abort());
  const worker=context.serviceWorkers()[0]||await context.waitForEvent('serviceworker');
  const items=await worker.evaluate(async()=>{await snapshot();return [...db.items.values()].map(x=>({key:x.key,requestedFilename:x.requestedFilename,status:x.status,attempts:x.attempts,filename:x.filename}));});
  const requested=items.filter(x=>x.requestedFilename).map(x=>x.requestedFilename);
  assert.equal(requested.length,42);
  assert(requested.every(x=>x.startsWith('MetaAI_Akislar/TEST Botanik/')||x.startsWith('MetaAI_Akislar/TEST Manzara/')));
  assert.equal(items.filter(x=>/\/image[123]\.png$/.test(x.key)).length,0);
  assert.equal(items.find(x=>x.key.includes('stale-old.png')).attempts,0);
  const folder1=path.join(out,'archive','TEST Botanik'),folder2=path.join(out,'archive','TEST Manzara');
  const first=fs.readdirSync(folder1).filter(x=>x.endsWith('.png')),second=fs.readdirSync(folder2).filter(x=>x.endsWith('.png'));
  assert.equal(first.length,40);assert.equal(second.length,20);
  const shared=second.filter(x=>first.includes(x));assert.equal(shared.length,18);
  for(const folder of [folder1,folder2])for(const file of fs.readdirSync(folder).filter(x=>x.endsWith('.png')))assert.equal(crypto.createHash('sha256').update(fs.readFileSync(path.join(folder,file))).digest('hex'),file.replace('.png',''));
  const key=fs.readFileSync(path.join(out,'state','panel.key'),'utf8').trim();
  const state=await(await fetch('http://127.0.0.1:18766/ui/state',{headers:{Authorization:'Bearer '+key}})).json();
  assert.equal(state.counts.files,42);assert.equal(state.counts.sources,60);
  assert(state.runs.length===2&&state.runs.every(x=>x.state==='completed'));
  const proof={kind:'isolated Chromium, synthetic Meta pages, real MV3 and local server; no real Meta account',passed:true,categories:{'TEST Botanik':40,'TEST Manzara':20},sharedBytesCopiedToBoth:18,verifiedFiles:42,verifiedSources:60,chromeDestinationRequestsVerified:42,oldBaselineImagesQueued:0,staleQueueAttempts:0,finalAudit:'reopened completed disposable profile; production was not repeated',note:'Playwright uses GUID physical download paths; requested Chrome destinations and actual canonical category folders verified separately'};
  fs.writeFileSync(path.join(out,'integration-result.json'),JSON.stringify(proof,null,2));console.log(JSON.stringify(proof));
 }finally{if(context)await context.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
