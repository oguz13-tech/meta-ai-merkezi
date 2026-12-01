'use strict';
importScripts('common.js');
const C=MetaCore,MAX_ITEMS=25000,MAX_ACTIVE=2;
const MAX_REFRESH_STALLS=2,MAX_LINK_FAILURES=3;
const ALARM='metaai-v21-reconcile',WAKE='metaai-v21-wake';
const RECEIPT='metaai_v21_receipt_';
let receipts=new Map(),receiptHashes=new Map();
const receiptKey=(scope,key)=>RECEIPT+JSON.stringify([scope,key]);
function downloaded(item){return Boolean(item.sha256&&(item.status==='completed'||item.downloaded||
  (item.status==='duplicate'&&item.central)||(item.finished&&item.filename)));}
function receiptFor(item){return {scope:item.scope,key:item.key,sha256:item.sha256,width:item.width,height:item.height,
  bytes:item.bytes,filename:item.filename||item.archivePath||'',finished:item.finished||Date.now()};}
let db,loading,chain=Promise.resolve(),pumping=false,pumpAgain=false,offscreenCreating,wakeTimer;
let keyIndex=new Map(),hashIndex=new Map();
const waitingByScope=new Map(),activeIds=new Set(),activeDownloadIds=new Map(),verifyingJobs=new Set();
function indexQueueChange(old,item){
  if(old?.status==='waiting'&&(item.status!=='waiting'||old.scope!==item.scope)){
    const waiting=waitingByScope.get(old.scope);waiting?.delete(old.id);
    if(!waiting?.size)waitingByScope.delete(old.scope);
  }
  if(item.status==='waiting'){
    if(!waitingByScope.has(item.scope))waitingByScope.set(item.scope,new Set());
    waitingByScope.get(item.scope).add(item.id);
  }
  if(C.ACTIVE.includes(item.status))activeIds.add(item.id);else activeIds.delete(item.id);
  if(old?.status==='active'&&Number.isInteger(old.downloadId)&&
     (item.status!=='active'||item.downloadId!==old.downloadId))activeDownloadIds.delete(old.downloadId);
  if(item.status==='active'&&Number.isInteger(item.downloadId))activeDownloadIds.set(item.downloadId,item.id);
}
function reindex(){keyIndex=new Map();hashIndex=new Map();waitingByScope.clear();activeIds.clear();activeDownloadIds.clear();for(const item of db.items.values()){
  indexQueueChange(null,item);
  keyIndex.set(item.scope+'|'+item.key,item.id);
  if(['completed','starting','active'].includes(item.status)&&item.sha256)hashIndex.set(item.sha256,item.id);
}}
async function load(){
  if(db)return db;
  if(!loading)loading=(async()=>{
    const all=await chrome.storage.local.get(null);const meta=all[C.META]?.schema===3?all[C.META]:C.fresh();
    const items=new Map(Object.entries(all).filter(([k,v])=>k.startsWith(C.ITEM)&&v.generation===meta.generation).map(([,v])=>[v.id,v]));
    // Receipts outlive queue resets, Chrome's history and files moved by the user.
    const saved=new Map(Object.entries(all).filter(([k,v])=>k.startsWith(RECEIPT)&&v.sha256&&v.scope&&v.key));
    const migrated={};
    for(const [key,item] of Object.entries(all))if(key.startsWith(C.ITEM)&&downloaded(item)){
      const key=receiptKey(item.scope,item.key);if(!saved.has(key)){const receipt=receiptFor(item);saved.set(key,receipt);migrated[key]=receipt;}
    }
    if(Object.keys(migrated).length)await chrome.storage.local.set(migrated);
    receipts=saved;receiptHashes=new Map([...saved.values()].map(x=>[x.sha256,x]));
    db={meta,items};reindex();return db;
  })().catch(e=>{loading=null;throw e;});
  return loading;
}
// Write only changed records. Publish changes to memory after storage succeeds.
function mutate(fn){
  const op=chain.then(async()=>{
    await load();const meta=structuredClone(db.meta),dirty=new Map();
    const tx={meta,all:()=>[...db.items.values()].map(x=>dirty.get(x.id)||x),
      hasWork:scope=>{
        for(const x of dirty.values())if(x.scope===scope&&(x.status==='waiting'||C.ACTIVE.includes(x.status)))return true;
        for(const id of waitingByScope.get(scope)||[])if(!dirty.has(id))return true;
        for(const id of activeIds)if(!dirty.has(id)&&db.items.get(id).scope===scope)return true;
        return false;
      },
      get:id=>dirty.get(id)||db.items.get(id),
      edit:id=>{if(!dirty.has(id)){const item=db.items.get(id);if(!item)throw Error('Kayıt bulunamadı.');dirty.set(id,structuredClone(item));}return dirty.get(id);},
      add:item=>dirty.set(item.id,item),reset:false};
    const answer=await fn(tx);meta.updated=Date.now();
    const newReceipts=new Map();
    for(const item of dirty.values())if(downloaded(item)){
      const key=receiptKey(item.scope,item.key);if(!receipts.has(key))newReceipts.set(key,receiptFor(item));
    }
    await chrome.storage.local.set({[C.META]:meta,...Object.fromEntries([...dirty].map(([id,item])=>[C.ITEM+id,item])),...Object.fromEntries(newReceipts)});
    for(const [key,receipt] of newReceipts){receipts.set(key,receipt);receiptHashes.set(receipt.sha256,receipt);}
    db.meta=meta;if(tx.reset){db.items.clear();reindex();}for(const [id,item] of dirty){const old=db.items.get(id);indexQueueChange(old,item);if(old?.sha256&&hashIndex.get(old.sha256)===id&&(old.sha256!==item.sha256||!['completed','starting','active'].includes(item.status)))hashIndex.delete(old.sha256);db.items.set(id,item);keyIndex.set(item.scope+'|'+item.key,id);
      if(item.sha256){if(['completed','starting','active'].includes(item.status))hashIndex.set(item.sha256,id);else if(hashIndex.get(item.sha256)===id)hashIndex.delete(item.sha256);}}
    return answer;
  });chain=op.catch(e=>console.warn('Meta AI kayıt hatası:',e));return op;
}
async function snapshot(){await chain;return load();}
function counts(scope){const result={total:0,waiting:0,active:0,completed:0,failed:0,review:0,duplicate:0,uniqueDownloaded:0},downloaded=new Set();
  for(const receipt of receipts.values())if(!scope||receipt.scope===scope)downloaded.add(receipt.sha256);
  for(const x of db.items.values()){if(scope&&x.scope!==scope)continue;result.total++;
    // Central archive hits remain downloaded on later scans; identical bytes count once.
    if(x.sha256&&(x.status==='completed'||(x.status==='duplicate'&&x.central)))downloaded.add(x.sha256);
    if(C.ACTIVE.includes(x.status))result.active++;else if(x.status in result)result[x.status]++;else result.review++;}
  result.uniqueDownloaded=downloaded.size;return result;}
function summary(scope){return {counts:counts(scope),settings:db.meta.settings,enabled:db.meta.enabled,budget:db.meta.budget,
  run:db.meta.run,scan:db.meta.scan,lastEvent:db.meta.lastEvent,nextAllowed:db.meta.nextAllowed,halted:Boolean(db.meta.halted),
  storageWait:db.meta.storageWait?.scope===scope?db.meta.storageWait?.detail||'':'',
  failures:[...db.items.values()].filter(x=>(!scope||x.scope===scope)&&['failed','review'].includes(x.status)).slice(-4).map(x=>`${x.seq}: ${x.error}`),
  recent:[...db.items.values()].filter(x=>(!scope||x.scope===scope)&&x.status==='completed').slice(-3).map(x=>({seq:x.seq,width:x.width,height:x.height,bytes:x.bytes,filename:x.filename}))};}
function scanLive(meta){return meta.scan?.running&&Date.now()-meta.scan.heartbeat<45000;}
function requestRefresh(tx){
  const run=tx.meta.run;
  if(!run?.autoRefresh||tx.meta.budget!==null||tx.meta.halted||!tx.meta.enabled||run.refresh)return;
  const pending=tx.all().filter(x=>x.scope===run.scope&&x.status==='waiting');
  if(!pending.length)return;
  run.refreshStalls=run.refreshBaseline!==undefined&&pending.length>=run.refreshBaseline?(run.refreshStalls||0)+1:0;
  if(run.refreshStalls>=MAX_REFRESH_STALLS){
    tx.meta.enabled=false;tx.meta.halted=true;
    tx.meta.lastEvent=`${pending.length} kaydın bağlantısı otomatik yenilemelerde bulunamadı. Kütüphane görünümünü veya oturumu kontrol edin; kayıtlar korundu.`;return;
  }
  run.refreshBaseline=pending.length;run.refreshRound=(run.refreshRound||0)+1;
  run.refresh={id:crypto.randomUUID(),scope:run.scope,runId:run.id,notBefore:tx.meta.nextAllowed,round:run.refreshRound};
  tx.meta.lastEvent=`${pending.length} kalan kaydın bağlantıları otomatik yenileniyor. Kütüphane sekmesini açık tutun.`;
}
function finishIfIdle(tx){
  if(!tx.meta.enabled)return;
  const busy=tx.hasWork(tx.meta.run?.scope);
  if(!busy&&!scanLive(tx.meta)){tx.meta.enabled=false;tx.meta.lastEvent='İndirme kuyruğu tamamlandı. Sonraki tarama kendiliğinden indirme başlatmaz.';}
  if(tx.meta.budget!==null&&tx.meta.budget<=0){tx.meta.enabled=false;tx.meta.lastEvent='3 denemelik test sınırına ulaşıldı. Sonuçları kontrol edin.';}
}
async function ensureOffscreen(){
  const existing=await chrome.runtime.getContexts({contextTypes:['OFFSCREEN_DOCUMENT'],documentUrls:[chrome.runtime.getURL('offscreen.html')]});
  if(existing.length)return;
  if(!offscreenCreating)offscreenCreating=chrome.offscreen.createDocument({url:'offscreen.html',reasons:['BLOBS'],justification:'Görseli açarak doğrulamak ve doğrulanan aynı dosyayı indirmek.'}).finally(()=>offscreenCreating=null);
  await offscreenCreating;
}
async function offscreen(message){await ensureOffscreen();const result=await chrome.runtime.sendMessage({target:'offscreen',...message});if(!result)throw Error('Görsel doğrulama bileşeninden yanıt alınamadı.');return result;}
async function release(token){if(token)try{await offscreen({type:'RELEASE',token});}catch(e){console.warn(e);}}
function schedulePump(){if(pumping){pumpAgain=true;return;}void pump().catch(e=>void emergency(e));}
async function emergency(error){console.error(error);try{await mutate(tx=>{tx.meta.enabled=false;tx.meta.lastEvent='İşlem durdu: '+String(error.message||error).slice(0,200);});}catch(e){console.error('Kalıcı kayıt başarısız:',e);}}
async function holdForStorage(item,detail,keepDownload=false){
  await mutate(tx=>{
    const x=tx.edit(item.id);
    if(['completed','duplicate'].includes(x.status))return;
    if(!keepDownload){x.status='waiting';x.downloadId=null;delete x.blobUrl;}
    x.error=detail;
    tx.meta.storageWait={scope:x.scope,detail};
    tx.meta.enabled=false;tx.meta.halted=true;tx.meta.lastEvent=detail;
  });
}
async function fail(id,error,{http=0,retryAfter='',review=false,refresh=false}={}){
  await mutate(tx=>{const item=tx.edit(id);if(['completed','duplicate'].includes(item.status))return;
    item.status=review?'review':'failed';item.error=String(error).slice(0,300);item.needsRefresh=refresh||[401,403,410].includes(http);
    tx.meta.errorStreak++;
    const severe=[401,403,429].includes(http)||/SERVER_FORBIDDEN|SERVER_UNAUTHORIZED/.test(error);
    let backoff=Math.min(300000,tx.meta.settings.delay*Math.pow(2,Math.min(tx.meta.errorStreak,8)));
    if(retryAfter){const seconds=Number(retryAfter);const ms=Number.isFinite(seconds)?seconds*1000:Date.parse(retryAfter)-Date.now();if(Number.isFinite(ms)&&ms>0)backoff=Math.max(backoff,Math.min(ms,3600000));}
    tx.meta.nextAllowed=Math.max(tx.meta.nextAllowed,Date.now()+backoff);
    // Expired media links are renewed in the existing library tab. Login/rate-limit
    // errors and uncertain disk writes still require the original pause/review path.
    if(!review&&[403,404,410].includes(http)&&tx.meta.run?.autoRefresh&&tx.meta.budget===null&&!tx.meta.halted){
      item.refreshFailures=item.refreshRunId===tx.meta.run.id?(item.refreshFailures||0)+1:1;item.refreshRunId=tx.meta.run.id;
      if(item.refreshFailures<MAX_LINK_FAILURES){
        item.status='waiting';item.needsRefresh=true;tx.meta.run.refreshPending=true;
        tx.meta.lastEvent='Görsel bağlantısı yenilenip indirmeye otomatik devam edilecek.';return;
      }
      tx.meta.enabled=false;tx.meta.halted=true;tx.meta.lastEvent='Bağlantı otomatik yenilemeden sonra da alınamadı: '+item.error;return;
    }
    if(severe||tx.meta.errorStreak>=3){tx.meta.enabled=false;tx.meta.halted=true;tx.meta.lastEvent='İndirme duraklatıldı: '+item.error;}
    else tx.meta.lastEvent=`${item.seq}: ${item.error}`;
  });
}
async function launchVerified(id,result){
  await snapshot();
  let skip=false,token;
  let centralArtifact=null;
  if(typeof centerNeedSpace==='function')await centerNeedSpace(result.bytes);
  const categoryRun=db.items.get(id)?.scope.includes('|run:');
  // A global receipt proves a prior download, but a new category still needs
  // its own verified file. Ask the center to place the local copy first.
  if((categoryRun||!receiptHashes.has(result.sha256))&&typeof centerHash==='function')centralArtifact=await centerHash(db.items.get(id),result.sha256);
  await mutate(tx=>{const item=tx.edit(id);token=item.token;
    if(item.status!=='verifying'){skip=true;return;}
    const receipt=receiptHashes.get(result.sha256);
    if(receipt&&(!categoryRun||!centralArtifact)){Object.assign(item,{status:categoryRun?'review':'duplicate',downloaded:true,sha256:result.sha256,width:result.width,height:result.height,
      bytes:result.bytes,filename:receipt.filename,finished:Date.now(),error:categoryRun?'Bu görsel daha önce indirildi; kategori kopyası bulunamadı. Yeniden indirilmedi.':'Bu görsel daha önce indirildi; adı veya konumu değişse de tekrar kaydedilmez.'});skip=true;finishIfIdle(tx);return;}
    if(centralArtifact){Object.assign(item,{status:'duplicate',central:true,downloaded:true,sha256:result.sha256,width:result.width,height:result.height,bytes:result.bytes,filename:centralArtifact.path,finished:Date.now(),error:''});skip=true;finishIfIdle(tx);return;}
    const other=hashIndex.get(result.sha256);
    if(other&&other!==id&&C.ACTIVE.includes(tx.get(other)?.status)){item.status='waiting';item.waitForId=other;skip=true;return;}
    if(other&&other!==id&&(!categoryRun||tx.get(other)?.scope===item.scope)){item.status='duplicate';item.duplicateOf=other;item.sha256=result.sha256;item.width=result.width;item.height=result.height;
      item.error='Aynı dosya daha önce doğrulanarak indirildi.';skip=true;finishIfIdle(tx);return;}
    if(!tx.meta.enabled&&!(tx.meta.budget===0&&!tx.meta.halted&&tx.meta.run?.id===item.runId)){item.status='waiting';item.error='Doğrulandı; duraklatıldığı için kaydetme bekliyor.';skip=true;return;}
    Object.assign(item,{status:'starting',sha256:result.sha256,width:result.width,height:result.height,bytes:result.bytes,
      mime:result.mime,ext:result.ext,blobUrl:result.blobUrl,verifiedAt:result.verifiedAt,
      requestedFilename:`${tx.meta.settings.folder}/${tx.meta.settings.prefix}_${String(item.seq).padStart(6,'0')}.${result.ext}`});
  });
  if(skip){await release(token);return;}
  const item=db.items.get(id);
  let downloadId;
  try{downloadId=await chrome.downloads.download({url:item.blobUrl,filename:item.requestedFilename,conflictAction:'uniquify',saveAs:false});}
  catch(e){await fail(id,'İndirme başlatılamadı: '+e.message);await release(token);return;}
  // If persistence fails here, leave 'starting' durable; reconcile finds this exact blob URL.
  await mutate(tx=>{const x=tx.edit(id);x.status='active';x.downloadId=downloadId;tx.meta.lastEvent=`Kaydediliyor: ${x.requestedFilename}`;});
  await reconcileDownload(downloadId);
}
async function pump(){
  if(pumping){pumpAgain=true;return;}pumping=true;
  try{for(;;){
    await snapshot();if(!db.meta.enabled)break;
    if(db.meta.nextAllowed>Date.now()){clearTimeout(wakeTimer);wakeTimer=setTimeout(schedulePump,Math.min(30000,db.meta.nextAllowed-Date.now()));await chrome.alarms.create(WAKE,{when:db.meta.nextAllowed});break;}
    const job=await mutate(tx=>{
      finishIfIdle(tx);if(!tx.meta.enabled)return null;
      if(tx.meta.run?.refresh)return null;
      if(activeIds.size>=MAX_ACTIVE)return null;
      if(tx.meta.run?.refreshPending){
        if(!scanLive(tx.meta)&&!activeIds.size)requestRefresh(tx);
        return null;
      }
      let candidate;
      for(const id of waitingByScope.get(tx.meta.run?.scope)||[]){
        const x=tx.get(id);
        if((!tx.meta.run.includeKeys||tx.meta.run.includeKeys.includes(x.key))&&!x.needsRefresh&&
           (tx.meta.run.autoRefresh||!tx.meta.run.freshAfter||x.seenAt>=tx.meta.run.freshAfter)&&
           (!x.waitForId||!C.ACTIVE.includes(tx.get(x.waitForId)?.status))){candidate=x;break;}
      }
      if(!candidate){if(!scanLive(tx.meta)&&!activeIds.size){
        if(tx.meta.run?.autoRefresh)requestRefresh(tx);
        else{tx.meta.enabled=false;tx.meta.lastEvent='Kalan kayıtların bağlantısını yenilemek için yeniden tarayın.';}
      }return null;}
      const receipt=receipts.get(receiptKey(candidate.scope,candidate.key));
      if(receipt){Object.assign(tx.edit(candidate.id),receipt,{status:'duplicate',downloaded:true,error:''});finishIfIdle(tx);return {skip:true};}
      const x=tx.edit(candidate.id);x.status='verifying';x.started=Date.now();x.attempts++;x.token=`${x.generation}-${x.id}-${x.attempts}`;x.error='';x.runId=tx.meta.run.id;delete x.waitForId;
      if(tx.meta.budget!==null)tx.meta.budget--;
      tx.meta.nextAllowed=Date.now()+tx.meta.settings.delay;
      return structuredClone(x);
    });
    if(!job)break;
    if(job.skip)continue;
    void verifyReserved(job).catch(emergency);
  }}finally{pumping=false;if(pumpAgain){pumpAgain=false;schedulePump();}}
}
async function verifyReserved(job){
  verifyingJobs.add(job.id);
  try{
    const result=await offscreen({type:'VERIFY',token:job.token,url:job.url,settings:db.meta.settings});
    if(result.ok)await launchVerified(job.id,result);else{await fail(job.id,result.error,result);await release(job.token);}
  }catch(e){
    if(e.outcome==='storage_wait')await holdForStorage(job,e.message);
    else await fail(job.id,'Doğrulama başarısız: '+e.message);
    await release(job.token);
  }
  finally{verifyingJobs.delete(job.id);schedulePump();}
}
async function reconcileDownload(downloadId){
  await snapshot();const item=db.items.get(activeDownloadIds.get(downloadId));if(!item)return;
  let found;try{found=(await chrome.downloads.search({id:downloadId}))[0];}catch{return;}
  if(!found){await fail(item.id,'Chrome indirme kaydı kayıp. Dosyayı kontrol edin; kuyruk yuvası serbest bırakıldı.',{review:true});await release(item.token);schedulePump();return;}
  if(found.state==='complete'){
    if(found.exists===false||!item.sha256||found.fileSize===0||(found.fileSize>0&&found.fileSize!==item.bytes)){
      await fail(item.id,'Kaydedilen dosya eksik veya doğrulanan boyutla uyuşmuyor. Dosyayı kontrol edin.',{review:true});
    }else {
      let artifact=null;
      try{if(typeof centerCommit==='function')artifact=await centerCommit(item,found.filename);}
      catch(e){
        if(e.outcome==='storage_wait')await holdForStorage(item,e.message,true);
        else await fail(item.id,'Dosya indirildi; merkezi arşiv doğrulanamadı: '+e.message,{review:true});
        await release(item.token);schedulePump();return;
      }
      await mutate(tx=>{const x=tx.edit(item.id);x.status='completed';x.finished=Date.now();x.filename=found.filename||x.requestedFilename;
      if(artifact){x.central=true;x.archivePath=artifact.path;}
      delete x.blobUrl;x.error='';tx.meta.errorStreak=0;tx.meta.lastEvent=`Doğrulandı ve indirildi: ${x.seq} • ${x.width}×${x.height}`;finishIfIdle(tx);});
    }
    await release(item.token);schedulePump();
  }else if(found.state==='interrupted'){
    if(found.error==='FILE_NO_SPACE')await holdForStorage(item,'Chrome indirme diski dolu. Boş alan açtıktan sonra bekleyenleri sürdürebilirsiniz.');
    else await fail(item.id,'Chrome indirme hatası: '+(found.error||'bilinmiyor'));
    await release(item.token);schedulePump();
  }else if(found.paused&&Date.now()-item.started>600000){
    await mutate(tx=>{tx.meta.enabled=false;tx.meta.lastEvent='Chrome bir indirmeyi duraklattı. Chrome İndirilenler ekranını kontrol edin.';});
  }
}
let reconciling=false;
async function reconcileAll(){
  if(reconciling)return;reconciling=true;
  try{await snapshot();
    if(db.meta.scan?.running&&!scanLive(db.meta))await mutate(tx=>{tx.meta.scan.running=false;tx.meta.scan.reason='interrupted';tx.meta.enabled=false;tx.meta.halted=true;tx.meta.lastEvent='Tarama bağlantısı kesildi. Kayıtlar korundu; yeniden tarayarak devam edin.';});
    for(const item of [...activeIds].map(id=>db.items.get(id))){
      if(item.status==='active')await reconcileDownload(item.downloadId);
      else if(item.status==='starting'&&Date.now()-item.started>120000){
        const found=item.blobUrl?(await chrome.downloads.search({url:item.blobUrl})).filter(x=>!x.byExtensionId||x.byExtensionId===chrome.runtime.id):[];
        if(found.length===1){await mutate(tx=>{const x=tx.edit(item.id);x.status='active';x.downloadId=found[0].id;});await reconcileDownload(found[0].id);}
        else {await fail(item.id,'Başlatma sırasında kesinti oldu. Dosyayı kontrol edip kaydı kurtarın.',{review:true});await release(item.token);}
      }else if(item.status==='verifying'&&!verifyingJobs.has(item.id)&&Date.now()-item.started>120000){
        const result=await offscreen({type:'STATUS',token:item.token});
        if(result.ok)await launchVerified(item.id,result);
        else if(!result.pending||Date.now()-item.started>300000){await fail(item.id,'Doğrulama kesildi; dosya indirme başlamadı. Yeniden denenebilir.');await release(item.token);}
      }
    }
    await mutate(tx=>finishIfIdle(tx));schedulePump();
  }finally{reconciling=false;}
}
function requireScan(tx,message,sender){const scan=tx.meta.scan;
  if(!scan?.running||scan.id!==message.scanId||scan.tabId!==sender.tab.id||!scanLive(tx.meta))throw Error('Tarama oturumu sona erdi. Yeniden başlatın.');return scan;}
async function cleanupCandidates(scope,keys,sender){
  if(db.meta.enabled||db.meta.halted||scanLive(db.meta)||activeIds.size||waitingByScope.get(scope)?.size)
    throw Error('İndirmeler tamamlanmadan veya duraklatılmışken Medya temizlenmez.');
  const requested=[...new Set((Array.isArray(keys)?keys:[]).slice(0,180))];
  const central=typeof centerPhysical==='function'?await centerPhysical(requested,scope,sender):[];
  return central.filter(key=>requested.includes(key));
}
async function handle(message,sender){
  await snapshot();const scope=String(message.scope||'').slice(0,200);
  switch(message.type){
    case 'GET_STATE':return {ok:true,state:summary(scope)};
    case 'CLEANUP_CANDIDATES':return {ok:true,keys:await cleanupCandidates(scope,message.keys,sender)};
    case 'SET_SETTINGS':await mutate(tx=>{tx.meta.settings=C.settings(message.settings,tx.meta.settings);});return {ok:true,settings:db.meta.settings};
    case 'BEGIN_SCAN':{
      if(!scope)throw Error('Kütüphane kimliği bulunamadı.');
      const scanId=crypto.randomUUID();
      await mutate(tx=>{
        if(scanLive(tx.meta))throw Error('Başka bir tarama sürüyor. Önce duraklatın.');
        const automatic=Boolean(message.refreshId),run=tx.meta.run;
        if(automatic&&(!tx.meta.enabled||tx.meta.halted||!run?.autoRefresh||run.scope!==scope||run.tabId!==sender.tab.id||run.refresh?.id!==message.refreshId||message.mode!=='download'))throw Error('Otomatik yenileme isteği artık geçerli değil.');
        if(message.mode==='test'&&tx.all().some(x=>C.ACTIVE.includes(x.status)))throw Error('3 dosyalık testten önce etkin indirmelerin bitmesini bekleyin.');
        if(tx.meta.nextAllowed>Date.now()&&message.mode!=='scan')throw Error('Sunucu bekleme süresi sürüyor; biraz sonra yeniden deneyin.');
        if(message.baseline===true&&message.mode!=='scan')throw Error('Başlangıç kütüphanesi yalnız taranabilir.');
        tx.meta.scan={id:scanId,scope,tabId:sender.tab.id,running:true,mode:['test','download'].includes(message.mode)?message.mode:'scan',collectOnly:message.baseline===true,excludeKeys:Array.isArray(message.excludeKeys)?message.excludeKeys:[],automatic,heartbeat:Date.now(),position:0,rounds:0,found:0,reason:''};
        tx.meta.enabled=message.mode==='test'||message.mode==='download';tx.meta.budget=message.mode==='test'?3:null;
        if(automatic){run.refresh=null;run.refreshPending=false;}
        else{tx.meta.run={id:crypto.randomUUID(),scope,tabId:sender.tab.id,started:Date.now(),freshAfter:Date.now(),
          autoRefresh:message.mode==='download'&&!message.managed,
          ...(message.managed&&Array.isArray(message.includeKeys)?{includeKeys:message.includeKeys}:{}),
        };tx.meta.errorStreak=0;}
        tx.meta.halted=false;delete tx.meta.storageWait;
        tx.meta.lastEvent=automatic?'Bağlantılar otomatik yenileniyor; indirilenler tekrar kaydedilmeyecek.':tx.meta.enabled?'Tarama ve doğrulanmış indirme başladı.':'Yalnız tarama başladı; dosya indirilmeyecek.';
      });return {ok:true,scanId};
    }
    case 'ADD_MEDIA':{
      const activeScan=requireScan({meta:db.meta},message,sender);
      if(activeScan.collectOnly)return {ok:true,added:0,refreshed:0,rejected:0};
      const excluded=new Set(activeScan.excludeKeys||[]),included=db.meta.run?.includeKeys;
      const withinSelection=key=>!excluded.has(key)&&(!included||included.includes(key));
      const mediaList=(Array.isArray(message.items)?message.items:[]).slice(0,180).filter(x=>C.goodUrl(x?.url));
      let centralKnown=null;
      if(typeof centerKnown==='function')centralKnown=await centerKnown(mediaList.map(x=>C.identity(x.url)).filter(withinSelection),activeScan.scope);
      const result=await mutate(tx=>{
        const scan=requireScan(tx,message,sender),localKeys=new Map();let added=0,refreshed=0,rejected=0;
        for(const media of (Array.isArray(message.items)?message.items:[]).slice(0,180)){
          if(!C.goodUrl(media?.url)){rejected++;continue;}
          const key=C.identity(media.url),lookup=scan.scope+'|'+key,id=localKeys.get(lookup)||keyIndex.get(lookup);
          if(!withinSelection(key))continue;
          if(id){const old=tx.get(id);if(!old||old.generation!==tx.meta.generation){rejected++;continue;}
            const known=centralKnown?.[key],receipt=receipts.get(receiptKey(scan.scope,key));
            if(known){Object.assign(tx.edit(id),{status:'duplicate',central:true,downloaded:true,sha256:known.sha256,width:known.width,height:known.height,bytes:known.bytes,filename:known.path,error:''});continue;}
            if(receipt){if(!['completed','duplicate'].includes(old.status))Object.assign(tx.edit(id),receipt,{status:'duplicate',downloaded:true,error:''});continue;}
            if(['waiting','failed'].includes(old.status)){
              const x=tx.edit(id);x.url=media.url;x.sourceWidth=Number(media.width)||0;x.seenAt=Date.now();
              x.needsRefresh=false;x.error='';if(x.status==='failed'&&old.needsRefresh)x.status='waiting';refreshed++;
            }continue;}
          if(db.items.size+localKeys.size>=MAX_ITEMS){rejected++;continue;}
          const seq=tx.meta.nextSeq++,newId=String(seq);
          const known=centralKnown?.[key],receipt=receipts.get(receiptKey(scan.scope,key));
          tx.add({id:newId,seq,generation:tx.meta.generation,scope:scan.scope,key,url:media.url,sourceWidth:Number(media.width)||0,
            status:known||receipt?'duplicate':'waiting',attempts:0,seenAt:Date.now(),discovered:Date.now(),needsRefresh:false,
            ...(receipt?{...receipt,downloaded:true}:{}),
            ...(known?{central:true,downloaded:true,sha256:known.sha256,filename:known.path,width:known.width,height:known.height,bytes:known.bytes}: {})});
          localKeys.set(lookup,newId);added++;
        }scan.heartbeat=Date.now();scan.found+=added;return {added,refreshed,rejected};
      });if(db.meta.enabled&&db.meta.scan.mode!=='scan')schedulePump();return {ok:true,...result};
    }
    case 'SCAN_PROGRESS':await mutate(tx=>{const scan=requireScan(tx,message,sender);scan.heartbeat=Date.now();scan.position=Math.max(0,+message.position||0);scan.rounds=Math.max(0,+message.rounds||0);scan.unresolved=Math.max(0,+message.unresolved||0);});return {ok:true};
    case 'END_SCAN':await mutate(tx=>{const scan=requireScan(tx,message,sender);scan.running=false;scan.reason=String(message.reason||'interrupted');scan.heartbeat=Date.now();
      if(!tx.meta.halted)tx.meta.lastEvent=scan.reason==='end-observed'?'Listenin sonu gözlendi; hesabın toplam görsel sayısı ayrıca doğrulanmadı.':scan.reason==='test-limit'?'3 denemelik test tamamlandı. Dosyaların sonuçlarını kontrol edin.':'Tarama tamamlanmadı: '+scan.reason;
      if(!['end-observed','test-limit'].includes(scan.reason)){tx.meta.enabled=false;tx.meta.halted=true;}finishIfIdle(tx);});schedulePump();return {ok:true};
    case 'START':await mutate(tx=>{if(scanLive(tx.meta))throw Error('Tarama sürüyor. Tarama bitince devam edin.');if(!scope)throw Error('Kütüphane kimliği yok.');
      if(tx.meta.nextAllowed>Date.now())throw Error('Hata sonrası bekleme süresi henüz bitmedi.');tx.meta.enabled=true;tx.meta.budget=null;tx.meta.errorStreak=0;
      tx.meta.run={id:crypto.randomUUID(),scope,tabId:sender.tab.id,started:Date.now(),freshAfter:Date.now()-1800000,autoRefresh:true,resumeDownload:true};tx.meta.halted=false;delete tx.meta.storageWait;tx.meta.lastEvent='Bekleyen indirmeler devam ediyor.';
      for(const item of tx.all())if(item.scope===scope&&item.status==='failed'&&item.needsRefresh&&/HTTP (403|404|410)\b/.test(item.error||''))tx.edit(item.id).status='waiting';
      });schedulePump();return {ok:true};
    case 'PAUSE':await mutate(tx=>{tx.meta.enabled=false;tx.meta.halted=true;if(tx.meta.run){tx.meta.run.refresh=null;tx.meta.run.refreshPending=false;}if(tx.meta.scan){tx.meta.scan.running=false;tx.meta.scan.reason='paused';}tx.meta.lastEvent='Duraklatıldı. Başlamış dosyalar tamamlanabilir.';});return {ok:true};
    case 'RETRY_FAILED':{
      const keys=Array.isArray(message.keys)?new Set(message.keys):null;
      let count=0;await mutate(tx=>{tx.meta.enabled=false;tx.meta.halted=true;for(const item of tx.all())if(item.scope===scope&&item.status==='failed'&&(!keys||keys.has(item.key))){
        const x=tx.edit(item.id);if(!x.needsRefresh){x.status='waiting';x.downloadId=null;delete x.blobUrl;x.error='';count++;}}
        tx.meta.lastEvent=`${count} kayıt sıraya alındı. Bağlantısı eskimiş kayıtlar için yeniden tarayın.`;});return {ok:true,retried:count};
    }
    case 'RECOVER_REVIEW':{
      let count=0;await mutate(tx=>{if(tx.meta.enabled||tx.all().some(x=>C.ACTIVE.includes(x.status)))throw Error('Önce duraklatın ve etkin dosyaları bekleyin.');
        for(const item of tx.all())if(item.scope===scope&&item.status==='review'){const x=tx.edit(item.id);x.status='waiting';x.downloadId=null;x.error='';delete x.blobUrl;count++;}
        tx.meta.lastEvent=`${count} kontrol kaydı yeniden sıraya alındı.`;});return {ok:true,recovered:count};
    }
    case 'CHECK_FILES':{
      let missing=0;for(const item of [...db.items.values()])if(item.scope===scope&&item.status==='completed'&&Number.isInteger(item.downloadId)){
        const found=(await chrome.downloads.search({id:item.downloadId}))[0];if(!found||found.exists===false){await mutate(tx=>{const x=tx.edit(item.id);x.error='Eski dosya konumu veya Chrome kaydı bulunamıyor. Başarılı indirme geçmişi korundu; tekrar indirilmeyecek.';});missing++;}}
      return {ok:true,missing};
    }
    case 'RECONCILE':await reconcileAll();return {ok:true};
    case 'GET_REPORT':{
      const keys=Array.isArray(message.keys)?new Set(message.keys):null;
      return {ok:true,items:[...db.items.values()].filter(x=>(!scope||x.scope===scope)&&(!keys||keys.has(x.key))).map(x=>({no:x.seq,status:x.status,width:x.width||'',height:x.height||'',bytes:x.bytes||'',sha256:x.sha256||'',filename:x.filename||x.requestedFilename||'',attempts:x.attempts,error:x.error||'',url:message.includeUrls?x.url:'',...(message.includeKeys?{key:x.key}:{})}))};
    }
    case 'CLEAR_HISTORY':{
      let oldKeys;await mutate(tx=>{if(tx.meta.enabled||scanLive(tx.meta)||tx.all().some(x=>C.ACTIVE.includes(x.status)))throw Error('Önce duraklatın ve etkin indirmelerin bitmesini bekleyin.');oldKeys=tx.all().map(x=>C.ITEM+x.id);tx.reset=true;tx.meta.generation++;tx.meta.scan=null;tx.meta.run=null;tx.meta.lastEvent='Liste temizlendi; kalıcı indirme geçmişi ve diskteki dosyalar korundu.';});
      if(oldKeys.length)await chrome.storage.local.remove(oldKeys);return {ok:true};
    }
    case 'OPEN_FOLDER':await chrome.downloads.showDefaultFolder();return {ok:true};
    default:throw Error('Bilinmeyen işlem.');
  }
}
chrome.runtime.onMessage.addListener((message,sender,respond)=>{
  if(message?.type?.startsWith('CENTER_'))return false;
  if(message?.target==='offscreen'||!message||typeof message.type!=='string')return false;
  const internal=sender.id===chrome.runtime.id;
  let ownPage=false;try{const url=new URL(sender.url||'');ownPage=internal&&['meta.ai','www.meta.ai'].includes(url.hostname)&&url.pathname.replace(/\/$/,'')==='/create';}catch{}
  const popup=internal&&!sender.tab&&String(sender.url||'').startsWith(chrome.runtime.getURL(''));
  if(!ownPage&&!popup){respond({ok:false,error:'Bu işlem yalnız Meta AI kütüphanesinde kullanılabilir.'});return false;}
  if(['BEGIN_SCAN','ADD_MEDIA','SCAN_PROGRESS','END_SCAN','START','CLEANUP_CANDIDATES'].includes(message.type)&&!ownPage){respond({ok:false,error:'Önce Meta AI kütüphane sayfasını açın.'});return false;}
  handle(message,sender).then(respond).catch(e=>respond({ok:false,error:String(e.message||e),outcome:e.outcome}));return true;
});
chrome.downloads.onChanged.addListener(d=>{if(d.state||d.exists)void reconcileDownload(d.id).catch(emergency);});
chrome.downloads.onErased.addListener(id=>void reconcileDownload(id).catch(emergency));
chrome.alarms.onAlarm.addListener(a=>{if(a.name===WAKE)schedulePump();if(a.name===ALARM)void reconcileAll().catch(emergency);});
async function boot(){await chrome.alarms.create(ALARM,{periodInMinutes:1});await reconcileAll();}
chrome.runtime.onInstalled.addListener(()=>void boot().catch(emergency));
chrome.runtime.onStartup.addListener(()=>void boot().catch(emergency));
void boot().catch(emergency);
importScripts('bridge.js');
