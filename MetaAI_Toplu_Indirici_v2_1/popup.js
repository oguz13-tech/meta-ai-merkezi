'use strict';
document.getElementById('open').onclick=()=>chrome.tabs.create({url:'https://www.meta.ai/create'});
document.getElementById('pair').onclick=async()=>{try{const r=await chrome.runtime.sendMessage({type:'CENTER_PAIR',code:document.getElementById('code').value.trim(),base:document.getElementById('base').value.trim()});if(!r?.ok)throw Error(r?.error||'Yanıt yok');document.getElementById('code').value='';document.getElementById('status').textContent='Bağlandı: '+r.label;}catch(e){document.getElementById('status').textContent=e.message;}};
chrome.runtime.sendMessage({type:'CENTER_LINK'}).then(r=>{document.getElementById('status').textContent=r?.connected?'Bağlı hesap: '+r.label:'Bağımsız indirici olarak çalışıyor.';});
