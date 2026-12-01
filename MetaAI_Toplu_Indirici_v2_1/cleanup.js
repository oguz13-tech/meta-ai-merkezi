'use strict';
// Delete through Meta's own card menu, only after a fresh local-file check.
((root)=>{
  const C=MetaCore,G=MetaGallery,sleep=ms=>new Promise(r=>setTimeout(r,ms));
  const visible=el=>el&&el.getClientRects().length&&!el.disabled;
  const label=el=>(el.getAttribute('aria-label')||el.textContent||'').trim();
  const find=(el,selector,re)=>[...el.querySelectorAll(selector)].find(x=>visible(x)&&re.test(label(x)));
  const keyOf=img=>{const media=G.candidate(img);return media?C.identity(media.url):'';};
  async function until(fn,detail,guard){
    const end=Date.now()+10000;
    while(Date.now()<end){await guard();const value=fn();if(value)return value;await sleep(150);}
    throw Error(detail);
  }
  async function remove(img,key,{authorize,guard}){
    const card=img.closest('[class~="group/media-item"]');
    if(!card||card.querySelector('video'))throw Error('Silinecek görsel kartı doğrulanamadı.');
    card.scrollIntoView({block:'center'});
    card.dispatchEvent(new MouseEvent('mouseover',{bubbles:true}));
    card.dispatchEvent(new MouseEvent('mousemove',{bubbles:true}));
    const more=await until(()=>find(card,'button',/^(?:Diğer seçenekler|More options|More)$/i),'Medya kartının seçenekler düğmesi bulunamadı.',guard);
    if(!img.isConnected||keyOf(img)!==key||img.closest('[class~="group/media-item"]')!==card)
      throw Error('Medya kartı değişti; silme durduruldu.');
    if([...document.querySelectorAll('[role="menu"],[role="dialog"],[role="alertdialog"]')].some(visible))
      throw Error('Önce açık Medya menüsünü veya onayını kapatın.');
    // Meta's menu trigger opens on pointerdown, rather than click alone.
    more.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,button:0,pointerType:'mouse',isPrimary:true}));
    more.dispatchEvent(new PointerEvent('pointerup',{bubbles:true,button:0,pointerType:'mouse',isPrimary:true}));
    more.click();
    const menu=await until(()=>{const menus=[...document.querySelectorAll('[role="menu"]')].filter(visible);return menus.length===1&&menus[0];},'Medya kartının tek menüsü doğrulanamadı.',guard);
    const del=find(menu,'[role="menuitem"],button',/^(?:Sil|Delete)$/i);
    if(!del)throw Error('Medya menüsünde Sil seçeneği bulunamadı.');
    await guard();
    if(keyOf(img)!==key||!(await authorize([key])).includes(key))throw Error('Diskte doğrulanmış kopya yok; görsel silinmedi.');
    await guard();if(!img.isConnected||keyOf(img)!==key||!visible(del)||!menu.contains(del)||img.closest('[class~="group/media-item"]')!==card)
      throw Error('Medya kartı veya menüsü değişti; silme durduruldu.');
    del.click();
    // Some Meta versions delete directly; others ask for confirmation.
    await until(()=>{
      if(!img.isConnected||keyOf(img)!==key)return true;
      const dialogs=[...document.querySelectorAll('[role="alertdialog"],[role="dialog"]')].filter(visible);
      if(dialogs.length===1){
        const [dialog]=dialogs;
        const confirm=find(dialog,'button',/^(?:Sil|Delete|Görseli sil|Medyayı sil|Delete image|Delete media)$/i);
        if(confirm){if(/sohbeti sil|konuşmayı sil|delete (?:chat|conversation)/i.test(dialog.textContent))throw Error('Medya yerine sohbet silme isteği görüldü.');return confirm;}
      }
      return false;
    },'Silme sonucu veya onayı doğrulanamadı.',guard).then(async confirm=>{
      if(confirm===true)return;
      await guard();if(!(await authorize([key])).includes(key))throw Error('Silme onayından önce disk kopyası doğrulanamadı.');
      await guard();
      if(!img.isConnected||keyOf(img)!==key||!visible(confirm)||img.closest('[class~="group/media-item"]')!==card)
        throw Error('Medya kartı veya onayı değişti; silme durduruldu.');
      confirm.click();
      await until(()=>!img.isConnected||keyOf(img)!==key,'Görsel Medya listesinden kaldırılmadı.',guard);
    });
  }
  const mediaCard='[class~="group/media-item"]';
  const mediaImage='img[data-testid="generated-image"]';
  const dialogs='[role="alertdialog"],[role="dialog"]';
  const overlays=()=>[...document.querySelectorAll(dialogs+', [role="menu"]')].filter(visible);
  const mediaCards=container=>[...container.querySelectorAll(mediaImage)].map(img=>{
    const card=img.closest(mediaCard),media=G.candidate(img,true);
    return card&&container.contains(card)&&!card.querySelector('video')&&media&&{img,card,key:C.identity(media.url)};
  }).filter(Boolean);
  const scopedKey=key=>typeof key==='string'&&key.length<=6000&&
    C.goodChatUrl('https://'+key)&&C.identity('https://'+key)===key;
  const statusMessages=()=>new Map([...document.querySelectorAll('[role="status"],[aria-live],[data-sonner-toast]')].filter(visible).map(el=>[el,label(el)]));
  const deletionNotice=before=>[...statusMessages()].some(([el,msg])=>before.get(el)!==msg&&
    /^(?:(?:image|media|creation)(?: was| successfully)? deleted|(?:görsel|medya)(?: başarıyla)? silindi)[.!]?$/i.test(msg));
  const emptyMedia=container=>/no creations yet|no images yet|henüz.{0,40}(?:oluştur|görsel)|oluşturduğun.{0,30}burada/i.test(container.innerText||'');
  function exactCard(container,media){
    const matches=mediaCards(container).filter(item=>item.key===media.key);
    return matches.length===1&&matches[0].card===media.card&&matches[0].img===media.img;
  }
  async function removeScoped(container,target,media,{authorize,guard}){
    const {img,card,key}=media;
    if(overlays().length)throw Error('Açık Medya menüsü veya görüntüleyicisi var.');
    if(!exactCard(container,media)||!(await authorize([key])).includes(key))
      throw Error('Medya kimliği veya diskteki doğrulanmış kopya bulunamadı.');
    card.scrollIntoView({block:'nearest'});
    card.dispatchEvent(new MouseEvent('mouseover',{bubbles:true}));
    card.dispatchEvent(new MouseEvent('mousemove',{bubbles:true}));
    const more=await until(()=>find(card,'button',/^(?:Diğer seçenekler|More options|More)$/i),'Medya kartının seçenekleri bulunamadı.',guard);
    if(!exactCard(container,media))throw Error('Medya kartı değişti.');
    more.dispatchEvent(new PointerEvent('pointerdown',{bubbles:true,button:0,pointerType:'mouse',isPrimary:true}));
    more.dispatchEvent(new PointerEvent('pointerup',{bubbles:true,button:0,pointerType:'mouse',isPrimary:true}));
    await sleep(100);await guard();
    if(!exactCard(container,media))throw Error('Medya kartı değişti.');
    if(!overlays().length)more.click();
    const menu=await until(()=>{
      const open=overlays();
      return open.length===1&&open[0].matches('[role="menu"]')&&open[0];
    },'Bu görselin Medya menüsü doğrulanamadı.',guard);
    const del=find(menu,'[role="menuitem"],button',/^(?:Sil|Delete)$/i);
    if(!del||!exactCard(container,media)||!(await authorize([key])).includes(key))
      throw Error('Görsel silme işlemi veya yerel kopya doğrulanamadı.');
    await guard();
    if(!exactCard(container,media)||!visible(del))throw Error('Medya kartı veya silme menüsü değişti.');
    const anchors=mediaCards(container).filter(item=>item.key!==key);
    const notices=statusMessages(),scrollTop=target.scrollTop,cardHeight=card.getBoundingClientRect().height;
    del.click();
    const phase=await until(()=>{
      if(!card.isConnected)return 'removed';
      const open=overlays();
      if(open.length!==1||!open[0].matches(dialogs))return null;
      const dialog=open[0],copy=[dialog.getAttribute('aria-label'),dialog.textContent].filter(Boolean).join(' ');
      if(/sohbet|konuşma|chat|conversation/i.test(copy))throw Error('Sohbet silme onayı reddedildi.');
      if(!/medya|görsel|resim|media|image|creation/i.test(copy))throw Error('Silme onayı bu görsele bağlanamadı.');
      return find(dialog,'button',/^(?:Sil|Delete|Görseli sil|Medyayı sil|Delete image|Delete media|Delete creation)$/i);
    },'Medya silme işlemi yanıt vermedi.',guard);
    if(phase!=='removed'){
      if(!exactCard(container,media)||!(await authorize([key])).includes(key))
        throw Error('Silme onayından hemen önce görsel ve arşiv kopyası doğrulanamadı.');
      await guard();
      if(!exactCard(container,media)||!visible(phase))throw Error('Medya silme onayı değişti.');
      phase.click();
    }
    let stableAt=0;
    await until(()=>{
      if(G.library().container!==container||card.isConnected||overlays().length)return null;
      const cards=mediaCards(container);
      if(cards.some(item=>item.key===key))return null;
      const originalVisit=Math.abs(target.scrollTop-scrollTop)<=Math.max(64,cardHeight+32);
      const neighborIntact=anchors.some(other=>cards.some(item=>item.key===other.key&&item.card===other.card));
      if(!deletionNotice(notices)&&!(originalVisit&&(neighborIntact||!cards.length&&emptyMedia(container)))){
        stableAt=0;return null;
      }
      if(!stableAt)stableAt=Date.now();
      return Date.now()-stableAt>=400;
    },'Görselin Medya’dan kaldırıldığı doğrulanamadı.',guard);
  }
  async function runScoped(keys,options){
    const requested=[...new Set(keys)];
    if(!requested.length||requested.length>180||!requested.every(scopedKey))throw Error('Temizlenecek Medya kimliği geçersiz.');
    if(typeof options.verified!=='function')throw Error('Kalıcı temizlik kaydı hazır değil.');
    const {container}=G.library(),target=G.scrollContainer(container);
    const removed=new Set(),attempted=new Set(),details=[];
    // Only recent, already-rendered media windows; no collection or end-of-gallery scan.
    target.scrollTop=0;
    for(let step=0;step<8&&!overlays().length;step++){
      await options.guard();
      if(G.library().container!==container)break;
      if(step===0&&!mediaCards(container).some(item=>requested.includes(item.key))){
        const readyBy=Date.now()+2000;
        while(Date.now()<readyBy&&!mediaCards(container).some(item=>requested.includes(item.key))){
          await sleep(250);await options.guard();
        }
      }
      while(!overlays().length){
        const matches=mediaCards(container).filter(item=>requested.includes(item.key)&&!attempted.has(item.key));
        if(!matches.length)break;
        const media=matches[0];attempted.add(media.key);
        if(matches.filter(item=>item.key===media.key).length!==1){
          details.push('Birden çok kartta aynı Medya kimliği görüldü.');continue;
        }
        try{
          await removeScoped(container,target,media,options);
          removed.add(media.key);
          await options.verified(media.key);
        }catch(error){details.push(String(error.message||error));}
        options.progress?.(removed.size,requested.length);
      }
      if(removed.size===requested.length||overlays().length||target.scrollTop+target.clientHeight>=target.scrollHeight-12)break;
      target.scrollTop+=Math.max(120,Math.floor(target.clientHeight*.65));
      await sleep(500);
    }
    const complete=removed.size===requested.length&&details.length===0;
    return {outcome:complete?'ok':'error',cleanup_complete:complete,removed_keys:[...removed],absent_keys:[],
      source_keys:requested,detail:complete?'':details[0]||'Hedef Medya kartı görülemedi; temizlik bekliyor.'};
  }
  async function run(keys,options){
    if(options.scoped)return runScoped(keys,options);
    const requested=new Set(keys),removed=new Set(),seen=new Set();
    const {container}=G.library(),target=G.scrollContainer(container);
    if(document.querySelector('[role="dialog"],[role="menu"]'))throw Error('Önce açık Medya menüsünü veya görüntüleyicisini kapatın.');
    target.scrollTop=0;let lastNew=Date.now(),rounds=0;
    while(rounds++ < 3500 + removed.size){
      await options.guard();G.library();
      const images=[...container.querySelectorAll('img[data-testid="generated-image"]')];let changed=false;
      for(const img of images){
        const key=keyOf(img);if(key&&!seen.has(key)){seen.add(key);lastNew=Date.now();}
        if(!key||!requested.has(key))continue;
        if(removed.has(key))throw Error('Silinen görsel Medya listesinde tekrar göründü.');
        await remove(img,key,options);removed.add(key);changed=true;lastNew=Date.now();
        options.progress?.(removed.size,requested.size);break;
      }
      if(changed){
        if(removed.size===requested.size)return {outcome:'ok',cleanup_complete:true,removed_keys:[...removed],absent_keys:[],source_keys:[...requested]};
        await sleep(350);continue;
      }
      const atBottom=target.scrollTop+target.clientHeight>=target.scrollHeight-12;
      if(atBottom&&Date.now()-lastNew>=15000){
        if(G.collect(container).unresolved)throw Error('Yüklenmeyen medya kaynakları var; silme kontrolü tamamlanamadı.');
        return {outcome:'ok',cleanup_complete:true,removed_keys:[...removed],absent_keys:[...requested].filter(k=>!seen.has(k)),source_keys:[...requested]};
      }
      target.scrollTop=Math.min(target.scrollTop+Math.max(120,target.clientHeight*.6),target.scrollHeight);
      await sleep(atBottom?900:650);
    }
    throw Error('Medya temizliği adım sınırında durdu.');
  }
  root.MetaMediaCleanup={run};
})(globalThis);
