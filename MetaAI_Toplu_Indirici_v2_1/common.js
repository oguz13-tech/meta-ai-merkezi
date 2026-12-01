'use strict';
((root) => {
  const META = 'metaai_v21_meta', ITEM = 'metaai_v21_item_';
  const ACTIVE = ['verifying', 'starting', 'active'];
  const DEFAULTS = {folder:'MetaAI_Kutuphanem_v21',prefix:'MetaAI',delay:1500,minEdge:128,maxMB:64};
  function safePart(value, fallback, max = 55) {
    let s=String(value||'').normalize('NFKC').replace(/[\\/:*?"<>|\x00-\x1f]/g,'_')
      .replace(/\.{2,}/g,'_').trim().slice(0,max).replace(/[. ]+$/g,'');
    if (/^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)/i.test(s)) s='_'+s;
    return s && s!=='.' ? s : fallback;
  }
  function goodUrl(s) {
    if(typeof s!=='string'||s.length>6000)return false;
    try {const u=new URL(s),h=u.hostname.toLowerCase();
      return u.protocol==='https:'&&!u.username&&!u.password&&(!u.port||u.port==='443')&&
        (['meta.ai','fbcdn.net','cdninstagram.com'].some(d=>h===d||h.endsWith('.'+d)));
    }catch{return false;}
  }
  function goodChatUrl(s) {
    if(typeof s==='string'&&goodUrl(s)&&/^(?:www\.)?meta\.ai\/images\/(?:cot_logo(?:_static)?|avatars?|spinners?|loading_indicators?)\//i.test(identity(s)))return false;
    if(goodUrl(s))return true;
    if(typeof s!=='string'||s.length>6000)return false;
    try {
      const url=new URL(s);
      return url.origin==='https://cdn.fbsbx.com'&&!url.username&&!url.password&&url.pathname.startsWith('/v/');
    }catch{return false;}
  }
  function identity(url) {
    const u=new URL(url);
    if(u.pathname.endsWith('/_next/image')&&u.searchParams.has('url')) {
      const inner=new URL(u.searchParams.get('url'),u.origin).href;
      if(goodUrl(inner)&&inner!==url)return identity(inner);
    }
    // Preserve unknown query parameters: not every CDN route identifies media by path alone.
    const volatile=/^(?:_nc_.*|oh|oe|ccb|stp|width|height|w|h|quality|q|dpr|fit|format|expires|signature|sig|token)$/i;
    const params=[...u.searchParams].filter(([k])=>!volatile.test(k)).sort(([a,av],[b,bv])=>a.localeCompare(b)||av.localeCompare(bv));
    const query=new URLSearchParams(params).toString();
    return u.hostname.toLowerCase()+u.pathname+(query?'?'+query:'');
  }
  function settings(raw={},current=DEFAULTS) {
    const number=(k,min,max)=>Number.isFinite(Number(raw[k]))?Math.min(max,Math.max(min,Number(raw[k]))):current[k];
    const folder=String(raw.folder??current.folder).split(/[\\/]+/).filter(Boolean).slice(0,5).map(x=>safePart(x,'klasor')).join('/')||DEFAULTS.folder;
    return {folder,prefix:safePart(raw.prefix??current.prefix,'MetaAI',40),
      delay:number('delay',800,60000),minEdge:number('minEdge',1,10000),maxMB:number('maxMB',1,128)};
  }
  function fresh() {return {schema:3,generation:1,nextSeq:1,enabled:false,budget:null,settings:{...DEFAULTS},
    scan:null,run:null,nextAllowed:0,errorStreak:0,lastEvent:'Hazır',updated:Date.now(),legacyCount:0};}
  function srcset(value,renderedWidth=0) {
    return String(value||'').split(/,\s*(?=https?:|\/)/).map(piece=>{
      const m=piece.trim().match(/^(\S+?)(?:\s+(\d+(?:\.\d+)?)(w|x))?$/);
      if(!m)return null;
      return {url:m[1],width:m[3]==='w'?+m[2]:m[3]==='x'?+m[2]*renderedWidth:0};
    }).filter(Boolean);
  }
  function sniff(bytes) {
    const b=bytes instanceof Uint8Array?bytes:new Uint8Array(bytes);
    if(b.length>=3&&b[0]===255&&b[1]===216&&b[2]===255)return {mime:'image/jpeg',ext:'jpg'};
    if(b.length>=8&&[137,80,78,71,13,10,26,10].every((x,i)=>b[i]===x))return {mime:'image/png',ext:'png'};
    const ascii=(s,start=0)=>[...s].every((x,i)=>b[start+i]===x.charCodeAt(0));
    if(b.length>=12&&ascii('RIFF')&&ascii('WEBP',8))return {mime:'image/webp',ext:'webp'};
    if(b.length>=6&&(ascii('GIF87a')||ascii('GIF89a')))return {mime:'image/gif',ext:'gif'};
    if(b.length>=16&&ascii('ftyp',4))for(let offset=8;offset<Math.min(b.length,64);offset+=4)if(ascii('avif',offset)||ascii('avis',offset))return {mime:'image/avif',ext:'avif'};
    return null;
  }
  function csv(v) {let s=String(v??'');if(/^[\s]*[=+@-]/.test(s))s="'"+s;return '"'+s.replace(/"/g,'""')+'"';}
  root.MetaCore={META,ITEM,ACTIVE,DEFAULTS,safePart,goodUrl,goodChatUrl,identity,settings,fresh,srcset,sniff,csv};
  if(typeof module!=='undefined')module.exports=root.MetaCore;
})(globalThis);
