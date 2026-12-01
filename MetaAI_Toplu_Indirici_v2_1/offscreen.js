'use strict';
const verified=new Map();
async function inspectImage(url,settings,allowed=MetaCore.goodUrl) {
  if(!allowed(url))throw new Error('Kaynak adresi izinli değil.');
  const abort=new AbortController();const timer=setTimeout(()=>abort.abort(),45000);
  try {
    const response=await fetch(url,{credentials:'include',signal:abort.signal,redirect:'follow',cache:'no-store'});
    if(!response.ok){const e=new Error(`HTTP ${response.status}`);e.http=response.status;e.retryAfter=response.headers.get('retry-after');throw e;}
    if(!allowed(response.url))throw new Error('İndirme izinli alan adının dışına yönlendirildi.');
    const max=settings.maxMB*1024*1024;
    if(Number(response.headers.get('content-length'))>max)throw new Error('Dosya boyutu sınırı aşıldı.');
    const chunks=[];let total=0;const reader=response.body.getReader();
    for(;;){const {done,value}=await reader.read();if(done)break;total+=value.length;
      if(total>max){await reader.cancel();throw new Error('Dosya boyutu sınırı aşıldı.');}chunks.push(value);}
    if(!total)throw new Error('Boş dosya geldi.');
    const bytes=new Uint8Array(total);let offset=0;for(const chunk of chunks){bytes.set(chunk,offset);offset+=chunk.length;}
    const declared=(response.headers.get('content-type')||'').split(';')[0].trim().toLowerCase();
    if(declared&&declared!=='application/octet-stream'&&!declared.startsWith('image/'))throw new Error(`Görsel yerine ${declared} geldi.`);
    return await verifyBytes(bytes,settings);
  }finally{clearTimeout(timer);}
}
async function verifyBytes(bytes,settings){
  const detected=MetaCore.sniff(bytes);
  if(!detected)throw new Error('Dosya desteklenen bir görsel değil (JPEG/PNG/WEBP/AVIF/GIF).');
  const blob=new Blob([bytes],{type:detected.mime});
  let bitmap;
  try{bitmap=await createImageBitmap(blob);}catch{throw new Error('Görsel dosyası açılamadı; bozuk veya desteklenmeyen içerik.');}
  const width=bitmap.width,height=bitmap.height;bitmap.close();
  if(Math.min(width,height)<settings.minEdge)throw new Error(`Çözünürlük düşük: ${width}×${height}; en kısa kenar sınırı ${settings.minEdge}.`);
  const sha256=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),b=>b.toString(16).padStart(2,'0')).join('');
  return {...detected,width,height,bytes:bytes.length,sha256,blobUrl:URL.createObjectURL(blob),verifiedAt:Date.now()};
}
async function inspectChatFile(data,settings){
  const limit=32*1024*1024;
  if(typeof data!=='string'||!data.length||data.length>4*Math.ceil(limit/3))throw Error('Sohbet dosyası 32 MB sınırını aşıyor veya boş.');
  const raw=atob(data);
  if(!raw.length||raw.length>limit)throw Error('Sohbet dosya boyutu geçersiz.');
  const bytes=new Uint8Array(raw.length);
  for(let i=0;i<raw.length;i++)bytes[i]=raw.charCodeAt(i);
  return verifyBytes(bytes,settings);
}
chrome.runtime.onMessage.addListener((m,sender,respond)=>{
  if(m?.target!=='offscreen'||sender.id!==chrome.runtime.id)return false;
  if(m.type==='RELEASE'){
    const old=verified.get(m.token);if(old?.result)URL.revokeObjectURL(old.result.blobUrl);verified.delete(m.token);respond({ok:true});return false;
  }
  if(['VERIFY','VERIFY_CHAT_FILE','VERIFY_CHAT_URL'].includes(m.type)){
    if(!verified.has(m.token)){
      const record={};verified.set(m.token,record);
      const allowed=m.type==='VERIFY_CHAT_URL'?MetaCore.goodChatUrl:MetaCore.goodUrl;
      const operation=m.type==='VERIFY_CHAT_FILE'?inspectChatFile(m.data,m.settings):inspectImage(m.url,m.settings,allowed);
      record.promise=operation.then(result=>{record.result=result;return {ok:true,...result};})
        .catch(e=>({ok:false,error:e.name==='AbortError'?'Görsel isteği 45 saniyede tamamlanmadı.':e.message,http:e.http||0,retryAfter:e.retryAfter||''}));
    }
    verified.get(m.token).promise.then(respond);return true;
  }
  if(m.type==='STATUS'){
    const record=verified.get(m.token);respond(record?.result?{ok:true,...record.result}:{ok:false,pending:Boolean(record)});return false;
  }
  return false;
});
