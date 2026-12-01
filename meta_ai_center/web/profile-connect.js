'use strict';
(()=>{
  const code=location.hash.slice(1),key='meta-center-connect-retry';
  if(!code)return;
  let saved;
  try{saved=JSON.parse(sessionStorage.getItem(key)||'null');}catch{}
  const attempt=saved?.code===code?Number(saved.attempt)||0:0;
  const check=()=>{
    if(!location.hash){sessionStorage.removeItem(key);return;}
    const state=document.documentElement.dataset.metaCenterPairing;
    const started=Number(document.documentElement.dataset.metaCenterPairingAt)||0;
    if(state==='started'&&Date.now()-started<30000){setTimeout(check,1000);return;}
    if(attempt>=8){document.getElementById('connect-status').textContent='Profil bağlantısı otomatik kurulamadı. Uygulamada kontrol gerekli.';return;}
    sessionStorage.setItem(key,JSON.stringify({code,attempt:attempt+1}));
    location.reload();
  };
  setTimeout(check,1500);
})();
