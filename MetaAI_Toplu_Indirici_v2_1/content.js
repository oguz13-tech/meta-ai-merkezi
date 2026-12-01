'use strict';
(()=>{
  if(document.getElementById('metaai-bulk-v21'))return;
  const C=MetaCore,G=MetaGallery,sleep=ms=>new Promise(r=>setTimeout(r,ms));
  const host=document.createElement('div');host.id='metaai-bulk-v21';host.dataset.version=chrome.runtime.getManifest().version;
  host.style.cssText='all:initial;position:fixed;right:14px;bottom:12px;z-index:2147483647;pointer-events:none';
  const shadow=host.attachShadow({mode:'open'});
  shadow.innerHTML=`<style>
    *{box-sizing:border-box} .box{pointer-events:auto;width:350px;max-width:calc(100vw - 24px);max-height:calc(100vh - 24px);overflow:auto;
    border:1px solid #536585;border-radius:14px;background:#121d32;color:#edf3ff;font:12px/1.45 system-ui;box-shadow:0 12px 40px #0008}
    header{display:flex;justify-content:space-between;align-items:center;position:sticky;top:0;background:#1d2c48;padding:12px;z-index:1}
    h2{font-size:14px;margin:0}small{color:#b8c7df} .body{padding:12px}.grid{display:grid;grid-template-columns:1fr 1fr;gap:7px;margin-bottom:10px}
    .counts{display:grid;grid-template-columns:repeat(4,1fr);gap:5px}.counts div{background:#233453;border-radius:7px;text-align:center;padding:7px 2px}
    b{display:block;font-size:18px}button,input,select{font:12px system-ui;color:inherit;background:#253e65;border:1px solid #54749f;border-radius:7px;padding:9px;min-width:0}
    button{cursor:pointer}button:hover{filter:brightness(1.15)}button:disabled{opacity:.45;cursor:wait}.primary{background:#4269e8}.danger{background:#67364c}
    label{display:grid;gap:4px;color:#c1cfe6}input,select{width:100%;background:#101b2e}.status{padding:9px;background:#1d2c48;border-radius:7px;margin:10px 0;overflow-wrap:anywhere}
    #msg{color:#ffd3a1;white-space:pre-line;overflow-wrap:anywhere}#scan,#recent{color:#afc7ed;margin:8px 0;white-space:pre-line}.hidden{display:none}details{margin-top:10px}summary{cursor:pointer}
  </style><section class="box" aria-label="Meta AI Toplu İndirici 2.1"><header><div><h2>⬇ Meta AI Toplu İndirici 2.1</h2><small id="downloadProgress" role="status" title="Bu kütüphanenin kayıtlı indirme geçmişi. Aynı görselin SHA-256 kimliği yalnız bir kez sayılır; tekrar taramada toplam korunur.">Toplam tekil indirilen: 0</small></div><button id="collapse" title="Küçült">−</button></header>
  <div id="body" class="body"><div class="counts"><div title="Aynı görselin farklı bağlantıları dahil bulunan kayıtlar; tekil görsel toplamı değildir."><b id="total">0</b>Bulunan kayıt</div><div title="Başarıyla indirilen farklı görseller. Tekrar tarama ve aynı dosyanın kopyaları sayıyı artırmaz."><b id="completed">0</b>Tekil indirilen</div><div><b id="waiting">0</b>Bekleyen</div><div><b id="failed">0</b>Hata / kontrol</div></div>
  <div id="status" class="status">Kütüphanenizi açın.</div><div class="grid">
  <button id="scanButton">🔎 Yalnız tara</button><button id="testButton">🧪 3 görsel dene</button>
  <button id="allButton" class="primary">⬇ Tara + tümünü indir</button><button id="pauseButton" class="danger">⏸ Duraklat</button>
  <button id="resumeScan">Taramaya kaldığı yerden devam</button><button id="continueButton">Bekleyenleri indir</button></div>
  <div id="scan"></div><div id="msg" role="status"></div><div id="recent"></div>
  <details><summary>Ayarlar ve kurtarma</summary><div class="grid" style="margin-top:10px">
  <label>İndirme alt klasörü<input id="folder" maxlength="55" value="MetaAI_Kutuphanem_v21"></label>
  <label>Dosya öneki<input id="prefix" maxlength="40" value="MetaAI"></label>
  <label>İndirme aralığı<select id="delay"><option value="800">0,8 saniye</option><option value="1500" selected>1,5 saniye</option><option value="3000">3 saniye</option><option value="5000">5 saniye</option><option value="10000">10 saniye</option><option value="30000">30 saniye</option><option value="60000">60 saniye</option></select></label>
  <label>En kısa kenar (piksel)<input id="minEdge" type="number" min="1" max="10000" value="128"></label>
  <button id="saveSettings">Ayarları kaydet</button><button id="retryButton">Hatalıları sıraya al</button>
  <button id="checkFiles">Disk kayıtlarını kontrol et</button><button id="recover">Kontrol kayıtlarını kurtar</button>
  <button id="reportButton">CSV raporu</button><button id="openFolder">İndirmeler klasörü</button>
  <button id="clearButton" class="danger">Listeyi sıfırla</button></div></details>
  <p><small>Yalnız kendi “Oluşturulanlar” kütüphanesindeki görseller taranır. Dosya açılabilirliği, gerçek çözünürlük ve SHA-256 doğrulanır. Kaynağın orijinal dosya olduğu ayrıca garanti edilmez. Video ve erişilemeyen kaynaklar başarılı sayılmaz.</small></p>
  </div></section>`;
  (document.body||document.documentElement).appendChild(host);
  const get=id=>shadow.getElementById(id);
  let running=false,abort=false,scope='',scanId='',statusBusy=false,once=false,currentState,commandBusy=false,refreshBusy=false;
  const say=text=>get('msg').textContent=text;
  const send=async(type,extra={})=>{
    if(!chrome.runtime?.id)throw Error('Eklenti yeniden yüklendi. Bu sekmeyi yenileyin.');
    const response=await chrome.runtime.sendMessage({type,scope,...extra});
    if(!response?.ok)throw Object.assign(Error(response?.error||'Eklenti yanıt vermedi.'),{outcome:response?.outcome});
    return response;
  };
  function checkLibrary(){const lib=G.library();scope=lib.scope;
    if(document.getElementById('metaai-bulk-v2'))throw Error('Eski v2.0 eklentisi de açık. Chrome Uzantılar ekranından eski sürümü kapatıp bu sekmeyi yenileyin.');return lib;}
  async function update(){
    if(statusBusy)return;statusBusy=true;
    try{
      try{scope=G.library().scope;}catch{scope='';}
      const {state}=await send('GET_STATE');currentState=state;
      if(!once){for(const key of ['folder','prefix','delay','minEdge'])get(key).value=String(state.settings[key]);once=true;}
      const total=state.counts.total.toLocaleString('tr-TR'),downloaded=(state.counts.uniqueDownloaded??state.counts.completed).toLocaleString('tr-TR');
      get('total').textContent=total;get('completed').textContent=downloaded;
      get('downloadProgress').textContent=`Toplam tekil indirilen: ${downloaded}`;
      get('waiting').textContent=(state.counts.waiting+state.counts.active).toLocaleString('tr-TR');get('failed').textContent=(state.counts.failed+state.counts.review).toLocaleString('tr-TR');
      const wait=Math.max(0,Math.ceil((state.nextAllowed-Date.now())/1000));
      get('status').textContent=(state.enabled?'● İndirme açık • ':'○ İndirme kapalı • ')+state.lastEvent+(wait>2?` • ${wait} sn bekleme`:'')+(state.counts.duplicate?` • ${state.counts.duplicate} aynı dosya atlandı`:'');
      get('recent').textContent=state.recent.map(x=>`✓ ${x.seq}: ${x.width}×${x.height} • ${Math.round(x.bytes/1024)} KB`).join('\n');
      if(!running&&state.scan?.scope===scope){const s=state.scan;get('scan').textContent=`Tarama: ${s.running?'sürüyor':({'end-observed':'listenin sonu gözlendi',interrupted:'kesildi',paused:'duraklatıldı','test-limit':'3 denemelik test bitti','download-paused':'indirme hatasında durakladı','queue-limit':'liste sınırına ulaşıldı','unresolved-images':'yüklenmeyen kaynaklar var','round-limit':'adım sınırına ulaşıldı','tab-hidden':'sekme görünür değil'}[s.reason]||s.reason||'bekliyor')} • ${s.found} yeni kayıt • ${s.rounds} adım`;
        if(s.reason==='end-observed')get('scan').textContent+='\nHesabın toplamı ayrıca doğrulanmadı.';}
      for(const id of ['scanButton','testButton','allButton','resumeScan','continueButton'])get(id).disabled=running||commandBusy||Boolean(state.scan?.running);
      if(state.failures.length)get('status').title=state.failures.join('\n');
      if(state.run?.refresh)void automaticRefresh(state);
    }catch(e){say(e.message);}finally{statusBusy=false;}
  }
  async function saveSettings(){const response=await send('SET_SETTINGS',{settings:Object.fromEntries(['folder','prefix','delay','minEdge'].map(k=>[k,get(k).value]))});for(const key of ['folder','prefix','delay','minEdge'])get(key).value=String(response.settings[key]);}
  async function cleanupMedia(keys,commandId){
    if(running||commandBusy)throw Error('Başka bir kütüphane işlemi sürüyor.');
    const expectedScope=checkLibrary().scope;commandBusy=true;abort=false;
    const guard=async()=>{
      if(abort||document.visibilityState!=='visible'||G.library().scope!==expectedScope)throw Error('Medya temizliği durdu; sekmeyi açık ve görünür tutun.');
      const {state}=await send('GET_STATE');if(state.enabled||state.halted||state.scan?.running||state.counts.active||state.counts.waiting)throw Error('Medya temizliği duraklatıldı.');
    };
    const scoped=async(type,key)=>{
      const response=await chrome.runtime.sendMessage({type,id:commandId,source_key:key});
      if(!response?.ok)throw Error(response?.error||'Medya temizliği kaydedilemedi.');
      return response;
    };
    const authorize=commandId
      ? async keys=>(await scoped('CENTER_CLEANUP_FILE',keys[0])).authorized?[keys[0]]:[]
      : async keys=>(await send('CLEANUP_CANDIDATES',{keys})).keys;
    const verified=commandId?async key=>scoped('CENTER_CLEANUP_RECEIPT',key):undefined;
    try{return await MetaMediaCleanup.run(keys,{guard,authorize,verified,scoped:Boolean(commandId),
      progress:(count,total)=>say(`Medya temizleniyor: ${count} / ${total}. İndirilen dosyalar korunuyor.`)});}
    finally{commandBusy=false;}
  }
  async function automaticRefresh(state){
    const request=state.run?.refresh;
    if(refreshBusy||running||commandBusy||!request||!scope||request.scope!==scope||!state.enabled||state.halted||document.visibilityState!=='visible'||Date.now()<Math.max(request.notBefore||0,state.nextAllowed||0))return;
    refreshBusy=true;
    try{await runScan('download',false,true,request.id);}finally{refreshBusy=false;}
  }
  async function runScan(mode,resume=false,managed=false,refreshId='',options={}){
    if(running||commandBusy)return;commandBusy=true;abort=false;
    let reason='interrupted';
    try{
      const lib=checkLibrary(),container=lib.container,target=G.scrollContainer(container),initialScope=scope;
      if(!managed)await saveSettings();
      const oldPosition=resume&&currentState?.scan?.scope===scope?currentState.scan.position:0;
      const included=Array.isArray(options.include_keys)?new Set(options.include_keys):null;
      ({scanId}=await send('BEGIN_SCAN',{mode,managed:managed&&!refreshId,baseline:options.baseline===true,
        excludeKeys:options.exclude_keys||[],...(included?{includeKeys:[...included]}:{}),...(refreshId?{refreshId}:{})}));running=true;
      target.scrollTop=oldPosition;const discovered=new Map();
      let rounds=0,lastNewAt=Date.now(),lastHeight=target.scrollHeight,unresolved=0;
      say(refreshId?'Kalanların bağlantıları otomatik yenileniyor; kayıtlı görseller tekrar indirilmeyecek.':mode==='scan'?'Yalnız tarama: dosya indirilmeyecek.':'Görseller doğrulanıp indirme sırasına alınıyor.');
      while(!abort&&rounds<3500){
        if(document.visibilityState!=='visible'){reason='tab-hidden';break;}
        if(!container.isConnected||G.library().scope!==initialScope)throw Error('Kütüphane görünümü değişti; tarama kesildi.');
        rounds++;let found=G.collect(container);unresolved=found.unresolved;
        const changes=found.items.filter(item=>{const key=C.identity(item.url),old=discovered.get(key);if(included&&!included.has(key)||old===item.url)return false;discovered.set(key,item.url);return true;});
        let added=0,rejected=0;
        for(let i=0;i<changes.length&&!abort;i+=120){const response=await send('ADD_MEDIA',{scanId,items:changes.slice(i,i+120)});added+=response.added;rejected+=response.rejected;}
        if(rejected){reason='queue-limit';break;}
        if(changes.length||added||target.scrollHeight!==lastHeight)lastNewAt=Date.now();lastHeight=target.scrollHeight;
        await send('SCAN_PROGRESS',{scanId,position:target.scrollTop,rounds,unresolved});
        get('scan').textContent=`Tarama sürüyor • ${discovered.size} farklı kaynak • ${rounds} adım`+(unresolved?` • ${unresolved} kaynak yükleniyor`:'');
        if(mode!=='scan'){const {state}=await send('GET_STATE');if(state.halted){reason='download-paused';break;}if(mode==='test'&&state.budget===0){reason='test-limit';break;}}
        const atBottom=target.scrollTop+target.clientHeight>=target.scrollHeight-12;
        if(included&&discovered.size===included.size){reason='end-observed';break;}
        if(atBottom&&Date.now()-lastNewAt>=15000){reason=unresolved?'unresolved-images':'end-observed';break;}
        // Give late-loading images a chance before scrolling past them.
        if(unresolved){for(let i=0;i<10&&!abort;i++){await sleep(300);if(G.collect(container).unresolved===0)break;}}
        const previous=target.scrollTop;
        target.scrollTop=Math.min(target.scrollTop+Math.max(120,target.clientHeight*0.60),target.scrollHeight);
        await sleep(atBottom?900:650);
        if(rounds%4===0)await update();
        if(previous===target.scrollTop&&!atBottom&&Date.now()-lastNewAt>20000){reason='scroll-stalled';break;}
      }
      if(abort)reason='paused';else if(rounds>=3500)reason='round-limit';
      try{await send('END_SCAN',{scanId,reason});}catch(e){if(!abort)throw e;}
      if(reason==='end-observed')say('Listenin sonu 15 saniye boyunca değişmedi. Bulunan kaynaklar kaydedildi; hesabın toplam görsel sayısı ayrıca doğrulanmadı.');
      else if(reason==='test-limit')say('3 denemelik test bitti. Dosyaların açıldığını, boyutunu ve doğru görseller olduğunu kontrol edin.');
      else say('Tarama tamamlanmadı: '+reason+'. Kayıtlar korundu; devam edebilirsiniz.');
      const excluded=new Set(options.exclude_keys||[]),keys=[...discovered.keys()].filter(key=>!excluded.has(key));
      return {scan_reason:reason,source_keys:keys,scope,empty_confirmed:keys.length===0&&(discovered.size>0||/no creations yet|no images yet|henüz.{0,40}(?:oluştur|görsel)|oluşturduğun.{0,30}burada/i.test(lib.container.innerText))};
    }catch(e){say(e.message);if(scanId)try{await send('END_SCAN',{scanId,reason:'error'});}catch{} return {scan_reason:'error',source_keys:[],scope,error:e.message,outcome:e.outcome};}
    finally{running=false;commandBusy=false;scanId='';await update();}
  }
  const action=fn=>async()=>{if(commandBusy)return;commandBusy=true;try{checkLibrary();await fn();}catch(e){say(e.message);}finally{commandBusy=false;await update();}};
  get('scanButton').onclick=()=>void runScan('scan');get('testButton').onclick=()=>void runScan('test');get('allButton').onclick=()=>void runScan('download');
  get('resumeScan').onclick=()=>void runScan('scan',true);
  get('continueButton').onclick=action(async()=>{await saveSettings();await send('START');say('Bekleyen indirmeler devam ediyor.');});
  get('pauseButton').onclick=async()=>{abort=true;try{await send('PAUSE');say('Duraklatıldı; başlamış dosyalar tamamlanabilir.');}catch(e){say(e.message);}await update();};
  get('saveSettings').onclick=action(async()=>{await saveSettings();say('Ayarlar kaydedildi.');});
  get('retryButton').onclick=action(async()=>{const r=await send('RETRY_FAILED');say(`${r.retried} kayıt sıraya alındı. Eski bağlantıları yenilemek için Tara + tümünü indir kullanın.`);});
  get('checkFiles').onclick=action(async()=>{await send('RECONCILE');const r=await send('CHECK_FILES');say(`${r.missing} dosya/kayıt kontrol gerektiriyor. Chrome dosya kontrolü gecikmeli olabilir; diskte de kontrol edin.`);});
  get('recover').onclick=action(async()=>{if(!confirm('Kontrol gerektiren kayıtların dosyalarını diskte kontrol ettiniz mi? Yeniden sıraya almak kopya indirmeye yol açabilir.'))return;const r=await send('RECOVER_REVIEW');say(`${r.recovered} kayıt sıraya alındı.`);});
  get('clearButton').onclick=action(async()=>{if(!confirm('Kuyruk listesi sıfırlansın mı? Başarılı indirmelerin kalıcı geçmişi ve diskteki dosyalar korunur; aynı görseller tekrar indirilmez.'))return;await send('CLEAR_HISTORY');say('Liste sıfırlandı. Kalıcı indirme geçmişi ve dosyalar korundu.');});
  get('openFolder').onclick=action(()=>send('OPEN_FOLDER'));
  get('reportButton').onclick=action(async()=>{const {items}=await send('GET_REPORT');const keys=['no','status','width','height','bytes','sha256','filename','attempts','error'];
    const blob=new Blob(['\ufeff',[keys.map(C.csv).join(';'),...items.map(x=>keys.map(k=>C.csv(x[k])).join(';'))].join('\r\n')],{type:'text/csv;charset=utf-8'});
    const url=URL.createObjectURL(blob),a=document.createElement('a');a.href=url;a.download='MetaAI_Dogrulama_Raporu.csv';document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),10000);
    say('Rapor indirildi. Geçici erişim bağlantıları rapora eklenmedi.');});
  get('collapse').onclick=()=>{const hidden=get('body').classList.toggle('hidden');get('collapse').textContent=hidden?'+':'−';};
  setInterval(()=>void update(),2200);void update();
  document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible')void update();});
  globalThis.MetaCenterArchive=async(options={})=>{
    const link=await chrome.runtime.sendMessage({type:'CENTER_LINK'});if(link?.accountId)globalThis.__metaCenterAccount=link.accountId;
    globalThis.__metaCenterRun=options.run_id||'';
    if(running||commandBusy)throw Error('Başka bir kütüphane işlemi sürüyor.');
    checkLibrary();
    // Baseline records identities only. Old failures and old queues belong to
    // their original run and must never start downloading under this flow.
    const included=Array.isArray(options.include_keys)?options.include_keys:null;
    if(included?.length===0)return {outcome:'ok',scan_reason:'end-observed',source_keys:[],empty_confirmed:true};
    if(!options.baseline){await send('RECONCILE');await send('CHECK_FILES');await send('RETRY_FAILED',included?{keys:included}:{});}
    const result=await runScan(options.baseline?'scan':'download',false,true,'',options);
    const initial=(await send('GET_STATE')).state;
    if(result?.outcome==='storage_wait'||initial.storageWait)return {...result,outcome:'storage_wait',detail:result?.error||initial.storageWait};
    if(result?.scan_reason!=='end-observed')return {...result,outcome:'error',detail:result?.error||'Kütüphane taraması bitmedi: '+result?.scan_reason};
    if(options.baseline)return {outcome:'ok',baseline_only:true,...result};
    const deadline=Date.now()+900000;
    while(Date.now()<deadline){
      await send('RECONCILE');const {state}=await send('GET_STATE');
      if(state.storageWait)return {...result,outcome:'storage_wait',detail:state.storageWait};
      if(state.halted)return {outcome:'error',detail:state.lastEvent,...result};
      if(included){
        const {items}=await send('GET_REPORT',{keys:included});
        if(!items.some(item=>['waiting',...C.ACTIVE].includes(item.status))){
          return items.some(item=>['failed','review'].includes(item.status))
            ?{outcome:'error',detail:'Bu sohbet turunun bazı indirmeleri doğrulanamadı.',...result}
            :{outcome:'ok',...result};
        }
      }else if(!state.counts.active&&!state.counts.waiting){
        if(state.counts.failed||state.counts.review)return {outcome:'error',detail:'Eksik veya kontrol gerektiren indirmeler var.',...result};
        return {outcome:'ok',...result};
      }
      await sleep(600);
    }
    return {outcome:'error',detail:'İndirme kuyruğu 15 dakikada doğrulanamadı.',...result};
  };
  globalThis.MetaCenterCleanup=async(options={},commandId)=>{
    const link=await chrome.runtime.sendMessage({type:'CENTER_LINK'});
    if(!link?.accountId||!options.run_id)throw Error('Merkez temizlik hesabı doğrulanamadı.');
    globalThis.__metaCenterAccount=link.accountId;globalThis.__metaCenterRun=options.run_id;checkLibrary();
    if(options.scoped_cleanup===true&&!commandId)throw Error('Medya temizliği komutu doğrulanamadı.');
    return cleanupMedia(options.source_keys||[],options.scoped_cleanup===true?commandId:undefined);
  };
})();
