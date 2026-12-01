'use strict';
(async()=>{
  const code=location.hash.slice(1),status=document.getElementById('connect-status');
  if(!code||!status)return;
  document.documentElement.dataset.metaCenterPairing='started';
  document.documentElement.dataset.metaCenterPairingAt=String(Date.now());
  try{
    const result=await chrome.runtime.sendMessage({type:'CENTER_PAIR',code,base:location.origin});
    if(!result?.ok)throw Error(result?.error||'Eklenti yanıt vermedi.');
    history.replaceState(null,'',location.pathname);
    document.documentElement.dataset.metaCenterPairing='connected';
    status.textContent=result.label+' eşleştirildi. Meta AI açılıyor.';
    location.replace('https://www.meta.ai/');
  }catch(e){document.documentElement.dataset.metaCenterPairing='failed';status.textContent='Bağlantı kurulamadı: '+e.message;}
})();
