'use strict';
// Optional local-center bridge. Standalone library downloads keep their existing flow.
let centerBusy=false,centerTimer,centerLinkCache,lastCenterDiagnostic='';
const centerConnectionReloads=new Map();
const centerEditDownloads=new Map();
const centerChatUrl=value=>typeof value==='string'&&/^https:\/\/(?:www\.)?meta\.ai\/(?:chat|prompt)\/[a-z\d_-]+\/?$/i.test(value);
const centerSleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const centerStorageWait=detail=>Object.assign(Error(detail),{outcome:'storage_wait'});
const centerOrbitSha='3db3fa9c7542d64c46f548429f5bd473d3917e873109449c3b5d9577c7032355';
function centerCheckProductFile(payload,sha,width,height){
  if(payload.single_image===true)return;
  if(sha===centerOrbitSha||!Number.isInteger(width)||!Number.isInteger(height)||Math.max(width,height)<=240)
    throw Error('Sohbetin durum simgesi veya küçük önizlemesi ürün dosyası olarak kaydedilemez.');
}
async function centerLink(){if(centerLinkCache===undefined)centerLinkCache=(await chrome.storage.local.get('meta_center_link')).meta_center_link||null;return centerLinkCache;}
async function centerCall(path,payload={}){
  const link=await centerLink();if(!link)throw Error('Merkez eşleştirmesi yok.');
  const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),25000);
  try{const response=await fetch(link.base+path,{method:'POST',headers:{Authorization:'Bearer '+link.token,'Content-Type':'application/json'},body:JSON.stringify(payload),signal:controller.signal});
    const data=await response.json();if(!response.ok||!data.ok)throw Error(data.error||'Merkez yanıtı geçersiz.');
    if(data.storage_wait)throw centerStorageWait(data.storage_wait);
    return data;
  }finally{clearTimeout(timer);}
}
async function centerNeedSpace(bytes){
  if(!await centerLink())return;
  const result=await centerCall('/bridge/download-space',bytes?{bytes}:{});
  if(result.available!==true)throw centerStorageWait(result.detail||'Disk alanı doğrulanamadı.');
}
async function centerJournal(){return (await chrome.storage.local.get('meta_center_command')).meta_center_command||null;}
async function centerSave(journal){await chrome.storage.local.set({meta_center_command:journal});}
async function centerWakeUnpairedConnection(){
  if(await centerLink())return;
  for(const tab of await chrome.tabs.query({})){
    let url;try{url=new URL(tab.pendingUrl||tab.url||'');}catch{continue;}
    if(url.protocol!=='http:'||url.hostname!=='127.0.0.1'||url.pathname!=='/connect'||!/^#[A-Za-z0-9_-]{16,100}$/.test(url.hash))continue;
    if((centerConnectionReloads.get(tab.id)||0)>=2||await centerLink())continue;
    centerConnectionReloads.set(tab.id,(centerConnectionReloads.get(tab.id)||0)+1);
    await chrome.tabs.reload(tab.id);
  }
}
async function centerCloseOwnedWindows(){const link=await centerLink();if(!link?.managed)return false;for(const window of await chrome.windows.getAll())await chrome.windows.remove(window.id);return true;}
async function centerPair(code,base){
  const parsed=new URL(base||'http://127.0.0.1:8766');
  if(parsed.protocol!=='http:'||parsed.hostname!=='127.0.0.1'||parsed.username||parsed.password)throw Error('Merkez yalnız 127.0.0.1 adresinde olabilir.');
  const fingerprint=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(code))),x=>x.toString(16).padStart(2,'0')).join('');
  const linked=await centerLink();
  if(linked?.base===parsed.origin&&linked.pairFingerprint===fingerprint)return {ok:true,label:linked.label,accountId:linked.accountId};
  const old=await centerJournal();if(old&&old.state!=='acked')throw Error('Bitmemiş bir merkez komutu var; önce onun sonucunu doğrulayın.');
  const response=await fetch(parsed.origin+'/pair',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({code})});
  const result=await response.json();if(!response.ok||!result.ok)throw Error(result.error||'Eşleştirme başarısız.');
  centerLinkCache={base:parsed.origin,token:result.token,accountId:result.account_id,label:result.label,managed:result.managed===true,pairFingerprint:fingerprint};
  await chrome.storage.local.set({meta_center_link:centerLinkCache});
  void centerTick();return {ok:true,label:result.label,accountId:result.account_id};
}
function centerScopeRun(scope,link){
  const match=/^meta\.ai\/create\|center:([^|]+)(?:\|run:([^|]+))?$/.exec(scope);
  if(!match)return undefined;
  if(match[1]!==link.accountId)throw Error('İndirme sırası bağlı hesaba ait değil.');
  return match[2];
}
async function centerKnown(keys,scope){const link=await centerLink();if(!link)return null;return (await centerCall('/bridge/sources',{keys,run_id:centerScopeRun(scope,link)})).known;}
async function centerPhysical(keys,scope,sender){
  const link=await centerLink(),journal=await centerJournal();
  if(!link||journal?.kind!=='cleanup_media'||journal.payload?.scoped_cleanup===true||journal.state!=='started'||journal.tabId!==sender.tab?.id||
     (sender.frameId??0)!==0||scope!==`meta.ai/create|center:${link.accountId}|run:${journal.payload.run_id}`)return [];
  return (await centerCall('/bridge/cleanup-candidates',{keys,command_id:journal.id})).keys;
}
const centerCleanupPending='meta_center_cleanup_receipts';
let centerCleanupWrites=Promise.resolve();
function centerCleanupQueue(change){
  const task=centerCleanupWrites.then(async()=>{
    const saved=(await chrome.storage.local.get(centerCleanupPending))[centerCleanupPending]||[];
    const pending=change(saved);
    await chrome.storage.local.set({[centerCleanupPending]:pending});
  });
  centerCleanupWrites=task.catch(()=>{});return task;
}
function centerRememberCleanup(account,key,data){
  return centerCleanupQueue(saved=>saved.some(r=>r.account===account&&r.command_id===data.command_id&&r.source_key===key)
    ? saved : [...saved,{...data,account}]);
}
async function centerPublishCleanup(record){
  const {command_id,source_key,account}=record;
  const result=await centerCall('/bridge/cleanup-receipt',{command_id,source_key});
  if(result.accepted!==true)throw Error('Medya silme sonucu Merkez tarafından kaydedilmedi.');
  await centerCleanupQueue(saved=>saved.filter(r=>r.account!==account||r.command_id!==command_id||r.source_key!==source_key));
}
async function centerReplayCleanup(){
  const pending=(await chrome.storage.local.get(centerCleanupPending))[centerCleanupPending];
  const record=pending?.find(r=>r.account===centerLinkCache?.accountId);
  if(record)await centerPublishCleanup(record);
}
async function centerScopedCleanup(message,sender){
  const journal=await centerJournal(),link=await centerLink(),key=message.source_key;
  if(!link||!journal||journal.id!==message.id||journal.kind!=='cleanup_media'||journal.state!=='started'||
     journal.payload?.scoped_cleanup!==true||journal.tabId!==sender.tab?.id||
     !/^https:\/\/(?:www\.)?meta\.ai\/create\/?(?:[?#]|$)/.test(sender.url||'')||
     typeof key!=='string'||!Array.isArray(journal.payload.source_keys)||!journal.payload.source_keys.includes(key))
    throw Error('Medya kaydı etkin temizlik komutuna ait değil.');
  const data={command_id:journal.id,source_key:key};
  if(message.type==='CENTER_CLEANUP_FILE'){
    const result=await centerCall('/bridge/cleanup-file',data);
    const current=await centerJournal();
    if(current?.id!==journal.id||current.state!=='started'||current.tabId!==sender.tab?.id)
      throw Error('Temizlik komutu değişti.');
    const allowed=new Set(current.cleanupAuthorized||[]);
    if(result.authorized===true)allowed.add(key);else allowed.delete(key);
    current.cleanupAuthorized=[...allowed];await centerSave(current);
    return {ok:true,authorized:result.authorized===true};
  }
  if(!(journal.cleanupAuthorized||[]).includes(key))throw Error('Medya silme öncesi disk kopyası yetkilendirilmedi.');
  await centerRememberCleanup(link.accountId,key,data);
  journal.cleanupVerified=[...new Set([...(journal.cleanupVerified||[]),key])];
  await centerSave(journal);
  await centerPublishCleanup({...data,account:link.accountId});
  return {ok:true};
}
async function centerHash(item,sha256){const link=await centerLink();if(!link)return null;return (await centerCall('/bridge/hash',{source_key:item.key,sha256,run_id:centerScopeRun(item.scope,link)})).artifact;}
async function centerCommit(item,filename){const link=await centerLink();if(!link)return null;return (await centerCall('/bridge/commit',{source_key:item.key,sha256:item.sha256,filename,run_id:centerScopeRun(item.scope,link)})).artifact;}
async function centerSaveEdit(message,sender){
  const journal=await centerJournal();
  if(!journal||journal.id!==message.id||journal.kind!=='save_edit'||journal.state!=='started'||
     journal.payload.mode!=='background_edit'||journal.tabId!==sender.tab?.id||(sender.frameId??0)!==0||
     !centerChatUrl(journal.payload.chat_url)||(await chrome.tabs.get(journal.tabId)).url!==journal.payload.chat_url)
    throw Error('İndirme, bu ürünün etkin yanıtına ait değil.');
  let request;
  if(message.nativeOnly===true){
    if(!centerNativeOnlyTarget(journal.payload)||journal.nativeEdit&&!journal.nativeEdit.nativeOnly||
       (sender.url&&sender.url!==journal.payload.chat_url)||['url','data','sha256','filename'].some(k=>k in message)||
       ['run_id','reference_id','target_message_id','chat_url','output_key'].some(k=>message[k]!==journal.payload[k]))
      throw Error('Önizlemesiz kartın özgün ürün, sohbet veya mesaj kaydı eşleşmedi.');
    request={type:'NATIVE_ONLY'};
  }else if(journal.nativeEdit?.nativeOnly){
    throw Error('Bu komut yalnız kayıtlı sohbet düğmesiyle doğrulanabilir.');
  }else if(message.data!==undefined){
    if(message.output_key!==journal.payload.output_key||!message.output_key||typeof message.data!=='string'||
       !message.data.length||message.data.length>4*Math.ceil(32*1024*1024/3)||!/^[a-f\d]{64}$/.test(message.sha256||''))
      throw Error('Dosya bu sohbet yanıtıyla eşleşmedi veya boyutu geçersiz.');
    request={type:'VERIFY_CHAT_FILE',data:message.data};
  }else{
    if(!MetaCore.goodChatUrl(message.url)||MetaCore.identity(message.url)!==journal.payload.output_key)
      throw Error('İndirme adresi ürünün yanıtına ait değil.');
    request={type:'VERIFY_CHAT_URL',url:message.url};
  }
  if(!centerEditDownloads.has(journal.id)){
    const operation=centerWriteEdit(journal,request,message).finally(()=>centerEditDownloads.delete(journal.id));
    centerEditDownloads.set(journal.id,operation);
  }
  return centerEditDownloads.get(journal.id);
}
const centerEscapeRegex=text=>text.replace(/[.*+?^${}()|[\]\\]/g,'\\$&');
function centerNativeNamePattern(filename){
  if(typeof filename!=='string'||filename.length>200||/[\\/:*?"<>|\x00-\x1f]/.test(filename))return '';
  const parts=/^(.+)\.(jpe?g|png|webp|avif|gif)$/i.exec(filename);
  return parts?'(^|[\\\\/])'+centerEscapeRegex(parts[1])+'( \\([0-9]+\\))?\\.'+centerEscapeRegex(parts[2])+'$':'';
}
async function centerEditCommand(journal,recover=false){
  const current=await centerJournal();
  if(current?.id!==journal.id||current.state!=='started'||current.tabId!==journal.tabId||
     current.kind!=='save_edit'||current.payload.run_id!==journal.payload.run_id||
     current.payload.mode!=='background_edit'||current.payload.chat_url!==journal.payload.chat_url||
     current.payload.output_key!==journal.payload.output_key||current.payload.reference_id!==journal.payload.reference_id||
     current.payload.target_message_id!==journal.payload.target_message_id||
     !recover&&(await chrome.tabs.get(journal.tabId)).url!==journal.payload.chat_url)
    throw Error('İndirme komutu veya ürün sohbeti değişti.');
  return current;
}
function centerNativeOnlyTarget(p){
  if(p?.mode!=='background_edit'||p.single_image||!p.run_id||!p.text?.trim()||!centerChatUrl(p.chat_url)||
     !/^[a-f0-9]{64}$/.test(p.reference_id)||typeof p.output_key!=='string'||!p.output_key.trim()||p.output_key.length>6000)return '';
  const chatId=new URL(p.chat_url).pathname.split('/').filter(Boolean).at(-1);
  return new RegExp('^'+centerEscapeRegex(chatId)+'_([0-9]{1,30})_user$').exec(p.target_message_id)?.[1]||'';
}
async function centerNativeOnly(journal,allowClick){
  const current=await centerEditCommand(journal,!allowClick),p=current.payload;
  const numeric=centerNativeOnlyTarget(p),account=(await centerLink())?.accountId;
  const fields=['run_id','reference_id','target_message_id','chat_url','output_key'];
  if(!numeric||!account)throw Error('Önizlemesiz kartın özgün hedefi doğrulanamadı.');
  let ticket=current.nativeEdit;
  if(!ticket){
    if(!allowClick)throw Error('Kayıtlı sohbet tıklaması bulunamadı.');
    await centerNeedSpace();
    const bound=Object.fromEntries(fields.map(k=>[k,p[k]]));
    ticket={nativeOnly:true,account,started:Date.now(),...bound};
    current.nativeEdit=ticket;
    await centerSave(current);
    let ack;
    try{
      ack=await chrome.tabs.sendMessage(current.tabId,{type:'CENTER_CLICK_EDIT_DOWNLOAD',id:current.id,nativeOnly:true,...bound},{frameId:0});
    }catch{/* A lost click acknowledgement can only be recovered from browser history. */}
    if(ack?.clicked===false){
      const active=await centerEditCommand(journal);
      active.nativeEdit={...ticket,unavailable:true};await centerSave(active);
      throw Error('Özgün sohbet kartında güvenilir İndir düğmesi bulunamadı.');
    }
  }
  if(!ticket.nativeOnly||ticket.unavailable||!Number.isSafeInteger(ticket.started)||ticket.started<=0||
     ticket.started>Date.now()+1000||ticket.account!==account||fields.some(k=>ticket[k]!==p[k]))
    throw Error('Kayıtlı sohbet tıklaması bu ürüne ait değil.');
  // Consult the complete start window. A second native download from the same
  // conversation must remain ambiguous even when the first finished earlier.
  const latestStart=ticket.started+18000;
  if(Date.now()<=latestStart)await centerSleep(latestStart-Date.now()+50);
  let native;
  for(;;){
    await centerEditCommand(journal,!allowClick);
    const proof=await centerCall('/bridge/chat-button-file',{command_id:journal.id,run_id:p.run_id,
      output_key:p.output_key,target_message_id:p.target_message_id,reference_id:p.reference_id,native_only:true,started:ticket.started});
    if(proof.pending!==true){native=proof.native;break;}
    if(Date.now()>=ticket.started+120000)throw Error('Sohbet indirimi için tekil Chrome kaydı zamanında bulunamadı.');
    await centerSleep(700);
  }
  const origin=new URL(p.chat_url).origin;
  const uuid='[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}';
  const name=new RegExp('^img-u'+numeric+'-[^\\\\/]+\\.(?:jpe?g|webp|png|avif)$','i');
  if(!native||native.chat_url!==p.chat_url||!Number.isInteger(native.download_id)||native.download_id<0||
     !new RegExp('^blob:'+centerEscapeRegex(origin)+'/'+uuid+'$','i').test(native.blob_url)||
     typeof native.filename!=='string'||!name.test(native.filename.split(/[\\\\/]/).at(-1))||
     !Number.isSafeInteger(native.bytes)||native.bytes<=0||!/^[a-f0-9]{64}$/.test(native.sha256)||
     (p.cell_jobs!==1&&native.sha256===p.reference_id)||Math.min(native.width,native.height)<=240)
    throw Error('Dosya, doğrulanmış sohbet tıklamasının hedef ürünüyle eşleşmedi.');
  centerCheckProductFile(p,native.sha256,native.width,native.height);
  const entries=await chrome.downloads.search({id:native.download_id});
  const row=entries.length===1?entries[0]:null,at=Date.parse(row?.startTime);
  if(!row||row.id!==native.download_id||row.state!=='complete'||row.exists===false||row.byExtensionId||
     (Number.isInteger(row.tabId)&&row.tabId>=0&&row.tabId!==journal.tabId)||
     !Number.isFinite(at)||at<ticket.started||at>latestStart||row.url!==native.blob_url||(row.finalUrl&&row.finalUrl!==row.url)||
     row.filename!==native.filename||row.bytesReceived!==native.bytes||(row.totalBytes>0&&row.totalBytes!==native.bytes)||
     (row.fileSize>0&&row.fileSize!==native.bytes)||(row.referrer&&![p.chat_url,origin+'/'].includes(row.referrer)))
    throw Error('Chrome indirme kimliği, dosyası, zamanı veya byte sayısı eşleşmedi.');
  return centerCommitEditFile(journal,row,native.sha256,'chat_button',
    {native_history_verified:true,download_id:row.id,click_ms:ticket.started,download_bytes:native.bytes},!allowClick);
}
async function centerFindNativeEdit(journal,asset,receipt,recover=false){
  const {chat_url:chat,output_key:key}=journal.payload;
  const source=new URL(asset),origin=new URL(chat).origin;
  const assetPattern='^'+centerEscapeRegex(source.origin+source.pathname)+'([?#]|$)';
  const blobPattern='^blob:'+centerEscapeRegex(origin)+'/[a-zA-Z0-9-]+$';
  const namePattern=centerNativeNamePattern(receipt.filename);
  const start=receipt.started,latestStart=start+18000;
  const bounds={startedAfter:new Date(start-1).toISOString(),startedBefore:new Date(latestStart+1).toISOString(),limit:0};
  const queries=[{urlRegex:assetPattern},{finalUrlRegex:assetPattern},{urlRegex:blobPattern}];
  for(;;){
    const groups=await Promise.all(queries.map(filter=>chrome.downloads.search({...bounds,...filter})));
    const candidates=new Map(),otherBlobs=new Map();
    for(const item of groups.flat()){
      const at=Date.parse(item.startTime);
      if(!Number.isInteger(item.id)||!Number.isFinite(at)||at<start||at>latestStart||
         item.byExtensionId||(Number.isInteger(item.tabId)&&item.tabId>=0&&item.tabId!==journal.tabId))continue;
      if(item.referrer){
        let ref;try{ref=new URL(item.referrer);}catch{continue;}
        if(ref.origin!==origin||(ref.pathname!=='/'&&ref.pathname!==new URL(chat).pathname))continue;
      }
      const direct=[item.url,item.finalUrl].some(url=>MetaCore.goodChatUrl(url)&&MetaCore.identity(url)===key);
      const fromChatOrigin=new RegExp(blobPattern).test(item.url)&&(!item.finalUrl||item.finalUrl===item.url);
      const blob=fromChatOrigin&&namePattern&&new RegExp(namePattern).test(item.filename||'');
      const smallPreview=journal.payload.single_image!==true&&Math.max(receipt.width||0,receipt.height||0)<=240;
      if(direct||blob&&!smallPreview)candidates.set(item.id,item);
      else if(fromChatOrigin&&item.state==='complete'&&item.exists!==false&&item.filename)otherBlobs.set(item.id,item);
    }
    if(candidates.size>1)throw Error('Sohbet düğmesi birden fazla indirmeyle eşleşti. Dosya seçilmedi.');
    const [item]=candidates.values();
    if(!item&&otherBlobs.size){
      // Some chat cards display WebP but the button exports a higher-resolution JPEG.
      // Browser-owned History supplies the originating tab URL absent in DownloadItem.
      await centerEditCommand(journal,recover);
      const {native,pending}=await centerCall('/bridge/chat-button-file',{command_id:journal.id,run_id:journal.payload.run_id,
        output_key:key,started:start});
      if(pending===true&&Date.now()<start+30000){await centerSleep(700);continue;}
      const row=otherBlobs.get(native?.download_id);
      if(!row||native.chat_url!==chat||native.blob_url!==row.url||native.filename!==row.filename||
         !/^[a-f0-9]{64}$/.test(native.sha256)||(journal.payload.cell_jobs!==1&&native.sha256===journal.payload.reference_id))
        throw Error('Chrome indirme kaydı doğrulanmış ürün sohbetiyle eşleşmedi.');
      return {...row,nativeSha:native.sha256,width:native.width,height:native.height};
    }
    if(item?.state==='complete'){
      if(!item.filename||item.exists===false)throw Error('Sohbetten indirilen dosya bulunamadı.');
      return item;
    }
    if(item?.state==='interrupted')throw Error('Sohbetteki İndir düğmesinin indirmesi kesildi.');
    if(Date.now()>(item?start+120000:latestStart))throw Error('Sohbetteki İndir düğmesinin dosyası kesin olarak eşleştirilemedi.');
    await centerSleep(350);
  }
}
async function centerNativeEdit(journal,message,verified){
  const {sha256,width,height}=verified;
  const current=await centerEditCommand(journal);
  const account=(await centerLink())?.accountId;
  if(!account)throw Error('Ürün indirmesi eşleştirilmiş bir hesap gerektirir.');
  let receipt=current.nativeEdit;
  if(receipt&&(receipt.account!==account||receipt.sha256!==sha256))throw Error('Sohbet indirmesinin hesap veya dosya kaydı değişti.');
  if(receipt?.unavailable)return null;
  if(!receipt){
    await centerNeedSpace(verified.bytes);
    // Persist before clicking. A lost response or restarted worker can reconcile
    // the exact download window without clicking the same control a second time.
    receipt={account,sha256,width,height,filename:centerNativeNamePattern(message.filename)?message.filename:'',started:Date.now()};
    current.nativeEdit=receipt;await centerSave(current);
    let ack;
    try{ack=await chrome.tabs.sendMessage(journal.tabId,{type:'CENTER_CLICK_EDIT_DOWNLOAD',id:journal.id,
      run_id:journal.payload.run_id,chat_url:journal.payload.chat_url,output_key:journal.payload.output_key,url:message.url},{frameId:0});}
    catch{/* Delivery can fail after the click. Reconcile before attempting any other download. */}
    if(ack?.clicked===false){
      const active=await centerEditCommand(journal);active.nativeEdit={...receipt,unavailable:true};await centerSave(active);
      return null;
    }
  }
  return centerFindNativeEdit(journal,message.url,receipt);
}
async function centerCommitEditFile(journal,item,sha256,method,proof,recover=false){
  if(!Number.isInteger(item.id)||!item.filename||item.exists===false)throw Error('İndirilen dosya bulunamadı.');
  const current=await centerEditCommand(journal,recover),run=current.payload.run_id;
  if(current.nativeEdit&&current.nativeEdit.account!==(await centerLink())?.accountId)
    throw Error('İndirme sırasında hesap değişti.');
  const source_key=current.payload.single_image===true?current.payload.output_key:'edit:'+run;
  if(!current.pendingArchive){
    current.pendingArchive={id:item.id,filename:item.filename,sha256,method,proof};
    await centerSave(current);
  }
  try{
    const {artifact}=await centerCall('/bridge/commit',{command_id:current.id,run_id:run,source_key,sha256,filename:item.filename});
    if(artifact?.sha256!==sha256)throw Error('Merkez dosya doğrulaması başarısız.');
  }catch(error){
    if(error.outcome!=='storage_wait'){
      const latest=await centerEditCommand(journal,recover);delete latest.pendingArchive;await centerSave(latest);
    }
    throw error;
  }
  const latest=await centerEditCommand(journal,recover);
  delete latest.pendingArchive;
  latest.savedEdit={sha256,output_key:latest.payload.output_key,...(proof?{proof}:{})};await centerSave(latest);
  return {ok:true,sha256,method};
}
async function centerResumeArchive(journal){
  const saved=journal.pendingArchive;
  const [item]=await chrome.downloads.search({id:saved.id});
  if(item?.state!=='complete'||item.filename!==saved.filename)throw Error('Arşiv bekleyen indirme dosyası bulunamadı.');
  return centerCommitEditFile(journal,item,saved.sha256,saved.method,saved.proof,true);
}
async function centerResumeNative(journal){
  const receipt=journal.nativeEdit;
  if(receipt?.nativeOnly)return centerNativeOnly(journal,false);
  const asset='https://'+journal.payload.output_key;
  if(!receipt||receipt.unavailable||!MetaCore.goodChatUrl(asset)||MetaCore.identity(asset)!==journal.payload.output_key||
     receipt.account!==(await centerLink())?.accountId||!/^[a-f\d]{64}$/.test(receipt.sha256))throw Error('Sohbet indirme kaydı doğrulanamadı.');
  const item=await centerFindNativeEdit(journal,asset,receipt,true);
  centerCheckProductFile(journal.payload,item.nativeSha||receipt.sha256,item.width??receipt.width,item.height??receipt.height);
  return centerCommitEditFile(journal,item,item.nativeSha||receipt.sha256,'chat_button',undefined,true);
}
async function centerWriteEdit(journal,request,message){
  if(journal.pendingArchive)return centerResumeArchive(journal);
  if(journal.nativeEdit&&!journal.nativeEdit.unavailable)return centerResumeNative(journal);
  if(request.type==='NATIVE_ONLY')return centerNativeOnly(journal,true);
  const token='edit-'+journal.id,run=journal.payload.run_id;
  try{
    const result=await offscreen({...request,token,settings:MetaCore.DEFAULTS});
    if(!result.ok)throw Error(result.error||'Yanıt görseli doğrulanamadı.');
    if(message.sha256&&result.sha256!==message.sha256)throw Error('Sohbetteki görsel baytları indirme sırasında değişti.');
    // Cell jobs compare every verified reply, including a returned original, before retrying.
    if(journal.payload.cell_jobs!==1&&result.sha256===journal.payload.reference_id)throw Error('Meta kaynak fotoğrafın aynısını döndürdü.');
    if(result.sha256===centerOrbitSha)throw Error('Meta AI durum simgesi ürün görseli değil.');
    const native=request.type==='VERIFY_CHAT_URL'&&(message.native===true||journal.nativeEdit)
      ?await centerNativeEdit(journal,message,result):null;
    centerCheckProductFile(journal.payload,native?.nativeSha||result.sha256,native?.width??result.width,native?.height??result.height);
    const method=native?'chat_button':'chat_file';
    const filename=journal.payload.single_image===true
      ?'MetaAI_Akislar/'+MetaCore.safePart(journal.payload.archive_folder,'Akışsız',100)+'/'+run+'-'+journal.payload.image_sequence+'.'+result.ext
      :'MetaAI_Urun_Arka_Plani/'+run+'.'+result.ext;
    if(!native)await centerNeedSpace(result.bytes);
    const id=native?.id??await chrome.downloads.download({url:result.blobUrl,filename,conflictAction:'uniquify',saveAs:false});
    const deadline=Date.now()+120000;
    while(Date.now()<deadline){
      const item=native||(await chrome.downloads.search({id}))[0];
      if(item?.state==='interrupted'){
        if(item.error==='FILE_NO_SPACE')throw centerStorageWait('Chrome indirme diski dolu. Boş alan açıldığında indirme sürer.');
        throw Error('Görselin indirmesi kesildi.');
      }
      if(item?.state==='complete')return await centerCommitEditFile(journal,item,item.nativeSha||result.sha256,method);
      await centerSleep(350);
    }
    throw Error('İndirme zamanında doğrulanamadı.');
  }finally{await release(token);}
}
async function centerFinish(id,result){
  const journal=await centerJournal();if(!journal||journal.id!==id)return;
  if(journal.state==='done'||journal.state==='acked')return;
  if(result.outcome==='storage_wait'&&journal.pendingArchive){
    journal.pendingArchive.nextAttempt=Date.now()+15000;await centerSave(journal);
    await centerCall('/bridge/heartbeat',{command_id:id,storage_wait:result.detail});
    return;
  }
  if(journal.savedEdit?.proof&&result.outcome==='ok'&&result.sha256===journal.savedEdit.sha256&&
     result.output_key===journal.savedEdit.output_key)result={...result,...journal.savedEdit.proof};
  if(journal.kind==='cleanup_media'&&journal.payload.scoped_cleanup===true){
    const source_keys=journal.payload.source_keys||[];
    const removed_keys=(journal.cleanupVerified||[]).filter(key=>source_keys.includes(key));
    const cleanup_complete=result.outcome==='ok'&&source_keys.length>0&&removed_keys.length===source_keys.length;
    result={...result,outcome:cleanup_complete?'ok':'error',source_keys,removed_keys,absent_keys:[],cleanup_complete};
  }
  journal.state='done';journal.result=result;await centerSave(journal);void centerTick();
}
function centerFinishedChatUrl(journal){
  const {payload:p,result:r,kind}=journal;
  if(!p?.run_id||!r||p.mode!=='background_edit')return '';
  if(kind==='save_edit'&&p.output_key&&p.target_message_id&&centerChatUrl(p.chat_url)){
    if(r.outcome==='ok'&&journal.savedEdit?.output_key===p.output_key&&journal.savedEdit.sha256===r.sha256&&
       r.output_key===p.output_key&&/^[a-f\d]{64}$/.test(r.sha256||''))return p.chat_url;
    // The prior reply was fully observed and is durably addressable. A native
    // transfer without a verified receipt can still be pending in this tab.
    if(r.outcome==='error'&&(!journal.nativeEdit||journal.nativeEdit.unavailable))return p.chat_url;
  }
  const review=journal.reviewChat;
  if(['send_edit','observe_edit'].includes(kind)&&['error','uncertain','quota'].includes(r.outcome)&&
     !p.single_image&&r.message_confirmed===true&&!r.before_send&&r.target_message_id&&centerChatUrl(r.chat_url)&&
     review?.command_id===journal.id&&review.run_id===p.run_id&&review.chat_url===r.chat_url&&
     review.target_message_id===r.target_message_id&&(!p.target_message_id||p.target_message_id===r.target_message_id)&&
     (kind==='send_edit'||r.chat_url===p.chat_url))return r.chat_url;
  return '';
}
async function centerOwnChat(tab,journal){
  if(!chrome.storage.session||!journal.payload.run_id)return;
  await chrome.storage.session.set({meta_center_owned_chat:{id:tab.id,windowId:tab.windowId,
    run:journal.payload.run_id,sequence:journal.payload.image_sequence??null}});
}
async function centerCloseFinishedChat(journal){
  const url=centerFinishedChatUrl(journal);
  if(!url||journal.state!=='acked'||!chrome.storage.session)return;
  const owner=(await chrome.storage.session.get('meta_center_owned_chat')).meta_center_owned_chat;
  if(!owner||owner.id!==journal.tabId||owner.run!==journal.payload.run_id||
     owner.sequence!==(journal.payload.image_sequence??null)||!Number.isInteger(owner.windowId))return;
  const matches=async()=>{
    const live=await centerJournal(),current=(await chrome.storage.session.get('meta_center_owned_chat')).meta_center_owned_chat;
    if(live?.id!==journal.id||live.state!=='acked'||current?.id!==owner.id||current.run!==owner.run||
       current.sequence!==owner.sequence||current.windowId!==owner.windowId)return false;
    if(journal.reviewChat){
      if((live.nativeEdit&&!live.nativeEdit.unavailable)||centerEditDownloads.size||!chrome.downloads?.search)return false;
      const transfers=await chrome.downloads.search({state:'in_progress',limit:1}).catch(()=>null);
      if(!transfers||transfers.length)return false;
    }
    const tab=await chrome.tabs.get(owner.id).catch(()=>null);
    return tab?.windowId===owner.windowId&&!tab.pendingUrl&&tab.url===url&&!tab.pinned;
  };
  if(await matches()){
    // Keep the extension worker's profile alive when its work tab is the last
    // one in Chrome. Reuse every existing tab as-is, including user tabs.
    if(!(await chrome.tabs.query({})).some(tab=>tab.id!==owner.id)){
      const keep=await chrome.tabs.create({windowId:owner.windowId,url:chrome.runtime.getURL('popup.html'),active:false});
      if(!Number.isInteger(keep?.id)||keep.id===owner.id)throw Error('Profil için yönetim sekmesi açılamadı.');
    }
    if(!await matches())return;
    await chrome.tabs.remove(owner.id);
  }else return;
  const current=(await chrome.storage.session.get('meta_center_owned_chat')).meta_center_owned_chat;
  if(current?.id===owner.id&&current.run===owner.run&&current.sequence===owner.sequence)
    await chrome.storage.session.set({meta_center_owned_chat:null});
}
async function centerTab(journal){
  if(['observe_edit','save_edit'].includes(journal.kind)&&
     (journal.payload.mode!=='background_edit'||!centerChatUrl(journal.payload.chat_url)))
    throw Error('İndirilecek ürünün doğrulanmış sohbet adresi gerekli.');
  const stored=(await chrome.storage.local.get('meta_center_tabs')).meta_center_tabs||{};
  const archive=['archive','cleanup_media'].includes(journal.kind);
  const check=journal.kind==='check_session'&&journal.payload.quota_check===true;
  const slot=check?'account':(archive?'archive':(journal.payload.mode==='background_edit'?'edit':'chat'));
  const storedId=stored[slot]||(slot==='edit'?stored['edit:'+journal.payload.run_id]:null);
  let tab;
  try{if(storedId)tab=await chrome.tabs.get(storedId);}catch{}
  if(['observe_edit','save_edit'].includes(journal.kind)&&tab?.url!==journal.payload.chat_url)tab=null;
  // Chrome can reuse tab ids after a restart. A saved id alone never proves
  // this is still our Meta conversation (it may now be chrome://extensions).
  if(tab){const allowed=/^https:\/\/(?:www\.)?meta\.ai\//.test(tab.url||'')||(journal.kind==='signup'&&/^https:\/\/auth\.meta\.com\//.test(tab.url||''));if(!allowed)tab=null;}
  const url=archive?'https://www.meta.ai/create':journal.kind==='open_chat'?'https://www.meta.ai/':(journal.payload.chat_url||'https://www.meta.ai/');
  if(!/^https:\/\/(?:www\.)?meta\.ai\//.test(url))throw Error('Sohbet adresi izinli değil.');
  if(!tab||journal.kind==='open_chat'){
    journal.navigationAt=Date.now();tab=await chrome.tabs.create({url,active:!check});stored[slot]=tab.id;
    if(slot==='edit')for(const key of Object.keys(stored))if(key.startsWith('edit:'))delete stored[key];
    await chrome.storage.local.set({meta_center_tabs:stored});
    if(journal.kind==='open_chat'||slot==='edit')await centerOwnChat(tab,journal);
  }
  else if(archive){journal.navigationAt=Date.now();if(!tab.url?.match(/^https:\/\/(?:www\.)?meta\.ai\/create\/?(?:[?#]|$)/))await chrome.tabs.update(tab.id,{url,active:true});else{await chrome.tabs.update(tab.id,{active:true});await chrome.tabs.reload(tab.id);}}
  else if(check){
    journal.navigationAt=Date.now();
    if(tab.url!==url)await chrome.tabs.update(tab.id,{url});
    else await chrome.tabs.reload(tab.id);
  }
  else if(!archive&&journal.kind!=='signup'&&journal.payload.chat_url&&tab.url!==url){journal.navigationAt=Date.now();await chrome.tabs.update(tab.id,{url,active:true});}
  else if(journal.kind==='signup'&&journal.recoverReload){delete journal.recoverReload;await chrome.tabs.update(tab.id,{active:true});}
  else await chrome.tabs.update(tab.id,{active:true});
  return tab.id;
}
async function centerRestoreReceiver(journal,tabId){
  if(!['archive','cleanup_media'].includes(journal.kind)){
    // Forms and unsent attachments belong to the current document. Restore our
    // receiver without discarding them. Started prompt commands are never replayed.
    journal.navigationAt=0;await centerSave(journal);
    const files=journal.payload.mode==='background_edit'?['common.js','gallery.js','production.js']:['common.js','production.js'];
    await chrome.scripting.executeScript({target:{tabId},files,world:'ISOLATED'});
  }else{journal.navigationAt=Date.now();await centerSave(journal);await chrome.tabs.reload(tabId);}
}
async function centerDispatch(journal){
  if(journal.payload?.mode==='background_edit'&&!['open_chat','upload_reference','send_edit','observe_edit','save_edit'].includes(journal.kind)
     &&!(journal.kind==='cleanup_media'&&journal.payload.scoped_cleanup===true))
    throw Error('Ürün arka planı yalnız ürünün kendi sohbetini kullanır.');
  if(journal.kind==='close_profile'){await centerFinish(journal.id,{outcome:'ok',managed_profile:Boolean(centerLinkCache?.managed)});return;}
  if(journal.kind==='archive'){
    const name=journal.payload.archive_folder||MetaCore.safePart(journal.payload.flow_name,'Akışsız',100);
    if(/[\\/:*?"<>|\x00-\x1f]/.test(name)||name==='.'||name==='..')throw Error('Akış klasörü geçersiz.');
    await mutate(tx=>{tx.meta.settings={...tx.meta.settings,folder:`MetaAI_Akislar/${name}`};});
  }
  const command={id:journal.id,kind:journal.kind,payload:journal.payload};
  if(journal.recoverSend){
    command.kind=journal.kind==='send_edit'?'observe_edit':'observe_prompt';
    command.payload={...journal.payload,...journal.sentMessage};
  }
  const navigation=journal.recoverSend?{...journal,...command}:journal;
  const tabId=await centerTab(navigation);journal.tabId=tabId;journal.navigationAt=navigation.navigationAt;await centerSave(journal);
  // Receiving a command is distinct from starting its UI side effect. Missing content
  // scripts can safely be retried before the content script durably marks it started.
  const attempts=journal.kind==='signup'?180:120;
  let reinjected=false;
  for(let attempt=0;attempt<attempts;attempt++){
    try{
      const tab=await chrome.tabs.get(tabId);
      if(tab.status!=='complete'||(['archive','cleanup_media'].includes(journal.kind)&&!/^https:\/\/(?:www\.)?meta\.ai\/create\/?(?:[?#]|$)/.test(tab.url||''))){await centerSleep(500);continue;}
      const result=await chrome.tabs.sendMessage(tabId,{type:'CENTER_EXECUTE',notBefore:journal.navigationAt||0,command});
      if(result?.accepted)return;
      if(!reinjected&&attempt>=3){const current=await centerJournal();if(current?.id===journal.id&&current.state!=='received')return;reinjected=true;await centerRestoreReceiver(journal,tabId);}
    }catch{
      const current=await centerJournal();
      if(current?.id===journal.id&&current.state!=='received')return;
      if(!reinjected&&attempt>=3){
        reinjected=true;await centerRestoreReceiver(journal,tabId);
      }
    }
    await centerSleep(500);
  }
  await centerFinish(journal.id,{outcome:'error',before_send:true,detail:'Sayfa veya eklenti '+(attempts/2)+' saniyede hazır olmadı.'});
}
const centerWorkerVersion='2.2.27';
const centerProtocolVersion=1;
let centerNextPackageCheck=0,centerNewPackage='';
function centerPackageVersion(version){
  if(typeof version!=='string'||!/^(?:0|[1-9]\d{0,4})(?:\.(?:0|[1-9]\d{0,4})){0,3}$/.test(version))return null;
  const parts=version.split('.').map(Number);
  if(parts.every(n=>n===0)||parts.some(n=>n>65535))return null;
  while(parts.length<4)parts.push(0);
  return parts;
}
async function centerIdleForReload(journal){
  const revision=chain,queue=await snapshot();
  const transfers=await chrome.downloads.search({state:'in_progress',limit:1});
  const current=await centerJournal();
  return current?.id===journal?.id&&(!current||(current.state==='acked'&&!current.closeFinishedChat))&&
    Array.isArray(transfers)&&!transfers.length&&revision===chain&&!queue.meta.enabled&&!queue.meta.scan?.running&&
    !queue.meta.run?.refresh&&!queue.meta.run?.refreshPending&&!pumping&&!activeIds.size&&!verifyingJobs.size&&!centerEditDownloads.size;
}
async function centerCheckPackage(journal){
  const rt=chrome.runtime;
  if(!rt?.id||!rt.getManifest||!rt.getURL||!rt.reload||!chrome.downloads?.search||typeof snapshot!=='function'||
     typeof activeIds==='undefined'||typeof verifyingJobs==='undefined'||typeof pumping==='undefined'||typeof chain==='undefined')return false;
  if(journal&&(journal.state!=='acked'||journal.closeFinishedChat))return false;
  // These successful commands can own an unsent attachment in the live document.
  if(journal?.result?.outcome==='ok'&&['open_chat','upload_reference'].includes(journal.kind))return false;
  try{
    const installed=rt.getManifest().version;
    if(Date.now()>=centerNextPackageCheck){
      centerNextPackageCheck=Date.now()+60000;
      const url=rt.getURL('manifest.json');
      if(url!=='chrome-extension://'+rt.id+'/manifest.json')return false;
      const response=await fetch(url,{cache:'no-store',redirect:'error',credentials:'omit'});
      if(!response.ok)return Boolean(centerNewPackage);
      const version=(await response.json()).version,disk=centerPackageVersion(version);
      const metadata=centerPackageVersion(installed),worker=centerPackageVersion(centerWorkerVersion);
      if(!disk||!metadata||!worker)return Boolean(centerNewPackage);
      const compare=current=>{
        const first=disk.findIndex((n,i)=>n!==current[i]);
        return first===-1?0:disk[first]-current[first];
      };
      const runtimeGap=compare(metadata),workerGap=compare(worker);
      centerNewPackage=runtimeGap>=0&&workerGap>=0&&(runtimeGap>0||workerGap>0)?version:'';
    }
    if(!centerNewPackage)return false;
    const key='meta_center_package_reload';
    // Persist the target across worker restarts, even if the runtime metadata updates first.
    const previous=(await chrome.storage.local.get(key))[key];
    if(previous?.target===centerNewPackage)return true;
    if(!await centerIdleForReload(journal))return true;
    await chrome.storage.local.set({[key]:{target:centerNewPackage,worker:centerWorkerVersion,manifest:installed}});
    let reloading=false;
    try{
      if(await centerIdleForReload(journal)){reloading=true;rt.reload();}
    }finally{
      if(!reloading)await chrome.storage.local.set({[key]:previous||null});
    }
    return true;
  }catch{return Boolean(centerNewPackage);}
}
async function centerTick(){
  if(centerBusy)return;centerBusy=true;
  let linked=false;
  try{
    linked=Boolean(await centerLink());
    let journal=await centerJournal(),freshReview=false;
    if(!linked){await centerCheckPackage(journal);return;}
    if(journal?.state!=='started')await centerReplayCleanup().catch(()=>{});
    if(journal?.state==='done'){
      const ack=await centerCall('/bridge/result',{command_id:journal.id,result:journal.result});
      journal.reviewChat=ack.accepted===true?(ack.review_chat||null):null;
      freshReview=Boolean(journal.reviewChat);
      journal.state='acked';journal.closeFinishedChat=ack.accepted===true&&Boolean(centerFinishedChatUrl(journal));await centerSave(journal);
      if(journal.kind==='close_profile'&&centerLinkCache?.managed){await centerCloseOwnedWindows();return;}
    }
    if(journal?.state==='acked'&&journal.closeFinishedChat){
      if(journal.reviewChat&&!freshReview){
        // A worker restart can outlive the review state, for example after a manual observation.
        const ack=await centerCall('/bridge/result',{command_id:journal.id,result:journal.result});
        journal.reviewChat=ack.accepted===true?(ack.review_chat||null):null;await centerSave(journal);
      }
      await centerCloseFinishedChat(journal);delete journal.closeFinishedChat;await centerSave(journal);
    }
    if(await centerCheckPackage(journal))return;
    const journalOpen=journal&&['received','started'].includes(journal.state);
    const {command,journal_settled}=await centerCall('/bridge/poll',{scoped_cleanup:true,recovery_protocol:true,
      ...(journalOpen?{journal_id:journal.id}:{}),
      bridge_protocol:centerProtocolVersion,worker_version:centerWorkerVersion,
      manifest_version:chrome.runtime.getManifest?.()?.version||''});
    if(journal_settled&&journalOpen){
      const progress=Number.isInteger(journal.tabId)
        ? await chrome.tabs.sendMessage(journal.tabId,{type:'CENTER_PROGRESS',id:journal.id}).catch(()=>null) : null;
      if(!progress?.running){
        const current=await centerJournal();
        if(current?.id===journal.id&&['received','started'].includes(current.state)){
          current.state='acked';await centerSave(current);
        }
      }
      return;
    }
    if(!command)return;
    journal=await centerJournal();
    const sameCommand=journal?.id===command.id;
    if(command.kind==='close_profile'&&centerLinkCache?.managed){
      await centerCall('/bridge/result',{command_id:command.id,result:{outcome:'ok',managed_profile:true}});
      await centerCloseOwnedWindows();return;
    }
    const missingPromptReceipt=command.payload.mode==='same_chat'
      ?!sameCommand&&command.first_dispatch!==true
      :!sameCommand||journal.state==='received';
    const missingEditReceipt=['send_edit','save_edit'].includes(command.kind)&&!sameCommand&&command.first_dispatch===false;
    if(command.kind==='send_prompt'&&missingPromptReceipt||missingEditReceipt){
      const result={outcome:'uncertain',detail:missingEditReceipt
        ? 'Önceki ürün işleminin kaydı bulunamadı. Gönderim veya indirme tekrarlanmadı.'
        : 'Eski sohbetin gönderim kaydı doğrulanamadı. Talimat yeniden gönderilmedi.'};
      await centerCall('/bridge/result',{command_id:command.id,result});
      if(journal?.id===command.id){journal.state='acked';journal.result=result;await centerSave(journal);}
      return;
    }
    if(journal?.id===command.id){
      if(journal.state==='done'||journal.state==='acked'){
        await centerCall('/bridge/result',{command_id:journal.id,result:journal.result});
      }else if(journal.state==='received')await centerDispatch(journal);
      else if(journal.state==='started'){
        let response;try{response=await chrome.tabs.sendMessage(journal.tabId,{type:'CENTER_PROGRESS',id:journal.id});}catch{}
        if(response?.running){const diagnostic=JSON.stringify(response.diagnostic||{});if(diagnostic!==lastCenterDiagnostic){lastCenterDiagnostic=diagnostic;await chrome.storage.local.set({meta_center_diagnostic:response.diagnostic});}await centerCall('/bridge/heartbeat',{command_id:journal.id,diagnostic:response.diagnostic});}
        else if(journal.kind==='save_edit'&&(journal.pendingArchive||journal.nativeEdit&&!journal.nativeEdit.unavailable)){
          if(journal.pendingArchive?.nextAttempt>Date.now())return;
          if(!centerEditDownloads.has(journal.id)){
            const saving=(journal.pendingArchive?centerResumeArchive(journal):centerResumeNative(journal)).finally(()=>centerEditDownloads.delete(journal.id));
            centerEditDownloads.set(journal.id,saving);
            try{
              const saved=await saving;await centerFinish(journal.id,{outcome:'ok',sha256:saved.sha256,method:saved.method,output_key:journal.payload.output_key});
            }catch(error){await centerFinish(journal.id,{outcome:error.outcome||'error',detail:String(error.message||error)});}
          }
        }else if(Date.now()-journal.started>(journal.kind==='signup'?5000:25000)){
          if(['send_prompt','send_edit'].includes(journal.kind)&&journal.sentMessage&&!journal.recoverSend){
            journal.state='received';journal.recoverSend=true;await centerSave(journal);await centerDispatch(journal);
          }else if(['signup','observe_prompt'].includes(journal.kind)&&Date.now()-journal.started<600000){journal.state='received';journal.recoverReload=true;await centerSave(journal);await centerDispatch(journal);}
          else await centerFinish(journal.id,{outcome:['send_prompt','send_edit'].includes(journal.kind)?'uncertain':'error',detail:'Sayfa işlem sırasında kapandı veya yenilendi. Komut kaydı korunuyor.'});
        }
      }
      return;
    }
    if(journal&&!['acked','done'].includes(journal.state)){
      if(journal.kind==='check_session'){
        await centerFinish(journal.id,{outcome:'error',detail:'Önceki salt okunur hesap kontrolü zaman aşımına uğradı.'});
        return;
      }
      // Offline recovery can mark the old product for review before this profile
      // returns. Close its stale journal without clicking or replaying its prompt.
      if(journal.payload?.mode==='background_edit'||journal.kind==='cleanup_media'&&journal.payload.scoped_cleanup===true){
        const progress=Number.isInteger(journal.tabId)
          ? await chrome.tabs.sendMessage(journal.tabId,{type:'CENTER_PROGRESS',id:journal.id}).catch(()=>null) : null;
        if(!progress?.running)await centerFinish(journal.id,{outcome:'uncertain',detail:'Önceki ürün bağlantısı kesildi. Talimat tekrarlanmadı.'});
        return;
      }
      throw Error('Önceki komut sonucu korunuyor; farklı komut yürütülmedi.');
    }
    const signup=command.kind==='signup'&&journal&&command.payload.resume_from===journal.id?journal.signup:undefined;
    journal={...command,state:'received',received:Date.now(),...(signup?{signup}: {})};await centerSave(journal);await centerDispatch(journal);
  }catch(error){await chrome.storage.local.set({meta_center_error:String(error.message||error).slice(0,500)});}
  finally{centerBusy=false;if(linked){clearTimeout(centerTimer);centerTimer=setTimeout(()=>void centerTick(),1800);}}
}
async function centerMessage(message,sender){
  const link=await centerLink();
  switch(message.type){
    case 'CENTER_PAIR':return centerPair(message.code,message.base);
    case 'CENTER_LINK':return {ok:true,accountId:link?.accountId,label:link?.label,connected:Boolean(link)};
    case 'CENTER_TICK':void centerTick();return {ok:true};
    case 'CENTER_START':{
      const j=await centerJournal();if(!j||j.id!==message.id||j.tabId!==sender.tab?.id||j.state!=='received')throw Error('Komut başlatma kimliği geçersiz.');
      j.state='started';j.started=Date.now();await centerSave(j);return {ok:true};
    }
    case 'CENTER_SENT':{
      const j=await centerJournal();
      if(!j||j.id!==message.id||j.state!=='started'||j.tabId!==sender.tab?.id||(sender.frameId??0)!==0||
         !['send_prompt','send_edit'].includes(j.kind)||!centerChatUrl(message.chat_url)||
         (await chrome.tabs.get(j.tabId)).url!==message.chat_url||
         typeof message.target_message_id!=='string'||!message.target_message_id.trim()||message.target_message_id.length>500)
        throw Error('Gönderim kaydı işin sohbetiyle eşleşmedi.');
      j.sentMessage={chat_url:message.chat_url,target_message_id:message.target_message_id};
      await centerSave(j);return {ok:true};
    }
    case 'CENTER_SIGNUP_STATE':{
      const j=await centerJournal();if(j?.id!==message.id||j.tabId!==sender.tab?.id)throw Error('Hesap kaydı komutu geçersiz.');
      j.signup={...j.signup,...message.state};await centerSave(j);return {ok:true,state:j.signup};
    }
    case 'CENTER_GET_SIGNUP':{
      const j=await centerJournal();return {ok:true,state:j?.id===message.id?j.signup||{}:{}};
    }
    case 'CENTER_RESULT':{
      const j=await centerJournal();if(!j||j.id!==message.id||j.tabId!==sender.tab?.id)throw Error('Sonuç bu sekmeye ait değil.');
      await centerFinish(message.id,message.result);return {ok:true};
    }
    case 'CENTER_CLEANUP_FILE':
    case 'CENTER_CLEANUP_RECEIPT':return centerScopedCleanup(message,sender);
    case 'CENTER_SAVE_EDIT':return centerSaveEdit(message,sender);
    case 'CENTER_REFERENCE':return {ok:true,...await centerCall('/bridge/reference',{command_id:message.id})};
    case 'CENTER_MAIL_CODE':return {ok:true,...await centerCall('/bridge/mail-code',{after:message.after})};
    case 'CENTER_SIGNUP_SECRET':{
      const journal=await centerJournal();if(!journal||journal.id!==message.id||journal.kind!=='signup'||journal.tabId!==sender.tab?.id)throw Error('Parola isteği bu kayıt sekmesine ait değil.');
      return {ok:true,...await centerCall('/bridge/registration-secret',{command_id:message.id})};
    }
    default:throw Error('Bilinmeyen merkez mesajı.');
  }
}
chrome.runtime.onMessage.addListener((message,sender,respond)=>{
  if(!message?.type?.startsWith('CENTER_'))return false;
  let host='';try{host=new URL(sender.url||'').hostname;}catch{}
  const trusted=sender.id===chrome.runtime.id&&(String(sender.url||'').startsWith(chrome.runtime.getURL(''))||['meta.ai','www.meta.ai','auth.meta.com','127.0.0.1'].includes(host));
  if(!trusted){respond({ok:false,error:'Merkez isteği izinli değil.'});return false;}
  if(host==='127.0.0.1'&&message.type!=='CENTER_PAIR'){respond({ok:false,error:'Bağlantı sayfasında yalnız eşleştirme yapılır.'});return false;}
  centerMessage(message,sender).then(respond).catch(e=>respond({ok:false,error:String(e.message||e),outcome:e.outcome}));return true;
});
chrome.alarms.onAlarm.addListener(alarm=>{if(alarm.name==='meta-center-poll')void centerTick();});
void chrome.alarms.create('meta-center-poll',{periodInMinutes:0.5});
void centerTick();
void (async()=>{
  try{for(let attempt=0;attempt<3;attempt++){await centerSleep(700);if(await centerLink())return;await centerWakeUnpairedConnection();}}
  catch(error){await chrome.storage.local.set({meta_center_connect_error:String(error.message||error).slice(0,300)});}
})();
