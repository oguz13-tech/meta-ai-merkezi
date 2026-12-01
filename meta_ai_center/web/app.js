'use strict';
const $=id=>document.getElementById(id), esc=x=>String(x??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
let key=location.hash.slice(1)||sessionStorage.getItem('meta-center-key')||'';
if(key){sessionStorage.setItem('meta-center-key',key);history.replaceState(null,'',location.pathname);}
let state=null,referenceId='',loaded=false,refreshing=false,selected=new Set(),draftTimer;
let flowId='',flowOptions='',handoffSignature='',preflightSignature='';
let recoverySignature='',reopening=false,connectionFailed=false;
let closingApp=false,closedApp=false,refreshTimer;
function shutdownStatus(closed=false){closingApp=true;closedApp=closed;const box=$('shutdown-status');box.hidden=false;box.textContent=closed?'Uygulama kapatıldı. Yeniden açıldığında etkin işler kayıtlı adımından sürer.':'Güvenle kapatılıyor… Devam eden işlemin kaydı korunuyor.';document.querySelectorAll('main button,main input,main textarea,main select').forEach(el=>el.disabled=true);$('connection-alert').hidden=true;$('profile-recovery').hidden=true;$('connection').textContent=closed?'● Kapalı':'● Güvenle kapanıyor';clearTimeout(draftTimer);if(closed)clearInterval(refreshTimer);}
window.addEventListener('pagehide',()=>{if(!key||!loaded||closingApp)return;const body=JSON.stringify({...recipe(),flow_id:flowId,flow_name:$('flow-name').value});if(new TextEncoder().encode(body).length>60000)return;void fetch('/ui/draft',{method:'POST',headers:{Authorization:'Bearer '+key,'Content-Type':'application/json'},body,keepalive:true}).catch(()=>{});});
window.addEventListener('pageshow',event=>{if(event.persisted&&!closingApp)void refresh();});
window.addEventListener('hashchange',()=>{const next=location.hash.slice(1);if(next){key=next;sessionStorage.setItem('meta-center-key',key);history.replaceState(null,'',location.pathname);loaded=false;void refresh();}});
const labels={account_wait:'Hesap bekliyor',ready:'Oturumu hazır',session_required:'Oturum gerekli',quota:'Kullanım sınırı',queued:'Sırada',running:'Çalışıyor',waiting:'İlerleme bekleniyor',offline:'Bağlantı bekleniyor',paused:'Duraklatıldı',review:'Kontrol gerekli',completed:'Tamamlandı',cleanup_media_pending:'Temizlik bekliyor',cancelled:'İptal'};
const phases={series_archive:'Turun görselleri arşivleniyor',single_save:'Sohbet görseli arşivleniyor',single_open:'Yeni görsel için sohbet açılıyor',single_reference:'Kaynak fotoğraf ekleniyor',single_send:'Tek görsel üretiliyor',single_observe:'Mevcut yanıt kontrol ediliyor',baseline:'Mevcut kütüphane kaydediliyor',open:'Sohbet açılıyor',reference:'Referans yükleniyor',prompt1:'Birinci prompt',prompt2:'İkinci prompt',prompt3:'İlk üretim',repeat:'Tekrar üretimi',archive:'Seri arşivleniyor',final_archive:'Son arşiv kontrolü',cleanup_media:'İndirilen görseller Medya’dan siliniyor'};
function notice(message,error=false,context=''){$('notice').hidden=context==='enrollment'&&!$('enrollment-alert').hidden;$('notice').dataset.context=context;$('notice').className='notice'+(error?' error':'');$('notice').textContent=message;}
const mediaStatuses = [
 ['media_downloaded','İndirildi'],
 ['media_deleted','Medya’dan silindi'],
 ['media_pending','Temizlik bekliyor']
];
function mediaCleanupPending(row){
 return row?.media_pending>0 || [row?.state,row?.phase,row?.status].includes('cleanup_media_pending');
}
function mediaRetryMessage(result){
 return result?.queued===0
  ? 'Yeniden sıraya alınabilecek doğrulanmış temizlik kaydı bulunamadı.'
  : 'Bekleyen temizlik yeniden sıraya alındı.';
}
function mediaCountsMarkup(row){
 const rows=mediaStatuses.map(([field,label])=>{
  const value=row?.[field];
  const count=Number.isSafeInteger(value)&&value>=0?value.toLocaleString('tr-TR'):'—';
  return '<div><dt>'+label+'</dt><dd data-count="'+field+'">'+count+'</dd></div>';
 });
 return '<dl class="media-counts">'+rows.join('')+'</dl>';
}
function runStatus(run){
 if(mediaCleanupPending(run)){
  return displayState('cleanup_media_pending')+'<small>'+esc(run.media_detail)+'</small>';
 }
 const phase=run.state==='completed'?'Seri sınırına ulaşıldı':phases[run.phase];
 return displayState(run.state)+'<small>'+esc(phase)+'</small><small>'+esc(run.detail)+'</small>';
}
function seriesCounts(run){
 if(run.mode!=='same_chat')return '';
 return '<small>Son tur · hedef '+esc(run.requested)+' · oluşan '+esc(run.series_observed??'—')+' · doğrulanmış '+esc(run.series_verified??'—')+'</small>';
}
function handoffModel(){
 return (state?.queue_handoffs||[])[$('handoff-work').selectedIndex];
}
const quotaLabels={available:'Açık',blocked:'Dolu',unknown:'Bilinmiyor'};
const sessionLabels={open:'açık',required:'gerekli',unknown:'bilinmiyor'};
let handoffSending=false;
function quotaLabel(account){return quotaLabels[account.quota_status]||quotaLabels.unknown;}
function sessionLabel(account){
 return sessionLabels[account.session_status]||(account.state==='ready'?'açık':'bilinmiyor');
}
function handoffFields(){
 const item=handoffModel(), prior=$('handoff-account').value;
 const pool=(state?.accounts||[]).filter(a=>a.paired??a.state==='ready');
 const entries=[new Option('Hesap seç',''),...pool.map(a=>new Option(a.label+' · Kota '+quotaLabel(a),a.id))];
 const signature=JSON.stringify(entries.map(o=>[o.value,o.text]));
 if($('handoff-account').dataset.options!==signature){
  $('handoff-account').dataset.options=signature;
  $('handoff-account').replaceChildren(...entries);
  $('handoff-account').value=prior;
 }
 const account=$('handoff-account').value;
 $('handoff-resume').disabled=handoffSending||!item||!account||Boolean(item.check);
 $('handoff-bind').hidden=!(item?.mode==='series'&&account&&(item.unbound_accounts||[]).includes(account));
 const current=pool.find(a=>a.id===account);
 const selectedReason=item?.account_reasons?.find(entry=>entry.id===account)?.reason;
 $('handoff-capacity').textContent=current
  ? 'Oturum '+sessionLabel(current)+' · Kota '+quotaLabel(current)+(selectedReason?' · '+selectedReason:'')
  : item?.check?'Hesap doğrulanıyor…':'';
 const reasons=item?.account_reasons||[];
 const list=$('handoff-reasons');
 const reasonKey=JSON.stringify(reasons);
 if(reasonKey!==list.dataset.reasons){
  list.dataset.reasons=reasonKey;
  list.replaceChildren(...reasons.map(({id,reason})=>{
   const li=document.createElement('li');
   li.textContent=accountName(id)+' · '+reason;
   return li;
  }));
 }
}
function renderHandoffs(){
 const pending=state.queue_handoffs||[];
 const box=$('handoff-dialog');
 $('handoff-alert').hidden=!pending.length;
 if(!pending.length){if(box.open)box.close();handoffSignature='';return;}
 const signature=JSON.stringify(pending.map(w=>[w.mode,w.id,w.source_run]));
 if(signature!==handoffSignature){
  handoffSignature=signature;
  $('handoff-work').replaceChildren(...pending.map(w=>new Option(w.title||'Bekleyen üretim',w.mode+'/'+w.id)));
  $('handoff-status').textContent='';
  if(!box.open)box.showModal();
 }
 handoffFields();
}
$('handoff-open').onclick=()=>{if(!$('handoff-dialog').open)$('handoff-dialog').showModal();};
$('handoff-close').onclick=()=>$('handoff-dialog').close();
$('handoff-pool').onclick=()=>{$('handoff-dialog').close();document.querySelector('[data-tab="accounts"]').click();};
$('handoff-work').onchange=$('handoff-account').onchange=()=>{$('handoff-chat').value='';$('handoff-step').value='';$('handoff-status').textContent='';handoffFields();};
$('handoff-resume').onclick=async()=>{
 const item=handoffModel();
 if(!item||handoffSending)return;
 const status=$('handoff-status');
 handoffSending=true;
 handoffFields();
 try{
  const result=await api('/ui/queue-handoff',{mode:item.mode,id:item.id,account_id:$('handoff-account').value,
    chat_url:$('handoff-bind').hidden?'':$('handoff-chat').value.trim(),existing_step:$('handoff-step').value});
  if(result.waiting)status.textContent='';
  else notice('Kayıtlı çalışma devam ediyor.');
  await refresh();
 }catch(error){status.textContent=error.message;}
 finally{handoffSending=false;handoffFields();}
};
function runControls(run){
 const button=(action,label)=>`<button data-run="${esc(run.id)}" data-control="${action}">${label}</button>`;
 const cleanup=run.mode==='same_chat'&&run.media_pending>0?button('retry_media_cleanup','Temizliği yeniden dene'):'';
 if(['running','queued'].includes(run.state))return button('pause','Duraklat')+cleanup;
 if(run.mode==='same_chat'){
  const retry=cleanup+(run.series_missing?button('archive_only','Eksik indirmeleri yeniden dene'):'');
  if(run.state==='completed')return retry;
  if(run.state==='review')return retry+button('resume','Kayıtlı adımdan devam et')+button('reobserve','Mevcut yanıtı kontrol et');
  if(['paused','quota'].includes(run.state))return button('resume','Aynı sohbetten devam et')+retry;
 }
 if(!['paused','review','quota'].includes(run.state))return '';
 if(run.phase.startsWith('single_')&&run.state==='review'){
   if(run.phase==='single_save')return button('resume','Aynı sohbetten indirmeyi sürdür');
   if(['single_send','single_observe'].includes(run.phase))return button('reobserve','Mevcut yanıtı kontrol et')+button('resume','Gönderilmediyse yeni sohbette dene');
   return button('resume','Yeni sohbette kurulumu başlat');
 }
 let actions=button('resume','Devam et')+button('archive_only','Önce arşivle');
 if(run.state!=='review')return actions;
 if(!run.generated&&!run.cycle&&['open','reference','prompt1','prompt2'].includes(run.phase))actions+=button('restart_setup','Yeni sohbette kurulumu başlat');
 return actions+button('reobserve','Mevcut yanıtı kontrol et')+button('confirm_sent','Mesaj ve yanıt tamamlanmış')+button('confirm_not_sent','Mesaj gönderilmemiş');
}
function renderEnrollmentAlert(){
 const issues=state.enrollments.filter(x=>x.state==='review'||['waiting','offline'].includes(x.display_state)).sort((a,b)=>(b.activity_at||b.created)-(a.activity_at||a.created)),alert=$('enrollment-alert');
 alert.hidden=!issues.length;
 if(alert.hidden)return;
 alert.className='notice '+(issues.some(x=>x.state==='review')?'error':'warning');
 const message=issues.slice(0,2).map(x=>`${x.state==='review'?'Hesap hazırlama durdu':labels[x.display_state]}: ${x.created_count} / ${x.target} hesap doğrulandı${x.account_label?' · '+x.account_label:''}.\n${x.state==='review'?(x.detail||'İşlem tamamlanamadı.'):x.progress_detail}`).join('\n\n')+'\nAyrıntılar Yeni hesap aç bölümünde. Mevcut profiller korunuyor.';
 if(alert.textContent!==message)alert.textContent=message;
 if($('notice').dataset.context==='enrollment')$('notice').hidden=true;
}
async function api(path,body){const response=await fetch(path,{method:body===undefined?'GET':'POST',headers:{Authorization:'Bearer '+key,'Content-Type':'application/json'},body:body===undefined?undefined:JSON.stringify(body)});const data=await response.json();if(!response.ok||data.ok===false)throw Error(data.error||'İşlem tamamlanamadı.');return data;}
function recoveryAccounts(){
 if(!state)return [];
 const ids=new Set(state.runs.filter(r=>['running','queued'].includes(r.state)).map(r=>r.account_id));
 const latest=state.enrollments[0];
 if(latest&&['running','pending','review'].includes(latest.state)&&latest.account_label){
  const matches=state.accounts.filter(a=>a.label===latest.account_label);
  // Never guess which profile to open if labels are duplicated.
  if(matches.length===1)ids.add(matches[0].id);
 }
 return state.accounts.filter(a=>ids.has(a.id)&&a.profile&&(!a.seen||Date.now()/1000-a.seen>30));
}
function renderProfileRecovery(){
 const accounts=recoveryAccounts();$('profile-recovery').hidden=!accounts.length;
 const signature=JSON.stringify([accounts.map(a=>[a.id,a.label]),reopening,connectionFailed]);
 if(signature===recoverySignature)return;
 recoverySignature=signature;
 $('recovery-buttons').innerHTML=accounts.map(a=>`<button class="secondary" data-reopen-profile="${esc(a.id)}" ${reopening||connectionFailed?'disabled':''}>${esc(a.label)} profilini yeniden aç</button>`).join('');
}
function recipe(){return {reference_id:referenceId,prompts:[1,2,3,4].map(n=>$('prompt'+n).value),batch_size:Number($('batch-size').value),max_cycles:Number($('max-cycles').value)};}
async function saveDraft(show=true){await api('/ui/draft',{...recipe(),flow_id:flowId,flow_name:$('flow-name').value});if(show)notice('Taslak kaydedildi.');}
function flowDirty(){const flow=state?.flows?.find(f=>f.id===flowId);return flow?flow.name!==$('flow-name').value.trim()||JSON.stringify(flow.recipe)!==JSON.stringify(recipe()):Boolean(referenceId||$('flow-name').value.trim()||recipe().prompts.some(p=>p.trim()));}
function flowStatus(){if(!state?.flows)return;$('flow-status').textContent=flowDirty()?'Kaydedilmemiş değişiklikler var. Başlatmadan önce Akışı kaydet düğmesine bas.':flowId?'Akış kaydedildi. Seçili hesaplarla başlatabilir veya düzenleyebilirsin.':'Yeni akış hazırlayabilir veya kayıtlı akışlarından birini seçebilirsin.';}
async function loadReference(){const id=referenceId;$('preview').hidden=true;if(!id||!state?.flows)return;try{const result=await api('/ui/reference-preview',{reference_id:id});if(referenceId===id){$('preview').src=result.data;$('preview').hidden=false;}}catch(e){if(referenceId===id)notice(e.message,true);}}
function applyRecipe(value){clearTimeout(draftTimer);referenceId=value.reference_id||'';[1,2,3,4].forEach(n=>$('prompt'+n).value=value.prompts?.[n-1]||'');$('batch-size').value=value.batch_size||20;$('max-cycles').value=value.max_cycles??0;$('reference').value='';$('reference-label').textContent=referenceId?'Kayıtlı referans kullanılacak':'Referans görsel seç';void loadReference();}
async function saveFlow(copy=false){clearTimeout(draftTimer);const result=await api('/ui/flow-save',{flow_id:copy?null:flowId||null,name:$('flow-name').value,recipe:recipe()});flowId=result.flow_id;await saveDraft(false);await refresh();flowStatus();notice(copy?'Akışın ayrı kopyası kaydedildi.':'Akış kaydedildi.');}
function button(id,handler){$(id).onclick=async()=>{const element=$(id);element.disabled=true;try{await handler();await refresh();}catch(e){notice(e.message,true);}finally{element.disabled=closingApp;}};}
function displayState(value){return `<span class="state ${esc(value)}">${esc(labels[value]||value)}</span>`;}
function accountName(id){return state.accounts.find(a=>a.id===id)?.label||id.slice(0,8);}
function estimateCapacity(){
 const days=Number($('capacity-days').value), rate=Number($('capacity-rate').value);
 const ready=state?.counts?.ready||0;
 const threshold=days>0 && ready>0 ? Math.ceil(15000/(days*ready)) : 0;
 const info=$('capacity-estimate');
 if(!Number.isInteger(days)||days<1||days>365){info.textContent='1–365 gün arası bir süre girin.';return;}
 if(!Number.isInteger(rate)||rate<1||rate>15000){info.textContent=ready+' hazır hesap. '+(threshold?'Bu süre için hazır hesap başına günde en az '+threshold+' görsel gerekir.':'')+' Tahmin için ölçtüğünüz günlük kapasiteyi girin.';return;}
 const need=Math.ceil(15000/(days*rate));
 info.textContent=need+' hesap gerekir · '+ready+' hesap hazır · öngörülen ek ihtiyaç '+Math.max(0,need-ready)+' hesap. Seçilen günlük hızın ve çalışma süresinin sürdürülebildiği varsayılır.';
}
$('capacity-days').oninput=estimateCapacity;
$('capacity-rate').oninput=estimateCapacity;
function renderPreflight(){
 const checks=state.preflight||[];
 const signature=JSON.stringify(checks);
 if(signature===preflightSignature)return;
 preflightSignature=signature;
 const failures=checks.filter(check=>check.status==='eksik');
 $('preflight-alert').hidden=!failures.length;
 $('preflight-summary').textContent=failures.map(check=>`${check.scope==='mod2'?'Mod 2 · ':''}${check.name}. ${check.remedy}`).join(' ');
 $('preflight-panel').hidden=!checks.length;
 $('preflight-list').innerHTML=checks.map(check=>`<li class="event"><strong>${check.scope==='mod2'?'Mod 2 · ':''}${esc(check.name)} — ${esc(check.status)}</strong><div>${esc(check.detail)}</div>${check.remedy?`<small>${esc(check.remedy)}</small>`:''}</li>`).join('');
}
function render(){
 estimateCapacity();
 if(state.lifecycle?.closing){shutdownStatus(state.lifecycle.closed);return;}
 renderEnrollmentAlert();
 renderProfileRecovery();
 renderPreflight();
 $('ready-count').textContent=state.counts.ready;$('file-count').textContent=state.counts.files;
 $('running-count').textContent=state.runs.filter(x=>['running','queued'].includes(x.state)).length+state.enrollments.filter(x=>['running','pending'].includes(x.state)).length;
 $('review-count').textContent=state.runs.filter(x=>x.state==='review').length+state.enrollments.filter(x=>x.state==='review').length;
 $('account-total').textContent=state.accounts.length+' hesap';
 $('connection').textContent='● Merkez bağlı';
 if(!loaded){const draft=state.recipe;flowId=draft.flow_id||'';$('flow-name').value=draft.flow_name||'';applyRecipe(draft);$('production-profiles').value=String(state.settings.production_profiles||1);$('production-profiles').disabled=!Number.isInteger(state.settings.production_profiles);$('download-root').value=state.settings.download_root;$('archive-root').value=state.settings.archive_root;$('allow-signup-password').checked=state.settings.allow_signup_password===true;$('windows-autostart').checked=state.settings.windows_autostart===true;$('windows-autostart').disabled=!state.settings.startup_supported;loaded=true;}
 renderHandoffs();
 $('flow-library').hidden=!state.flows;$('chat-mode').parentElement.hidden=!state.flows;if(!state.flows)$('start').textContent='Üretimi başlat';
 const options=JSON.stringify((state.flows||[]).map(f=>[f.id,f.name]));if(options!==flowOptions){flowOptions=options;$('flow-select').innerHTML='<option value="">Yeni akış / taslak</option>'+(state.flows||[]).map(f=>`<option value="${esc(f.id)}">${esc(f.name)}</option>`).join('');}$('flow-select').value=flowId;$('flow-count').textContent=(state.flows||[]).length+' akış';flowStatus();
 $('extension-path').value=state.extension_path;
 $('account-selection').classList.toggle('empty',!state.accounts.length);
 $('account-selection').innerHTML=state.accounts.length?state.accounts.map(a=>`<label class="choice"><input type="checkbox" data-account="${a.id}" ${selected.has(a.id)?'checked':''} ${a.state!=='ready'?'disabled':''}><span>${esc(a.label)}<small>${esc(a.email||'E-posta belirtilmedi')}</small></span><em>Oturum ${esc(sessionLabel(a))} · Kota ${esc(quotaLabel(a))}</em></label>`).join(''):'Önce hesap havuzuna bir hesap ekle.';
 $('accounts-table').innerHTML=state.accounts.length?`<table><thead><tr><th>Hesap</th><th>Meta oturumu</th><th>Görsel kotası</th><th>Bağlantı</th><th>Arşivlenen kaynak</th><th>İşlemler</th></tr></thead><tbody>${state.accounts.map(a=>`<tr><td>${esc(a.label)}<small>${esc(a.email)}</small></td><td>${esc(sessionLabel(a))}</td><td>${esc(quotaLabel(a))}<small>${esc(a.detail)}</small></td><td>${a.seen&&Date.now()/1000-a.seen<20?'● Bağlı':'Bağlantı bekliyor'}</td><td>${a.archived||0}</td><td><div class="row-buttons"><button data-action="profile" data-id="${a.id}">Profili aç</button><button data-action="check" data-id="${a.id}">Oturumu kontrol et</button><button data-action="pair" data-id="${a.id}">Eşleştirme kodu</button></div></td></tr>`).join('')}</tbody></table>`:'Henüz hesap yok.';
 $('events').classList.toggle('empty',!state.events.length);$('events').innerHTML=state.events.length?state.events.slice(0,8).map(x=>`<div class="event">${esc(x.message)}<small>${new Date(x.created*1000).toLocaleTimeString('tr-TR')} · ${esc(x.account_id?accountName(x.account_id):'Merkez')}</small></div>`).join(''):'Henüz işlem yok.';
 $('runs').innerHTML=state.runs.length?`<table><thead><tr><th>Hesap / Oturum</th><th>Durum / Adım</th><th>Seri</th><th>Gözlemlenen görsel</th><th>Arşivlenen kaynak</th><th>Medya temizliği</th><th>İşlemler</th></tr></thead><tbody>${state.runs.map(r=>`<tr><td>${esc(accountName(r.account_id))}<small>${new Date(r.created*1000).toLocaleString('tr-TR')}</small></td><td>${runStatus(r)}</td><td>${r.cycle}</td><td>${r.generated}${seriesCounts(r)}</td><td>${r.archived||0}</td><td>${r.mode==='same_chat'?mediaCountsMarkup(r):'—'}</td><td><div class="row-buttons">${runControls(r)}</div></td></tr>`).join('')}</tbody></table>`:'Henüz üretim başlatılmadı.';
 $('enroll-status').innerHTML=state.enrollments.map(x=>`<div class="event" data-enrollment-id="${esc(x.id)}">${displayState(x.display_state||x.state)} ${x.created_count} / ${x.target} doğrulandı<small>${esc(x.detail)}</small>${x.progress_detail?`<small>${esc(x.progress_detail)}</small>`:''}<div class="row-buttons">${['running','pending'].includes(x.state)?`<button data-enrollment="${x.id}" data-enroll-action="pause">Yeni hesapları duraklat</button>`:''}${['paused','review'].includes(x.state)?`<button data-enrollment="${x.id}" data-enroll-action="resume">Kaldığı yerden devam</button>`:''}</div></div>`).join('');
 $('mail-usage').textContent='GrabMail: '+(state.mail.remaining===null||state.mail.remaining===undefined?'API kullanım bilgisi ilk sorguda görünecek.':state.mail.remaining+' günlük sorgu hakkı kaldı.')+' Mesajlar 5 gün saklanır. Genel posta kutusunu adresi bilen herkes okuyabilir.';
}
async function refresh(){if(refreshing||closedApp)return;refreshing=true;try{state=await api('/ui/state');connectionFailed=false;$('connection-alert').hidden=true;render();}catch(e){if(closingApp){shutdownStatus(true);return;}connectionFailed=true;renderProfileRecovery();$('connection').textContent='● Bağlantı bekleniyor';const alert=$('connection-alert');alert.hidden=false;const message='Merkez bağlantısı kesildi. Ekrandaki son bilgiler güncel olmayabilir. Bağlantı otomatik kontrol ediliyor.';if(alert.textContent!==message)alert.textContent=message;if(!loaded)notice(e.message,true);}finally{refreshing=false;}}
document.querySelectorAll('[data-tab]').forEach(b=>b.onclick=()=>{document.querySelectorAll('.tab').forEach(t=>t.hidden=t.id!==b.dataset.tab);document.querySelectorAll('[data-tab]').forEach(n=>n.classList.toggle('active',n===b));$('page-title').textContent=b.textContent;});
$('preflight-open').onclick=()=>{document.querySelector('[data-tab="archive"]').click();$('preflight-title').focus();};
button('preflight-refresh',async()=>{const result=await api('/ui/preflight',{});state.preflight=result.preflight;renderPreflight();notice('Başlangıç kontrolleri yenilendi.');});
$('recovery-buttons').onclick=async e=>{const b=e.target.closest('button[data-reopen-profile]');if(!b||reopening||connectionFailed)return;const id=b.dataset.reopenProfile;if(!recoveryAccounts().some(a=>a.id===id))return;reopening=true;renderProfileRecovery();try{const result=await api('/ui/profile',{account_id:id});notice(result.connected===true?'Mevcut profil açıldı; bağlantı yeniden sağlandı.':'Mevcut profil açıldı; tarayıcı bağlantısı henüz doğrulanmadı.',result.connected!==true);await refresh();}catch(error){notice(error.message,true);}finally{reopening=false;renderProfileRecovery();}};
$('account-selection').onchange=e=>{if(e.target.dataset.account){if(e.target.checked)selected.add(e.target.dataset.account);else selected.delete(e.target.dataset.account);}};
$('reference').onchange=async()=>{const file=$('reference').files[0];if(!file)return;if(file.size>16*1024*1024)return notice('Referans 16 MB sınırını aşıyor.',true);try{const data=await new Promise((resolve,reject)=>{const reader=new FileReader();reader.onload=()=>resolve(reader.result);reader.onerror=reject;reader.readAsDataURL(file);});const result=await api('/ui/reference',{data});referenceId=result.reference_id;$('preview').src=data;$('preview').hidden=false;$('reference-label').textContent=file.name+' · '+result.width+'×'+result.height;await saveDraft(false);notice('Referans görsel doğrulandı ve kaydedildi.');}catch(e){notice(e.message,true);}};
for(const el of document.querySelectorAll('#production textarea,#batch-size,#max-cycles'))el.addEventListener('input',()=>{clearTimeout(draftTimer);draftTimer=setTimeout(()=>saveDraft(false).catch(e=>notice(e.message,true)),700);});
button('save-draft',()=>saveFlow());button('save-flow-copy',()=>saveFlow(true));
button('new-flow',async()=>{flowId='';$('flow-name').value='';$('chat-mode').value='continue';applyRecipe({});$('series-bind').hidden=true;await saveDraft(false);notice('Yeni akış hazır. İsim, referans ve promptlarını girip kaydet.');});
$('flow-select').onchange=async()=>{const next=$('flow-select').value;if(flowId!==next&&flowDirty()&&!confirm('Kaydedilmemiş değişiklikler var. Başka akışa geçilsin mi?')){$('flow-select').value=flowId;return;}flowId=next;const flow=state.flows.find(f=>f.id===flowId);$('flow-name').value=flow?.name||'';applyRecipe(flow?.recipe||{});$('chat-mode').value='continue';$('series-bind').hidden=true;flowStatus();try{await saveDraft(false);}catch(e){notice(e.message,true);}};
$('flow-name').addEventListener('input',()=>{flowStatus();clearTimeout(draftTimer);draftTimer=setTimeout(()=>saveDraft(false).catch(e=>notice(e.message,true)),700);});
button('select-ready',()=>{selected=new Set(state.accounts.filter(a=>a.state==='ready').map(a=>a.id));render();});
$('chat-mode').onchange=()=>{$('series-bind').hidden=$('chat-mode').value!=='bind';};
button('start',async()=>{
 if(!state.queue_handoffs)throw Error('Seri üretim güncellemesini etkinleştirmek için Merkez’i yeniden açın.');
 if(!flowId||flowDirty())throw Error('Önce akışına isim verip Akışı kaydet düğmesine bas.');
 const mode=$('chat-mode').value;
 const request={flow_id:flowId,new_chat:mode==='new',production_mode:'same_chat',account_ids:[...selected]};
 if(mode==='bind'){
  request.chat_url=$('series-chat').value.trim();
  if(selected.size!==1||!request.chat_url)throw Error('Sohbeti bağlamak için tek hesap ve Meta sohbet adresini girin.');
  request.existing_step=$('series-step').value;
 }
 await saveDraft(false);
 const result=await api('/ui/start',request);
 notice(result.runs.length+' hesap için aynı sohbetli seri üretim sıraya alındı.');
});
button('add-account',async()=>{await api('/ui/account',{label:$('account-label').value,email:$('account-email').value});$('account-label').value='';$('account-email').value='';notice('Hesap eklendi. Şimdi profili açıp oturumu doğrulayın.');});
$('accounts-table').onclick=async e=>{const b=e.target.closest('button');if(!b)return;b.disabled=true;try{const result=await api('/ui/'+b.dataset.action,{account_id:b.dataset.id});if(b.dataset.action==='pair'){$('pair-card').hidden=false;$('pair-code').textContent=result.code;}else notice(b.dataset.action==='profile'?'Bu hesaba ait ayrı profil açıldı.':'Oturum kontrolü sıraya alındı.');await refresh();}catch(error){notice(error.message,true);}finally{b.disabled=false;}};
button('copy-pair',async()=>{await navigator.clipboard.writeText($('pair-code').textContent);notice('Eşleştirme kodu kopyalandı.');});
$('runs').onclick=async e=>{const b=e.target.closest('button');if(!b)return;if(b.dataset.control.startsWith('confirm_')&&!confirm('Sohbeti kontrol ettiniz mi? Gönderilmiş seçeneği için mesajın gönderildiği ve yanıtın tamamlandığı doğrulanmış olmalı.'))return;b.disabled=true;try{const result=await api('/ui/control',{run_id:b.dataset.run,action:b.dataset.control});await refresh();notice(b.dataset.control==='retry_media_cleanup'?mediaRetryMessage(result):'İş durumu güncellendi.');}catch(error){notice(error.message,true);}finally{b.disabled=false;}};
button('enroll-start',async()=>{await api('/ui/enroll',{count:Number($('enroll-count').value),domain:$('enroll-domain').value,name:$('enroll-name').value,birthday:$('enroll-birthday').value,auto_identity:$('auto-identity').checked});notice('Hesap hazırlama başladı. Yalnız doğrulanmış oturumlar hazır sayılacak.',false,'enrollment');});
$('enroll-status').onclick=async e=>{const button=e.target.closest('button');if(!button)return;try{await api('/ui/enroll-control',{id:button.dataset.enrollment,action:button.dataset.enrollAction});await refresh();notice('Hesap hazırlama durumu güncellendi.',false,'enrollment');}catch(error){notice(error.message,true);}};
button('settings-save',async()=>{await api('/ui/settings',{production_profiles:Number($('production-profiles').value),download_root:$('download-root').value,archive_root:$('archive-root').value,allow_signup_password:$('allow-signup-password').checked,windows_autostart:$('windows-autostart').checked});notice('Ayarlar kaydedildi.');});
button('audit',async()=>{const result=await api('/ui/audit',{});$('audit-result').textContent=result.total+' arşiv kaydı kontrol edildi. '+result.missing+' dosya eksik veya değişmiş.';});
button('export',async()=>{const result=await api('/ui/export',{});const blob=new Blob(['\ufeff'+result.csv],{type:'text/csv;charset=utf-8'});const url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='MetaAI_Arsiv.csv';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);});
button('stop-all',async()=>{const result=await api('/ui/stop-all',{});notice(result.runs_paused+' üretim işi ve '+result.enrollments_paused+' hesap hazırlama işi durduruldu. Başlamış işlem tamamlanır; sonraki iş başlamaz.');});
button('shutdown',async()=>{if(loaded)await saveDraft(false);await api('/ui/shutdown',{});shutdownStatus();});
void refresh();refreshTimer=setInterval(()=>void refresh(),1000);
