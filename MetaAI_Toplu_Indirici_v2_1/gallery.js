'use strict';
((root)=>{
  const C=MetaCore;
  function library(){
    if(!['meta.ai','www.meta.ai'].includes(location.hostname)||location.pathname.replace(/\/$/,'')!=='/create')throw Error('Meta AI → Medya → Oluşturulanlar sayfasını açın.');
    const heading=[...document.querySelectorAll('main h1')].find(x=>/^(Oluşturulanlar|Creations|Your creations)$/i.test(x.textContent.trim()));
    if(!heading)throw Error('Kendi oluşturulanlar kütüphaneniz doğrulanamadı. Öneriler veya sohbet ekranında tarama yapılmaz.');
    const container=heading.closest('main[data-scroll-container="true"]')||heading.closest('main');
    if(!container)throw Error('Kütüphane alanı bulunamadı.');
    const nav=document.querySelector('nav');
    const profile=(nav?.innerText||'').split('\n').map(x=>x.trim()).filter(Boolean).at(-1)||'hesap';
    return {container,scope:location.hostname.replace(/^www\./,'')+'/create|'+(globalThis.__metaCenterAccount?'center:'+globalThis.__metaCenterAccount+(globalThis.__metaCenterRun?'|run:'+globalThis.__metaCenterRun:''):profile.slice(0,100)),profile};
  }
  function candidate(img,allowChatCdn=false){
    const rendered=img.getBoundingClientRect().width;
    const list=[];
    for(const url of [img.currentSrc,img.getAttribute('src'),img.dataset.src])if(url)list.push({url,width:img.naturalWidth||0});
    list.push(...C.srcset(img.getAttribute('srcset'),rendered));
    const picture=img.closest('picture');if(picture)for(const source of picture.querySelectorAll('source[srcset]'))list.push(...C.srcset(source.srcset,rendered));
    const a=img.closest('a[download]');if(a?.href)list.push({url:a.href,width:Number.MAX_SAFE_INTEGER});
    return list.map(x=>{try{return {...x,url:new URL(x.url,location.href).href};}catch{return null;}})
      .filter(x=>x&&(allowChatCdn?C.goodChatUrl(x.url):C.goodUrl(x.url))).sort((a,b)=>b.width-a.width)[0]||null;
  }
  function collect(container){
    const items=[],seen=new Set();let unresolved=0,video=0;
    const rootRect=container.getBoundingClientRect();
    for(const img of container.querySelectorAll('img[data-testid="generated-image"]')){
      const card=img.closest('[class~="group/media-item"]')||img.parentElement;
      if(card.querySelector('video')){video++;continue;}
      const media=candidate(img);
      if(!media){const r=img.getBoundingClientRect();if(r.width>0&&r.height>0&&r.bottom>rootRect.top&&r.top<rootRect.bottom)unresolved++;continue;}
      const key=C.identity(media.url);if(!seen.has(key)){seen.add(key);items.push(media);}
    }
    return {items,unresolved,video};
  }
  function scrollContainer(container){
    for(let el=container;el;el=el.parentElement)if(el.scrollHeight>el.clientHeight+8&&['auto','scroll','overlay'].includes(getComputedStyle(el).overflowY))return el;
    return container;
  }
  root.MetaGallery={library,candidate,collect,scrollContainer};
})(globalThis);
