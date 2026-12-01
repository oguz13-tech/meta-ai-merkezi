'use strict';
(()=>{
  if(globalThis.__metaCenterProduction==='20261201-account-check')return;globalThis.__metaCenterProduction='20261201-account-check';
  let editAttachment=null;
  const pendingEditDownloads=new Map();
  const active=new Map(),sleep=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const visible=element=>Boolean(element&&element.isConnected&&element.getClientRects().length&&getComputedStyle(element).visibility!=='hidden');
  const first=selectors=>{for(const s of selectors){const e=[...document.querySelectorAll(s)].find(visible);if(e)return e;}return null;};
  const send=async(type,data={})=>{const result=await chrome.runtime.sendMessage({type,...data});if(!result?.ok)throw Object.assign(Error(result?.error||'Merkez eklenti yanıtı yok.'),{outcome:result?.outcome});return result;};
  const composer=()=>first(['[data-testid="composer-input"][contenteditable="true"]','main [contenteditable="true"][role="textbox"]','main [contenteditable="true"]','main textarea','textarea[placeholder]','[role="textbox"][contenteditable="true"]']);
  const text=e=>(e?.innerText||e?.textContent||'').trim();
  function editorValue(element){
    if(!element?.isContentEditable)return String(element?.value||'').trim();
    const read=node=>{
      if(node.nodeType===Node.TEXT_NODE)return node.textContent;
      if(node.nodeType!==Node.ELEMENT_NODE||node.getAttribute('contenteditable')==='false')return '';
      if(node.tagName==='BR')return '\n';
      return [...node.childNodes].map(read).join('')+(/^(?:P|DIV|LI)$/.test(node.tagName)?'\n':'');
    };
    return read(element).trim();
  }
  const name=e=>(e.getAttribute('aria-label')||e.getAttribute('title')||e.textContent||'').replace(/İ/g,'I').replace(/\s+/g,' ').trim();
  const button=regex=>[...document.querySelectorAll('button,[role="button"],input[type="submit"],a')].find(e=>visible(e)&&!e.disabled&&e.getAttribute('aria-disabled')!=='true'&&regex.test(name(e)||e.value||''));
  function providerNotices(){
    return [...document.querySelectorAll('[role="alert"],[role="status"],[role="dialog"],main h1,main h2')]
      .filter(node=>visible(node)&&!node.closest('[data-message-id]')).map(text);
  }
  function quotaStatus(message){
    const line=message.toLowerCase().replace(/[’‘]/g,"'").trim();
    const count=line.match(/\b(\d+) image generations? (?:remaining|left)\b|\b(\d+) görsel üretim hakkı(?:nız)? (?:kaldı|var)\b/);
    if(count)return Number(count[1]??count[2])===0?'blocked':'open';
    if(/^(?:image generation (?:quota (?:has )?reset|is available again)|görsel üretim (?:kotası yenilendi|yeniden kullanılabilir))[.!]?$/i.test(line))return 'open';
    return 'unknown';
  }
  function problem(ignoreQuota=false){
    const notices=providerNotices(),region=notices.join('\n');
    if(/confirm (?:that )?you(?:'|’)re human|verify (?:that )?you(?:'|’)re human|insan olduğunuzu|insan olduğunu|captcha|güvenlik kontrolü/i.test(region)||first(['iframe[src*="recaptcha"]','iframe[src*="hcaptcha"]','form[action*="checkpoint"]']))return {outcome:'challenge',detail:'İnsan doğrulaması gerekli. Profil açık bırakıldı.'};
    const quota=notices.find(message=>quotaStatus(message)==='blocked'||exhaustedImageQuota(message)||
      /(?:you.ve reached|you have reached).{0,90}(?:daily|image|generation|usage).{0,30}limit|(?:daily|monthly) (?:image )?limit reached|günlük.{0,40}(?:sınırına|kotan).{0,30}(?:ulaşt|dol)/i.test(message));
    if(!ignoreQuota&&quota)return {outcome:'quota',detail:quota.slice(0,600)};
    return null;
  }
  function authenticated(){
    const login=button(/^(?:log in|sign in|giriş yap|oturum aç)(?:\s|$)/i);
    const identity=first(['nav [data-testid="user-menu-button"]','nav [aria-label*="profile" i]','nav [aria-label*="profil" i]','nav a[href*="profile"]','nav [data-testid*="profile" i]','button[aria-label*="account menu" i]']);
    return Boolean(composer()&&identity&&!login);
  }
  async function checkAccount(command){
    const end=Date.now()+8000;
    while(Date.now()<end&&!authenticated()&&!problem(true)){
      if(button(/^(?:log in|sign in|giriş yap|oturum aç)(?:\s|$)/i))break;
      await sleep(250);
    }
    const blocked=problem(),session=authenticated();
    if(blocked?.outcome==='challenge')return blocked;
    if(blocked?.outcome==='quota')return {...blocked,session_confirmed:session,quota_status:'blocked'};
    if(!session){
      const required=Boolean(button(/^(?:log in|sign in|giriş yap|oturum aç)(?:\s|$)/i))||location.hostname==='auth.meta.com';
      return {outcome:required?'session_required':'error',quota_status:'unknown',detail:'Meta oturumu doğrulanamadı.'};
    }
    const quota=providerNotices().find(message=>quotaStatus(message)==='open');
    const room=command.payload.chat_url;
    let chatConfirmed;
    if(room){
      try{await until(()=>seriesRoom(location.href)===seriesRoom(room)
        && (messages('user').length||messages('assistant').length),8000,true);chatConfirmed=true;}
      catch{chatConfirmed=false;}
    }
    return {outcome:'ok',session_confirmed:true,quota_status:quota?'open':'unknown',
      ...(room?{chat_confirmed:chatConfirmed,chat_url:location.href}:{}),
      detail:quota?quota.slice(0,500):'Meta oturumu doğrulandı. Görsel kotası bilgisi görünmüyor.'};
  }
  function fill(element,value){
    if(element.type==='password')throw Error('Parola adımı otomatik doldurulmaz.');
    element.focus();
    if(element.isContentEditable)return (async()=>{
      const range=document.createRange();range.selectNodeContents(element);
      const attachments=[...element.querySelectorAll('[data-lexical-decorator="true"][contenteditable="false"]')];
      if(attachments.length)range.setStartAfter(attachments.at(-1));
      const selection=getSelection();selection.removeAllRanges();selection.addRange(range);
      // Lexical reads its editor selection on paste. Let the DOM selectionchange
      // reach the editor before asking it to replace the selected text.
      await sleep(80);
      const selectedLength=selection.toString().length;
      const clipboard=new DataTransfer();clipboard.setData('text/plain',value);
      const handled=!element.dispatchEvent(new ClipboardEvent('paste',{clipboardData:clipboard,bubbles:true,cancelable:true}));
      if(!handled){const lines=value.split(/\r\n|\r|\n/);for(let i=0;i<lines.length;i++){if(i)document.execCommand('insertLineBreak',false);if(lines[i])document.execCommand('insertText',false,lines[i]);}}
      return {paste_handled:handled,selected_length:selectedLength};
    })();
    else{const proto=element.tagName==='TEXTAREA'?HTMLTextAreaElement.prototype:element.tagName==='SELECT'?HTMLSelectElement.prototype:HTMLInputElement.prototype;Object.getOwnPropertyDescriptor(proto,'value').set.call(element,value);element.dispatchEvent(new Event('input',{bubbles:true}));element.dispatchEvent(new Event('change',{bubbles:true}));}
  }
  async function until(fn,timeout=30000,ignoreQuota=false){const end=Date.now()+timeout;while(Date.now()<end){const result=fn();if(result)return result;const p=problem(ignoreQuota);if(p)throw Object.assign(Error(p.detail),p);await sleep(250);}throw Error('Beklenen sayfa öğesi zamanında hazır olmadı.');}
  function messages(role){
    const selectors=role==='user'?['[data-message-role="user"]','[data-message-author-role="user"]','[data-testid="user-message"]','[data-testid="message-user"]']:['[data-testid="assistant-message"]','[data-message-role="assistant"]','[data-message-author-role="assistant"]','[data-testid="message-assistant"]'];
    for(const selector of selectors){const found=[...document.querySelectorAll(selector)].filter(visible);if(found.length)return role==='user'?found.map(e=>e.querySelector('[data-message-type="user"] [data-slot="text"]')||e):found;}return [];
  }
  let seriesAttachment=null;
  const seriesRoom=url=>String(url||'').match(/^https:\/\/(?:www\.)?meta\.ai\/(?:prompt|chat)\/([A-Za-z0-9_-]+)\/?$/)?.[1];
  const exactPrompt=value=>value.replace(/\r\n?/g,'\n').trim();
  function seriesAttached(command){
    const previews=editPreviews(),image=previews[0];
    return previews.length===1&&seriesAttachment?.run===command.payload.run_id&&
      seriesAttachment.sha===command.payload.reference_id&&seriesAttachment.src===(image.currentSrc||image.getAttribute('src'));
  }
  function imageKeys(root=document.querySelector('main')||document){
    const keys=new Set();
    for(const image of root.querySelectorAll('img[data-testid="generated-image"],img[data-testid="ur-image-tile"],img[src*="fbcdn"],img[src*="scontent"]')){
      try{
        const declared=image.getAttribute('src')||image.dataset.src;
        const src=[declared?new URL(declared,location.href).href:'',image.currentSrc].find(s=>s&&/^https:\/\//.test(s)&&(!globalThis.MetaCore||MetaCore.goodUrl(s)));
        if(src)keys.add(globalThis.MetaCore?MetaCore.identity(src):src);
      }catch{}
    }
    return keys;
  }
  function protectedAttachments(){
    if(!globalThis.MetaCore)return [];
    const roots=new Set(messages('user').map(node=>node.closest('[data-message-id],[data-message-role="user"]')||node));
    const keys=new Set();
    for(const root of roots)for(const image of root.querySelectorAll('img')){
      const urls=[image.currentSrc,image.getAttribute('src'),image.dataset.src,image.closest('a[download]')?.href,
        globalThis.MetaGallery?.candidate(image,true)?.url,...MetaCore.srcset(image.getAttribute('srcset')).map(item=>item.url)];
      for(const raw of urls){
        if(!raw)continue;
        try{const url=new URL(raw,location.href).href;if(MetaCore.goodChatUrl(url))keys.add(MetaCore.identity(url));}catch{}
      }
    }
    return [...keys].slice(0,1000);
  }
  function editPreviews(){
    const editor=composer();
    const container=editor?.closest('form,[data-testid="composer"]')||editor?.closest('main')||editor;
    if(!container)return [];
    // Attachment buttons, their skeletons and empty file inputs are present even on a new conversation.
    const selector='[data-lexical-decorator="true"] img,img[src^="blob:"],img[data-testid*="attachment" i],'+
      '[data-testid*="attachment" i] img,img[alt*="attachment" i],img[alt*="yükle" i]';
    return [...container.querySelectorAll(selector)].filter(image=>{
      const source=image.currentSrc||image.getAttribute('src');
      return visible(image)&&source&&!image.closest('[data-testid*="add-attachment" i],[data-testid*="skeleton" i],'+
        '[data-testid*="attachment-menu" i],[role="menu"],nav');
    });
  }
  function editDraft(editor){
    const draft=editorValue(editor);
    // Lexical can leave a zero-width caret filler in an otherwise empty editor.
    return /^[\s\u200b\u2060\ufeff]*$/u.test(draft)?'':draft;
  }
  function editHomeStatus(){
    const editor=composer(),draft=editDraft(editor),previews=editPreviews();
    return {home:location.pathname==='/',composer:!!editor,users:messages('user').length,
      assistants:messages('assistant').length,draft_length:draft.length,previews:previews.length};
  }
  function emptyEditHome(status){
    return status.home&&status.composer&&!status.users&&!status.assistants&&!status.draft_length&&!status.previews;
  }
  async function editFileInput(file){
    const editor=composer();
    const scope=editor?.closest('form,[data-testid="composer"]')||editor?.closest('main')||editor;
    const extension='.'+file.name.split('.').pop().toLowerCase();
    function findInput(root){
      const inputs=[...root.querySelectorAll('input[type="file"]:not(:disabled)')];
      const matching=inputs.filter(input=>{
        const accept=input.accept.toLowerCase().split(',').map(value=>value.trim());
        return accept.some(value=>value==='image/*'||value===file.type.toLowerCase()||value===extension);
      });
      const eligible=matching.length?matching:inputs.filter(input=>!input.accept.trim()||input.accept.trim()==='*/*');
      if(eligible.length>1)throw Error('Birden fazla uygun dosya giriş alanı var; görsel eklenmedi.');
      return eligible[0];
    }
    // Hidden file inputs are normal. React may mount one lazily inside the attachment popover.
    const existing=(scope&&findInput(scope))||findInput(document);
    if(existing)return existing;
    const buttons=scope?[...scope.querySelectorAll('button,[role="button"]')]:[];
    const triggers=buttons.filter(node=>{
      const id=node.getAttribute('data-testid')||'';
      if(!visible(node)||node.disabled||node.getAttribute('aria-disabled')==='true'||/skeleton/i.test(id))return false;
      return /^(?:composer-)?(?:add-attachment|attachment|attach|add-media)(?:-button|-trigger)?$/i.test(id)||
        /^(?:add (?:attachments?|files?|photos?|media)|attach (?:file|photo|image)s?|(?:dosya|fotoğraf|görsel|ek) ekle)(?:\s|$)/i.test(name(node));
    });
    if(triggers.length!==1)throw Error('Fotoğraf dosya alanı veya tek bir ekleme düğmesi bulunamadı.');
    triggers[0].click();
    try{return await until(()=>findInput(document),8000);}
    catch(error){
      if(error.outcome||error.message!=='Beklenen sayfa öğesi zamanında hazır olmadı.')throw error;
      throw Error('Ekleme menüsü açıldı ancak fotoğraf kabul eden dosya alanı bulunamadı.');
    }
  }
  const comparisonCard='[aria-label="Öncesi ve sonrası görsel karşılaştırması" i],'+
    '[aria-label="Before and after image comparison" i]';
  function comparisonResult(image){
    const comparison=image.closest(comparisonCard);
    if(!comparison)return null;
    const outputs=comparison.querySelectorAll(':scope > img[alt^="gallery/"]');
    return outputs.length===1&&outputs[0]===image;
  }
  const editTile='[data-testid="generated-image"],[data-testid="ur-image-tile"]';
  function artifactUrl(value){
    if(!value)return '';
    try{
      const url=new URL(value,location.href);
      if(MetaCore.goodChatUrl(url.href)||url.protocol==='blob:'&&url.origin===location.origin||
         /^data:image\/(?:png|jpeg|webp|avif);base64,/i.test(value))return url.href;
    }catch{}
    return '';
  }
  async function fileBytes(url){
    const limit=32*1024*1024;
    if(!artifactUrl(url))throw Error('Yanıt görselinin adresi doğrulanamadı.');
    const response=await fetch(url,{credentials:'same-origin',signal:AbortSignal.timeout(30000)});
    if(!response.ok||!artifactUrl(response.url||url)||Number(response.headers.get('content-length'))>limit)
      throw Error('Sohbetteki görsel dosyası okunamadı.');
    const reader=response.body.getReader(),parts=[];let length=0;
    while(true){
      const {done,value}=await reader.read();if(done)break;
      length+=value.length;
      if(length>limit){await reader.cancel();throw Error('Sohbet görseli dosya sınırını aşıyor.');}
      parts.push(value);
    }
    const data=new Uint8Array(length);let offset=0;
    for(const part of parts){data.set(part,offset);offset+=part.length;}
    if(!MetaCore.sniff(data))throw Error('Sohbet yanıtı desteklenen bir görsel dosyası değil.');
    const sha=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',data)),v=>v.toString(16).padStart(2,'0')).join('');
    return {data,sha};
  }
  function editImages(roots,user,product,expectedKey){
    const row=user.closest('[data-message-id]')||user;
    const replyImages=new Set(roots.flatMap(root=>[...root.querySelectorAll('img')]));
    // Meta can render a tool-produced gallery tile beside the assistant text bubble.
    // In a fresh one-product chat, accept only explicit output tiles in that same turn.
    const transcript=row.closest('main,[role="main"]'),editor=composer();
    if(transcript&&roots.length&&messages('user').length===1){
      const candidates=expectedKey?transcript.querySelectorAll('img'):[
        ...transcript.querySelectorAll('img[data-testid="ur-image-tile"][alt^="gallery/"]'),
        ...[...transcript.querySelectorAll(comparisonCard)].flatMap(card=>[...card.querySelectorAll(':scope > img[alt^="gallery/"]')])
      ];
      for(const image of candidates){
        if(expectedKey&&!image.matches('img[data-testid="ur-image-tile"][alt^="gallery/"]')){
          const address=editAddress(image);
          const savedAddress=MetaCore.goodChatUrl(address)&&MetaCore.identity(address)===expectedKey;
          const savedTile=image.alt?.startsWith('gallery/')&&image.closest('[role="slider"],button,[role="button"]');
          if(!savedAddress&&!savedTile&&comparisonResult(image)!==true)continue;
        }
        if(row.contains(image)||image.closest('nav,aside,footer,form,[role="toolbar"],[data-message-role="user"]')||
           !(row.compareDocumentPosition(image)&Node.DOCUMENT_POSITION_FOLLOWING)||
           (editor&&transcript.contains(editor)&&!(image.compareDocumentPosition(editor)&Node.DOCUMENT_POSITION_FOLLOWING)))continue;
        replyImages.add(image);
      }
    }
    return [...replyImages].filter(image=>{
      if(comparisonResult(image)===false)return false;
      if(image.closest('nav,aside,footer,[data-message-role="user"],[data-message-author-role="user"],[data-testid*="avatar" i],[role="toolbar"],[role="progressbar"],[data-testid*="spinner" i],[data-testid*="thinking-indicator" i]'))return false;
      const src=image.currentSrc||image.src;
      if(src&&MetaCore.goodUrl(src)&&!MetaCore.goodChatUrl(src))return false;
      if(/^(?:meta ai(?: logo)?|loading|spinner|avatar|yükleniyor)$/i.test(image.alt.trim()))return false;
      return comparisonResult(image)===true||image.closest(editTile)||expectedKey&&image.alt?.startsWith('gallery/')&&image.closest('[role=slider],button,[role=button]')||visible(image)&&Math.min(image.naturalWidth,image.naturalHeight)>=96&&
        (!product||Math.max(image.naturalWidth,image.naturalHeight)>240);
    });
  }
  function editCandidateDiagnostic(command, user, roots, images) {
    const p = command.payload || {};
    const target = user?.closest('[data-message-id]');
    const normalize = value => String(value || '').replace(/\s+/g, ' ').trim();
    const users = messages('user');
    if (command.kind !== 'observe_edit' || p.mode !== 'background_edit' || p.single_image ||
        !p.run_id || !/^[a-f0-9]{64}$/.test(p.reference_id || '') || !p.text || !p.target_message_id ||
        !/^https:\/\/(?:www\.)?meta\.ai\/(?:prompt|chat)\/[\w-]+\/?$/.test(p.chat_url || '') ||
        location.href !== p.chat_url || users.length !== 1 || users[0] !== user ||
        target?.getAttribute('data-message-id') !== p.target_message_id || normalize(text(user)) !== normalize(p.text)) return null;
    const after = (a, b) => Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
    const transcript = target.closest('main,[role="main"]');
    const replies = messages('assistant').filter(root => transcript?.contains(root) && after(target, root));
    if (!transcript || !roots.length || roots.some(root => !replies.includes(root))) return null;
    const editor = composer();
    const beforeEditor = img => !editor || !transcript.contains(editor) || after(img, editor);

    function suffix(value) {
      return String(value || '').match(/\.(jpe?g|webp|png|gif|svg|avif|ico|bmp|heic|tiff?)$/i)?.[1].toLowerCase() || '';
    }
    function urlShape(raw) {
      if (!raw) return null;
      if (/^data:/i.test(raw)) {
        const mime = raw.slice(0, 40).match(/^data:image\/(jpeg|png|webp|avif|gif|svg\+xml)(?:;|,)/i);
        return {protocol:'data', host:'', ext:'', mime:mime?.[1].toLowerCase() || ''};
      }
      try {
        const url = new URL(raw, location.href);
        if (url.protocol === 'blob:') return {protocol:'blob', host:url.origin === 'null' ? '' : new URL(url.origin).hostname, ext:''};
        if (['http:', 'https:'].includes(url.protocol)) return {protocol:url.protocol.slice(0, -1), host:url.hostname, ext:suffix(url.pathname)};
        return {protocol:'other', host:'', ext:''};
      } catch { return {protocol:'invalid', host:'', ext:''}; }
    }
    function testIdShape(value) {
      if (!value) return 'absent';
      if (/^(?:ur-image-tile|generated-image|image(?:-tile|-thumbnail|-preview)?|media-thumbnail|attachment-preview|avatar|spinner|thinking-indicator)$/i.test(value)) return value.toLowerCase();
      return /^[a-z]+(?:-[a-z]+)*$/.test(value) ? 'other-word-id' : 'other-id';
    }
    function altShape(value) {
      if (!value) return 'empty';
      if (/^gallery\//i.test(value)) return 'gallery/' + (suffix(value) || 'other');
      if (/^(?:meta ai(?: logo)?|loading|spinner|avatar|yükleniyor)$/i.test(value.trim())) return 'interface-label';
      return suffix(value) ? 'filename/' + suffix(value) : 'description';
    }
    const input = new Set();
    const identity = url => MetaCore.goodChatUrl(url) ? MetaCore.identity(url) : url;
    for (const img of target.querySelectorAll('img')) {
      for (const url of [editAddress(img), img.currentSrc, img.getAttribute('src')].filter(Boolean)) input.add(identity(url));
    }
    const rows = [];
    let count = 0;
    for (const img of new Set(images)) {
      if (!img.isConnected || img.tagName !== 'IMG' || !transcript.contains(img) || target.contains(img) || !after(target,img) ||
          img.closest('form,nav,aside,footer,[role="toolbar"],[data-message-role="user"],[data-message-author-role="user"]')) continue;
      const reply = roots.some(root => root.contains(img));
      const sidecar = img.matches('img[data-testid="ur-image-tile"][alt^="gallery/"]') && beforeEditor(img);
      if (!reply && !sidecar) continue;
      count++;
      if (rows.length >= 4) continue;
      const src = img.getAttribute('src'), effective = editAddress(img), card = img.closest(editTile);
      const sourceMatch = [effective, img.currentSrc, src].some(url => url && input.has(identity(url)));
      rows.push({role:sourceMatch ? 'matches-input-address' : card ? 'output-card' : 'unclassified-image',
        placement:reply ? 'assistant-reply' : 'turn-gallery', image_testid:testIdShape(img.dataset.testid),
        card_testid:testIdShape(card?.dataset.testid), alt_shape:altShape(img.alt),
        source:urlShape(src), current_source:urlShape(img.currentSrc), lazy_source:urlShape(img.getAttribute('data-src')),
        has_srcset:!!img.getAttribute('srcset'), has_picture_source:!!img.closest('picture')?.querySelector('source[srcset]'),
        readable:!!effective, matches_saved_address:effective && p.output_key ? identity(effective) === p.output_key : null,
        width:img.naturalWidth, height:img.naturalHeight, complete:img.complete});
    }
    return {version:1, count, truncated:count > rows.length, candidates:rows};
  }
  function editAddress(image){
    const original=image.closest('a[download]')?.href;
    if(MetaCore.goodChatUrl(original))return original;
    // Gallery candidate only inspects srcset on this node. It does not visit a library.
    return artifactUrl(globalThis.MetaGallery?.candidate(image)?.url)||
      [image.currentSrc,image.getAttribute('src')].map(artifactUrl).find(Boolean);
  }
  async function editOutput(images,user,expectedKey){
    const sources=new Map(),inputKeys=new Set();
    const row=user.closest('[data-message-id]')||user;
    const identity=url=>MetaCore.goodChatUrl(url)?MetaCore.identity(url):url;
    for(const image of row.querySelectorAll('img')){
      for(const url of [editAddress(image),image.currentSrc,image.getAttribute('src')].filter(Boolean))
        inputKeys.add(identity(url));
    }
    for(const image of images){
      const url=editAddress(image);
      if(!url){
        if(expectedKey||!image.closest(editTile)&&image.closest('[aria-hidden="true"],[role="presentation"],[role="none"]'))continue;
        return null;
      }
      let key=identity(url),bytes;
      if(inputKeys.has(key)){
        if(expectedKey&&key!==expectedKey)continue;
        return null;
      }
      if(expectedKey&&key!==expectedKey){
        if(!expectedKey.startsWith('chat-image:')||MetaCore.goodChatUrl(url))continue;
        bytes=await fileBytes(url);
        key='chat-image:'+bytes.sha;
        if(key!==expectedKey)continue;
      }
      // Two separate matching cards could have different native download actions.
      if(expectedKey&&sources.has(key))return null;
      if(!sources.has(key))sources.set(key,{url,image,bytes});
    }
    if(sources.size!==1)return null;
    const [[key,{url,image,bytes:knownBytes}]]=sources;
    if(MetaCore.goodChatUrl(url))return {key,url,image};
    const bytes=knownBytes||await fileBytes(url);
    return {key:'chat-image:'+bytes.sha,bytes};
  }
  // Keep at most one signed asset URL, in this tab only, until the matching save.
  // Meta sometimes unmounts a generated tile between acknowledging the reply and downloading it.
  let latestEditAsset=null;
  function rememberEditAsset(command,target,output){
    if(command.payload.single_image||!MetaCore.goodChatUrl(output.url)||MetaCore.identity(output.url)!==output.key)return;
    latestEditAsset={run:command.payload.run_id,reference:command.payload.reference_id,chat:location.href,
      target,key:output.key,url:output.url,at:Date.now()};
  }
  async function confirmedEditImage(command){
    const users=messages('user'),user=users.at(-1),row=user?.closest('[data-message-id]');
    const normalized=value=>String(value||'').replace(/\s+/g,' ').trim();
    if(!row||users.length!==1||row.getAttribute('data-message-id')!==command.payload.target_message_id||
       location.href!==command.payload.chat_url||normalized(text(user))!==normalized(command.payload.text))
      throw Error('İndirilecek görselin sohbeti veya ürün mesajı eşleşmedi.');
    const roots=messages('assistant').filter(node=>Boolean(row.compareDocumentPosition(node)&Node.DOCUMENT_POSITION_FOLLOWING));
    const output=await editOutput(editImages(roots,user,command.payload.single_image!==true,command.payload.output_key),user,command.payload.output_key);
    if(!busy()&&output&&output.key===command.payload.output_key)return output;
    const placeholder=!output&&pinnedPlaceholder(command,user,roots);
    if(placeholder&&await pinnedControl(placeholder))return {key:command.payload.output_key,nativeOnly:true};
    const cached=latestEditAsset;
    if(!busy()&&!command.payload.single_image&&!output&&roots.length===1&&cached&&Date.now()-cached.at<120000&&
       cached.run===command.payload.run_id&&cached.reference===command.payload.reference_id&&
       cached.chat===location.href&&cached.target===command.payload.target_message_id&&cached.key===command.payload.output_key&&
       !editImages(roots,user,true).some(image=>editAddress(image))) {
      return {key:cached.key,url:cached.url,fromOriginalReply:true};
    }
    throw Error('Ürünün yanıt görseli değişti veya belirsiz.');
  }
  function pinnedPlaceholder(command,user,roots){
    const p=command.payload;
    if(p.single_image||!['observe_edit','save_edit'].includes(command.kind)||!p.output_key||
       !p.target_message_id||p.chat_url!==location.href||roots.length!==1||
       !/^[a-f0-9]{64}$/.test(p.reference_id||''))return null;
    const chatId=location.pathname.split('/').filter(Boolean).at(-1);
    if(!/^https:\/\/(?:www\.)?meta\.ai\/(?:prompt|chat)\/[\w-]+\/?$/.test(location.href)||
       !p.target_message_id.startsWith(chatId+'_')||!/^\d{12,24}_user$/.test(p.target_message_id.slice(chatId.length+1)))return null;
    const row=user.closest('[data-message-id]');
    if(!row||row.dataset.messageId!==p.target_message_id||messages('user').length!==1||
       text(user).replace(/\s+/g,' ').trim()!==p.text.replace(/\s+/g,' ').trim()||busy())return null;
    const gallery=editImages(roots,user,true,p.output_key).filter(image=>
      /^gallery\/[^/\\<>:"|?*]{1,180}\.(?:jpe?g|png|webp|avif)$/i.test(image.alt)&&
      (comparisonResult(image)===true||image.matches(editTile)||roots[0].contains(image))&&
      !image.closest('form,[role="toolbar"],[data-message-role="user"]')&&comparisonResult(image)!==false);
    if(gallery.length!==1)return null;
    const address=editAddress(gallery[0]);
    if(address&&(!MetaCore.goodChatUrl(address)||MetaCore.identity(address)!==p.output_key))return null;
    return gallery[0];
  }
  async function pinnedControl(image){
    const url=editAddress(image)||'';
    let control=tileDownloadButton(image,url);
    if(!control){
      image.scrollIntoView({block:'center'});
      image.dispatchEvent(new PointerEvent('pointerover',{bubbles:true,pointerType:'mouse'}));
      image.dispatchEvent(new MouseEvent('mouseover',{bubbles:true}));
      await sleep(250);control=tileDownloadButton(image,url);
    }
    return control;
  }
  function downloadButton(node,url){
    if(!visible(node)||node.disabled||node.getAttribute('aria-disabled')==='true')return false;
    if(node.matches('a[download]'))return node.href===url;
    const labels=[name(node),node.title,node.dataset.testid,node.getAttribute('aria-labelledby')?.split(/\s+/).map(id=>text(document.getElementById(id))).join(' ')];
    for(const icon of node.querySelectorAll('svg,svg title,svg use,[data-icon]')){
      labels.push(icon.getAttribute('aria-label'),icon.getAttribute('data-icon'),icon.getAttribute('class'),
        icon.getAttribute('data-testid'),icon.getAttribute('href'),icon.matches('title')?text(icon):'');
    }
    return labels.some(value=>{
      const label=String(value||'').normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase().replace(/ı/g,'i').trim();
      return /^(?:download(?: (?:this |the )?(?:image|photo|file|media|original))?|indir|(?:bu )?(?:gorseli|gorsel|fotografi|fotograf|resmi|resim|dosyayi|dosya|medyayi|medya|medya icerigini) indir)$/.test(label)||
        /^(?:(?:icon|lucide|media|image|file|gallery|ur)[-_]|#)*download(?:[-_](?:icon|button|image|media|file|original))*$/.test(label);
    });
  }
  const viewerSelector='dialog,[role="dialog"],[aria-modal="true"],[data-testid*="media-viewer" i],[data-testid*="image-viewer" i]';
  function nativeControl(scope,url){
    const controls=[...scope.querySelectorAll('button,[role="button"],a[download]')].filter(node=>downloadButton(node,url));
    if(controls.length>1)throw Error('Bu görsel için birden fazla indirme düğmesi bulundu.');
    return controls[0];
  }
  function tileDownloadButton(image,url){
    const messageSelector='[data-message-role],[data-message-author-role],[data-testid="assistant-message"],[data-testid="message-assistant"],[data-message-id]';
    const currentMessage=image.closest(messageSelector);
    for(let scope=image.parentElement;scope&&!scope.matches('main,[role="main"],body,html');scope=scope.parentElement){
      if(scope.querySelector(messageSelector)||scope.querySelector('textarea,[contenteditable="true"]'))break;
      if([...scope.querySelectorAll('img')].some(other=>other!==image&&!(comparisonResult(image)===true&&comparisonResult(other)===false&&other.closest(comparisonCard)===image.closest(comparisonCard))&&editAddress(other)&&editAddress(other)!==url))break;
      if(downloadButton(scope,url)&&scope.matches('button,[role="button"],a[download]'))return scope;
      const control=nativeControl(scope,url);
      if(control)return control;
      if(scope===currentMessage)break;
    }
  }
  function viewerDownloadButton(url){
    const viewers=[...document.querySelectorAll(viewerSelector)].filter(scope=>visible(scope)&&
      [...scope.querySelectorAll('img')].some(image=>visible(image)&&editAddress(image)===url));
    if(viewers.length!==1)return null;
    if([...viewers[0].querySelectorAll('img')].some(other=>visible(other)&&editAddress(other)&&editAddress(other)!==url))return null;
    return nativeControl(viewers[0],url);
  }
  async function clickEditDownload(message){
    const ticket=pendingEditDownloads.get(message.id),command=ticket?.command;
    if(!command||ticket.used||command.payload.run_id!==message.run_id||command.payload.chat_url!==message.chat_url||
       location.href!==message.chat_url||command.payload.output_key!==message.output_key||ticket.url!==message.url)
      throw Error('Sohbet indirme isteği etkin ürünle eşleşmedi.');
    ticket.used=true;
    if(ticket.nativeOnly){
      if(message.nativeOnly!==true||message.reference_id!==command.payload.reference_id||
         message.target_message_id!==command.payload.target_message_id)throw Error('Kayıtlı sohbet indirme kimliği değişti.');
      const user=messages('user').at(-1),row=user?.closest('[data-message-id]');
      const roots=row?messages('assistant').filter(root=>Boolean(row.compareDocumentPosition(root)&Node.DOCUMENT_POSITION_FOLLOWING)):[];
      const image=user&&pinnedPlaceholder(command,user,roots);
      const control=image&&await pinnedControl(image);
      if(!control||!visible(control)||!image.isConnected||pinnedPlaceholder(command,user,roots)!==image||
         pendingEditDownloads.get(message.id)!==ticket)throw Error('Özgün ürün kartındaki İndir düğmesi doğrulanamadı.');
      control.click();return {ok:true,clicked:true};
    }
    const {image,url}=await confirmedEditImage(command);
    if(!image||url!==ticket.url)throw Error('İndirilecek dosyanın güncel adresi eşleşmedi.');
    let control=viewerDownloadButton(url)||tileDownloadButton(image,url);
    if(!control){
      image.dispatchEvent(new PointerEvent('pointerover',{bubbles:true,pointerType:'mouse'}));
      image.dispatchEvent(new MouseEvent('mouseover',{bubbles:true}));
      await sleep(250);
      control=tileDownloadButton(image,url);
    }
    if(!control&&!document.querySelector(viewerSelector)){
      const preview=image.closest('button,[role="button"]');
      if(preview&&visible(preview)&&/^(?:medya önizlemesi|medya(?:yı)? (?:aç|görüntüle)|(?:open|view) (?:image|photo|media)|media preview)$/i.test(name(preview))){
        preview.click();
        for(let attempt=0;attempt<12&&!control;attempt++){await sleep(100);control=viewerDownloadButton(url);}
      }
    }
    if(!control||!visible(control)||!image.isConnected||location.href!==message.chat_url||
       editAddress(image)!==url||pendingEditDownloads.get(message.id)!==ticket)
      throw Error('Ürün görselinin sohbet içindeki İndir düğmesi doğrulanamadı.');
    control.click();
    return {ok:true,clicked:true};
  }
  async function revealPendingImages(root){
    const pending=[...root.querySelectorAll('img[data-testid="ur-image-tile"],img[data-testid="generated-image"]')].filter(e=>!e.getAttribute('src')&&!e.currentSrc);
    if(pending.length){pending[0].scrollIntoView({block:'center'});await sleep(350);}
    return pending.length;
  }
  function busy(){return Boolean(first(['button[aria-label*="stop generating" i]','button[aria-label*="stop response" i]','button[aria-label*="durdur" i]','main [aria-busy="true"]','[data-testid="generation-loading"]']));}
  function chatDiagnostic(){
    return {user_messages:messages('user').map(e=>({length:text(e).length,start:text(e).slice(0,100)})),
      image_count:imageKeys().size,busy:busy(),assistants:messages('assistant').map(e=>({complete:e.getAttribute('data-streaming-complete'),images:imageKeys(e).size,img_dom:e.querySelectorAll('img').length,pending:[...e.querySelectorAll('img')].filter(i=>!i.currentSrc||!i.matches('img[data-testid="generated-image"],img[src*="fbcdn"],img[src*="scontent"]')).map(i=>({testid:i.dataset.testid,src:(i.currentSrc||i.src).slice(0,50),loading:i.loading,complete:i.complete,width:i.naturalWidth,data:Object.keys(i.dataset)})),tail:text(e).slice(-140)})),
      file_inputs:[...document.querySelectorAll('input[type="file"]')].map(e=>({accept:e.accept,multiple:e.multiple})),composer:composer()?.outerHTML.slice(0,1200)};
  }
  function exhaustedImageQuota(answer){
    const s=answer.normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase().replace(/ı/g,'i').slice(0,600);
    return /(?:gorsel|resim|fotograf|uret(?:im|me))[^.!?\n]{0,60}(?:kota(?:m|n|si|miz|niz)?|limit(?:im|in|i)?|sinir(?:im|in|i)?)(?:a|na)?\s+(?:(?:su an(?:da)?|simdilik|tamamen|bugun|icin)\s+){0,3}(?:dolu\b(?!\s+degil)|dol(?:du|mus)|tuken(?:di|mis)|ulas(?:ti|il)|asildi)|(?:reached|exhausted|hit|used up)[^.!?\n]{0,65}(?:image|generation)[^.!?\n]{0,35}(?:limit|quota)|(?:image|generation)[^.!?\n]{0,50}(?:quota|limit)\s+(?:(?:is|has been|was|currently)\s+)*(?:exhausted|reached|full)/.test(s);
  }
  function imageRefusal(root){
    const lines=text(root).split(/\n+/).map(line=>line.trim()).filter(line=>line&&!/^(?:Düşünmeyi göster|Show thinking)$/i.test(line));
    const answer=lines.join(' ').split(/\s+(?:Eğer |İstersen(?:iz)?[, ]|If you (?:would like|upload) )/u)[0].trim();
    const normalized=answer.normalize('NFKD').replace(/[\u0300-\u036f]/g,'').toLowerCase().replace(/ı/g,'i');
    if(!/(?:gorsel|fotograf|image|photo)/.test(normalized))return '';
    const refused=/(?:iste(?:gini(?:zi)?|gi)|talebini(?:zi)?|talebi) yerine getiremiyorum(?:[.!]|$)|(?:gorsel(?:i(?:ni)?)?|fotograf(?:i(?:ni)?)?)[^.!?]{0,180}(?:olusturamiyorum|olusturamam|duzenleyemiyorum|duzenleyemem|donusturemiyorum|donusturemem)(?:[.!]|$)|\bi (?:cannot|can['’]t) (?:create|generate|edit|transform) (?:this |that |the |an? )?(?:image|photo)\b/.test(normalized);
    return refused?answer.slice(0,650):'';
  }
  async function observeResponse(command,targetId=command.payload.target_message_id,priorChats=null){
    const normalized=x=>x.replace(/\s+/g,' ').trim();
    const row=e=>e?.closest('[data-message-id]')||e?.closest('[data-message-role="user"]')||e;
    const edit=['send_edit','observe_edit'].includes(command.kind);
    const series=command.payload.mode==='same_chat';
    if(series&&command.payload.chat_url&&seriesRoom(location.href)!==seriesRoom(command.payload.chat_url))
      throw Error('Kayıtlı üretim sohbeti doğrulanamadı.');
    const expectedKey=command.kind==='observe_edit'&&command.payload.target_message_id&&command.payload.output_key;
    if(command.kind==='observe_edit'&&location.href!==command.payload.chat_url)throw Error('Gözlenecek ürün sohbeti eşleşmedi.');
    const readOnly=['observe_edit','observe_prompt','save_edit'].includes(command.kind);
    const initial=await until(()=>{const users=messages('user'),candidate=targetId?users.find(e=>row(e).getAttribute('data-message-id')===targetId):users.at(-1);return (!edit||users.length===1)&&candidate&&normalized(text(candidate))===normalized(command.payload.text)?candidate:null;},30000,readOnly);
    targetId=row(initial).getAttribute('data-message-id');
    let last='',stableAt=Date.now(),observed=0,checkpointed=false;const started=Date.now(),seenKeys=new Set();
    while(Date.now()-started<600000){
      const blocked=problem(readOnly);
      if(blocked)return {...blocked,message_confirmed:true,generated_count:observed,chat_url:location.href,
        target_message_id:targetId,...(series?{image_keys:[...seenKeys],protected_keys:protectedAttachments()}:{})};
      const latest=messages('user').at(-1),target=row(latest);
      if(!target||target.getAttribute('data-message-id')!==targetId||normalized(text(latest))!==normalized(command.payload.text))return {outcome:'uncertain',message_confirmed:true,generated_count:observed,detail:'Sohbete başka mesaj eklendi; bu istek tekrar gönderilmedi.',chat_url:location.href};
      if(priorChats&&!checkpointed&&targetId&&seriesRoom(location.href)&&(!edit||!priorChats.has(location.href))){
        checkpointed=true;
        await send('CENTER_SENT',{id:command.id,chat_url:location.href,target_message_id:targetId}).catch(()=>{});
      }
      const roots=messages('assistant').filter(e=>Boolean(target.compareDocumentPosition(e)&Node.DOCUMENT_POSITION_FOLLOWING));
      const lastReply=roots.at(-1),reply=roots.map(text).join('\n');
      const resultImages=edit?editImages(roots,latest,command.payload.single_image!==true,expectedKey):[];
      if(!edit)for(const root of roots)for(const key of imageKeys(root))seenKeys.add(key);
      const keys=[...seenKeys].sort();observed=keys.length;
      let pending=0;
      if(series||!observed||command.payload.produces_images&&observed<command.payload.expected)
        for(const root of roots)pending+=await revealPendingImages(root);
      // On reopening a chat Meta can place a lazy output card alongside the text bubble.
      // Trigger its load only inside the single product turn already selected above.
      const lazyTile=edit&&resultImages.find(image=>(image.closest(editTile)||comparisonResult(image)===true||expectedKey&&image.alt?.startsWith('gallery/'))&&!editAddress(image));
      if(expectedKey&&!busy()&&Date.now()-started>3500){
        const candidate=pinnedPlaceholder(command,latest,roots);
        if(candidate&&!editAddress(candidate)&&await pinnedControl(candidate)){
          return {outcome:'ok',message_confirmed:true,response_complete:true,target_message_id:targetId,
            output_key:expectedKey,chat_url:location.href,pinned_download_control:true,protected_keys:protectedAttachments()};
        }
      }
      if(lazyTile&&Date.now()-started<(expectedKey?120000:45000)){
        lazyTile.scrollIntoView({block:'center'});await sleep(350);
        if(!editAddress(lazyTile)){await sleep(500);continue;}
      }
      const done=lastReply?.getAttribute('data-streaming-complete');
      const signature=(!edit&&done==='true'?'complete':reply)+'|'+keys.join('|')+(edit?'|'+resultImages.map(image=>image.currentSrc||image.getAttribute('src')).join('|'):'');if(signature!==last){last=signature;stableAt=Date.now();}
      const settle=command.payload.produces_images?(series&&done!=='true'?8000:2000):(done==='true'?600:2500);
      const targetReached=!command.payload.produces_images||observed>=command.payload.expected;
      const isBusy=busy(),settled=Date.now()-stableAt>settle;
      // Thumbnails can remain unloaded after generation. The next prompt is gated
      // by verified NEW library files in the engine, rather than thumbnail loading.
      const ready=Boolean(roots.length&&(reply||observed||resultImages.length)&&(observed||!pending||expectedKey)&&done!=='false'&&!isBusy&&settled);
      active.set(command.id,{observed,expected:command.payload.expected,pending,done,is_busy:isBusy,settled,target_reached:targetReached,reply_count:roots.length,ready_for_archive:ready});
      if(ready&&edit){
        const textOnly=targetId&&roots.length===1&&!pending&&!resultImages.length&&
          !lastReply.querySelector('a[download],[data-testid*="artifact" i],a[href*="/download"]');
        const quotaReply=textOnly&&text(lastReply);
        if(quotaReply&&exhaustedImageQuota(quotaReply)){
          if(Date.now()-stableAt<=12000){await sleep(500);continue;}
          return {outcome:'quota',message_confirmed:true,response_complete:true,target_message_id:targetId,
            chat_url:location.href,reply_text:quotaReply.slice(0,600),detail:'Meta AI görsel üretim kotasının dolduğunu bildirdi. '+quotaReply.slice(0,500)};
        }
        const refusal=targetId&&roots.length===1&&!pending&&
          !resultImages.some(image=>image.closest(editTile+',a[download]'))&&
          !lastReply.querySelector('a[download],[data-testid*="artifact" i],a[href*="/download"]')&&imageRefusal(lastReply);
        if(refusal){
          if(Date.now()-stableAt<=12000){await sleep(500);continue;}
          return {outcome:'error',provider_refusal:true,message_confirmed:true,response_complete:true,
            target_message_id:targetId,chat_url:location.href,detail:'Meta AI görsel üretme isteğini reddetti. '+refusal};
        }
        const output=await editOutput(resultImages,latest,expectedKey);
        if(output&&command.payload.output_key&&command.payload.output_key!==output.key)throw Error('Kaydedilen yanıt görseli değişti.');
        if(output&&targetId&&(!pending||expectedKey)){
          rememberEditAsset(command,targetId,output);
          return {outcome:'ok',message_confirmed:true,response_complete:true,
            target_message_id:targetId,output_key:output.key,chat_url:location.href,protected_keys:protectedAttachments()};
        }
        if(settled&&Date.now()-stableAt>12000){
          if(expectedKey&&Date.now()-started<120000){
            const waiting=resultImages.find(image=>image.alt?.startsWith('gallery/'))||lastReply;
            waiting.scrollIntoView({block:'center'});await sleep(700);continue;
          }
          const evidence={outcome:'uncertain',message_confirmed:true,target_message_id:targetId,chat_url:location.href};
          if(command.kind==='observe_edit')evidence.candidate_diagnostic=editCandidateDiagnostic(command,latest,roots,resultImages);
          const replyText=targetId&&roots.length===1&&!pending&&!resultImages.length&&
            !lastReply.querySelector('a[download],[data-testid*="artifact" i],a[href*="/download"]')&&text(lastReply)
              .split(/\n+/).map(line=>line.trim()).filter(line=>line&&!/^(?:Düşünmeyi göster|Show thinking)$/i.test(line)).join(' ').slice(0,600);
          if(replyText){
            // A completed stretch of text can precede an image. Keep the original room recoverable.
            if(command.kind==='observe_edit'&&Date.now()-stableAt<45000){await sleep(500);continue;}
            return {...evidence,reply_text:replyText,observed_text_only:true,
              detail:'Sohbette metin yanıtı görüldü, indirilebilir görsel henüz yok. Meta AI: '+replyText};
          }
          return {...evidence,detail:'Tek bir yeni sohbet görseli doğrulanamadı. Yanıt: '+roots.length+
            ', görsel adayı: '+resultImages.length+', okunabilir kaynak: '+resultImages.filter(image=>editAddress(image)).length+'.'};
        }
      }
      if(ready&&series&&!pending&&targetId){
        const quotaReply=!observed&&reply&&exhaustedImageQuota(reply);
        if(quotaReply){
          if(Date.now()-stableAt<=12000){await sleep(500);continue;}
          return {outcome:'quota',message_confirmed:true,response_complete:true,target_message_id:targetId,
            image_keys:[],chat_url:location.href,reply_text:reply.slice(0,600),detail:'Meta AI görsel üretim kotasının dolduğunu bildirdi.'};
        }
        return {outcome:'ok',message_confirmed:true,response_complete:true,generated_count:observed,
          image_keys:keys,target_message_id:targetId,chat_url:location.href,protected_keys:protectedAttachments()};
      }
      if(ready&&!edit&&!series)return {outcome:'ok',message_confirmed:true,response_complete:true,requires_archive_verification:command.payload.produces_images===true,generated_count:observed,target_message_id:targetId,chat_url:location.href};
      await sleep(500);
    }
    return {outcome:'uncertain',message_confirmed:true,generated_count:observed,detail:'Yanıtın tamamlanması doğrulanamadı. Mesaj yeniden gönderilmedi.',chat_url:location.href,
      ...(series?{target_message_id:targetId,image_keys:[...seenKeys],protected_keys:protectedAttachments()}:{})};
  }
  async function prompt(command){
    let clickedAt=null;
    try{
      const series=command.payload.mode==='same_chat';
      const normalized=series?exactPrompt:x=>x.replace(/\s+/g,' ').trim();
      if(series&&command.payload.chat_url&&seriesRoom(location.href)!==seriesRoom(command.payload.chat_url))
        throw Error('Kayıtlı üretim sohbeti doğrulanamadı.');
      if(series&&command.payload.reference_required&&!seriesAttached(command)){
        if(editPreviews().length)throw Error('İlk mesaja eklenecek referans doğrulanamadı. Mesaj gönderilmedi.');
        return {outcome:'error',before_send:true,reference_missing:true,detail:'İlk mesajın referansı hazırlanmalı.',chat_url:location.href};
      }
      const editorText=editorValue;
      const userId=e=>e.closest('[data-message-id]')?.getAttribute('data-message-id')||e;
      const priorUsers=new Set(messages('user').map(userId));
      const chatLinks=()=>[...document.querySelectorAll('nav a[href*="/prompt/"],nav a[href*="/chat/"]')];
      const priorChats=new Set(chatLinks().map(e=>e.href));
      let editor,verified=false,editEvidence;
      for(let attempt=0;attempt<3;attempt++){
        editor=await until(()=>!busy()&&composer(),60000);
        if(normalized(editorValue(editor))===normalized(command.payload.text)){verified=true;break;}
        if(editorValue(editor))throw Error('Yazı alanında kayıtlı prompttan farklı bir taslak var. Yeni mesaj gönderilmedi.');
        editEvidence=await fill(editor,command.payload.text);await sleep(500);
        if(editor.isConnected&&composer()===editor&&normalized(editorText(editor))===normalized(command.payload.text)){verified=true;break;}
      }
      if(!verified)throw Object.assign(Error('Kayıtlı prompt yazı alanında doğrulanamadı. Mesaj gönderilmedi.'),{diagnostic:{expected_length:normalized(command.payload.text).length,actual_length:normalized(editorValue(editor)).length,actual_start:editorValue(editor).slice(0,100),has_focus:document.hasFocus(),attachment_count:editor?.querySelectorAll('[data-lexical-decorator="true"]').length,...editEvidence}});
      const sendButton=await until(()=>{
        if(busy())return null;
        const candidate=first(['button[data-testid="composer-send-button"]:not(:disabled)']);
        return candidate&&!/stop|durdur/i.test(name(candidate))?candidate:button(/^(?:send(?: message| prompt)?|gönder|mesajı gönder)(?:\s|$)/i);
      },30000);
      // A user-message match is checked after the side effect; a send failure after this
      // point is uncertain, so the server cannot automatically replay it.
      if(composer()!==editor||normalized(editorText(editor))!==normalized(command.payload.text))throw Error('Gönderim öncesi prompt değişti. Mesaj gönderilmedi.');
      if(command.kind==='send_edit'){
        const evidence=editAttachment;
        const previews=editPreviews(),node=previews[0];
        const found=evidence&&previews.length===1&&(node.currentSrc||node.getAttribute('src'))===evidence.src;
        if(!found||evidence.run!==command.payload.run_id||evidence.sha!==command.payload.reference_id||
           evidence.sequence!==command.payload.image_sequence||location.pathname!=='/'||
           priorUsers.size||messages('user').length||messages('assistant').length)
          throw Error('Bu ürüne ait ek ve boş sohbet doğrulanamadı; gönderim yapılmadı.');
        editAttachment=null;
      }
      if(series&&command.payload.reference_required&&!seriesAttached(command))
        throw Error('Gönderimden önce ilk mesajın referansı değişti.');
      clickedAt=performance.now();sendButton.click();
      if(series)seriesAttachment=null;
      let followedNewChat=false;
      const matchingUser=await until(()=>{
        const found=messages('user').find(e=>!priorUsers.has(userId(e))&&normalized(text(e))===normalized(command.payload.text));if(found)return found;
        if(!followedNewChat&&location.pathname==='/'){
          const created=chatLinks().filter(e=>!priorChats.has(e.href));
          if(created.length===1){followedNewChat=true;created[0].click();}
        }
        return false;
      },30000);
      const result=await observeResponse(command,matchingUser.closest('[data-message-id]')?.getAttribute('data-message-id'),priorChats);
      if(command.kind==='send_edit'&&result.outcome==='ok'&&
         (!/^https:\/\/(?:www\.)?meta\.ai\/(?:prompt|chat)\/[A-Za-z0-9_-]+\/?$/.test(result.chat_url)||priorChats.has(result.chat_url))){
        return {outcome:'uncertain',message_confirmed:true,chat_url:'',detail:'Görsel isteği gönderildi, yeni sohbetin adresi doğrulanamadı.'};
      }
      return command.kind==='send_edit'?{...result,provider_wait_ms:Math.round(performance.now()-clickedAt)}:result;
    }catch(e){return {outcome:e.outcome||(clickedAt!==null?'uncertain':'error'),before_send:clickedAt===null,
      ...(clickedAt!==null&&command.kind==='send_edit'?{provider_wait_ms:Math.round(performance.now()-clickedAt)}:{}),
      detail:e.message,...(e.diagnostic?{diagnostic:e.diagnostic}:{}),chat_url:location.href};}
  }
  const birthdaySelectors=['[role="combobox"][aria-label="Gün Seç"]','[role="combobox"][aria-label="Ay Seç"]','[role="combobox"][aria-label="Yıl Seç"]'];
  async function chooseCustomBirthday(birthday){
    const [y,m,d]=birthday.split('-').map(Number);
    const months=['Ocak','Şubat','Mart','Nisan','Mayıs','Haziran','Temmuz','Ağustos','Eylül','Ekim','Kasım','Aralık'];
    const values=[String(d),months[m-1],String(y)];
    // Choose year/month first so dates such as August 31 are valid. Each
    // selection may replace React elements, so always read the current control.
    for(const index of [2,1,0]){
      const value=values[index];
      const current=await until(()=>first([birthdaySelectors[index]]),5000);
      current.click();
      let option;
      try{option=await until(()=>[...document.querySelectorAll('[role="option"]')].find(e=>text(e)===value),3000);}
      catch{return {outcome:'challenge',detail:'Doğum tarihi açılır liste öğesi tanınmadı.',diagnostic:{target:value,items:[...document.querySelectorAll('[role],[tabindex]')].filter(visible).map(e=>({tag:e.tagName,role:e.getAttribute('role'),label:e.getAttribute('aria-label'),text:text(e).slice(0,50)})).slice(0,65)}};}
      option.scrollIntoView({block:'nearest'});await sleep(100);
      option=[...document.querySelectorAll('[role="option"]')].find(e=>text(e)===value)||option;
      option.dispatchEvent(new MouseEvent('mousedown',{bubbles:true,cancelable:true,view:window}));
      option.dispatchEvent(new MouseEvent('mouseup',{bubbles:true,cancelable:true,view:window}));option.click();
      try{await until(()=>text(first([birthdaySelectors[index]])).split(/\s+/).includes(value),3000);}
      catch{return {outcome:'challenge',detail:'Doğum tarihi açılır liste seçimi doğrulanamadı.',diagnostic:{target:value,selected:text(first([birthdaySelectors[index]])),connected:option.isConnected,option:option.outerHTML.slice(0,1600)}};}
    }
    return null;
  }
  async function signup(command){
    let record=(await send('CENTER_GET_SIGNUP',{id:command.id})).state;
    const save=async patch=>{record={...record,...patch};await send('CENTER_SIGNUP_STATE',{id:command.id,state:patch});};
    if(record.attemptCommand!==command.id)await save({attemptCommand:command.id,emailAttempts:0,emailAttemptAt:0});
    const deadline=Date.now()+540000;let lastAction='',lastAt=0,actions=0;
    while(Date.now()<deadline){
      const heading=text(document.querySelector('h1,h2'));
      const singleText=[...document.querySelectorAll('input[type="text"],input:not([type])')].filter(visible);
      const blocked=problem();if(blocked)return blocked;
      if(authenticated())return (record.codeSent||(record.emailSent&&record.creationStarted&&record.passwordSubmitted))?{outcome:'ok',session_confirmed:true,password_created:record.passwordSubmitted===true,chat_url:location.href,detail:'Meta AI oturumu doğrulandı.'}:{outcome:'challenge',detail:'Bu profilde zaten bir oturum var; yeni hesap açıldığı doğrulanmadı.'};
      if(record.creationStarted&&(record.passwordSubmitted||record.birthdaySent)&&/^Meta AI detaylarını düzenle$/i.test(heading)&&singleText.length===2){
        if(record.profileSubmitted){await sleep(800);continue;}
        fill(singleText[1],command.payload.name);
        const confirm=await until(()=>button(/^(?:onayla|confirm)$/i),10000).catch(()=>null);
        if(!confirm)return {outcome:'challenge',detail:'Hesap ayrıntıları onay düğmesi hazır değil.'};
        await save({profileSubmitted:true,nameSent:true});confirm.click();await sleep(1000);continue;
      }
      if(first(['input[type="password"]'])){
        const passwordFields=[...document.querySelectorAll('input[type="password"]')].filter(visible);
        const combinedSignup=Boolean(record.emailSent&&button(/^(?:zaten bir hesabım var|i already have an account)$/i)&&/Meta Hesabını[\s\S]{0,200}oluşturacağız/i.test(text(document.body)));
        const creationIntent=combinedSignup||passwordFields.some(input=>input.autocomplete==='new-password')||/(?:create|choose|set).{0,25}password|(?:parola|şifre).{0,30}(?:oluştur|belirle)|(?:oluştur|belirle).{0,30}(?:parola|şifre)/i.test(heading);
        if(command.payload.allow_password_creation===true&&creationIntent){
          if(record.passwordSubmitted){if(Date.now()-(record.passwordAt||0)<30000){await sleep(700);continue;}return {outcome:'challenge',detail:'Yeni parola gönderiminin sonucu doğrulanamadı; tekrar gönderilmedi.'};}
          if(combinedSignup){
            const [y,m,d]=command.payload.birthday.split('-').map(Number);
            const selects=[...document.querySelectorAll('select')].filter(visible);
            const opts=e=>[...e.options].map(x=>x.textContent.trim());
            const day=selects.find(e=>opts(e).includes('31')&&opts(e).includes('1')&&!opts(e).includes('32'));
            const month=selects.find(e=>opts(e).some(x=>/^(?:january|ocak)$/i.test(x)));
            const year=selects.find(e=>opts(e).includes(String(y)));
            const date=first(['input[type="date"]']);
            const custom=[first(['[role="combobox"][aria-label="Gün Seç"]']),first(['[role="combobox"][aria-label="Ay Seç"]']),first(['[role="combobox"][aria-label="Yıl Seç"]'])];
            if(date)fill(date,command.payload.birthday);
            else if(custom.every(Boolean)){
              const issue=await chooseCustomBirthday(command.payload.birthday);
              if(issue)return issue;
            }
            else if(day&&month&&year){
              const months=['january|ocak','february|şubat','march|mart','april|nisan','may|mayıs','june|haziran','july|temmuz','august|ağustos','september|eylül','october|ekim','november|kasım','december|aralık'];
              const dayOption=[...day.options].find(x=>Number(x.textContent)===d),monthOption=[...month.options].find(x=>new RegExp('^(?:'+months[m-1]+')$','i').test(x.textContent.trim())),yearOption=[...year.options].find(x=>Number(x.textContent)===y);
              if(!dayOption||!monthOption||!yearOption)return {outcome:'challenge',detail:'Kayıt doğum tarihi seçenekleri tanınmadı.'};
              fill(day,dayOption.value);fill(month,monthOption.value);fill(year,yearOption.value);
              if(day.value!==dayOption.value||month.value!==monthOption.value||year.value!==yearOption.value)return {outcome:'challenge',detail:'Doğum tarihi seçimi doğrulanamadı.'};
            }else return {outcome:'challenge',detail:'Birleşik kayıt formunda doğum tarihi alanları tanınmadı.',diagnostic:{inputs:[...document.querySelectorAll('input,select,[role="combobox"]')].filter(visible).map(x=>({tag:x.tagName,type:x.type,role:x.getAttribute('role'),label:x.getAttribute('aria-label'),name:x.name,options:x.options?[...x.options].slice(0,4).map(o=>o.textContent):undefined}))}};
            await save({birthdaySent:true,creationStarted:true});
          }
          const secret=await send('CENTER_SIGNUP_SECRET',{id:command.id});
          if(!secret.password||passwordFields.length>2||passwordFields.some(input=>input.maxLength>0&&input.maxLength<secret.password.length))return {outcome:'challenge',detail:'Yeni parola alanının koşulları doğrulanamadı.'};
          // This is intentionally separate from fill(), which always refuses password
          // fields. Both the immutable command and the authenticated server must grant it.
          for(const input of passwordFields){Object.getOwnPropertyDescriptor(HTMLInputElement.prototype,'value').set.call(input,secret.password);input.dispatchEvent(new Event('input',{bubbles:true}));input.dispatchEvent(new Event('change',{bubbles:true}));}
          secret.password='';
          const submit=await until(()=>button(/^(?:create (?:a new |an? )?(?:meta )?account|(?:yeni )?(?:meta )?hesap oluştur|hesabı oluştur|continue|next|devam|ileri)(?:\s|$)/i),5000);
          await save({passwordSubmitted:true,passwordAt:Date.now(),creationStarted:true});submit.click();await sleep(700);continue;
        }
        const alternative=button(/^(?:continue with (?:an? )?email code|send (?:me )?(?:a )?code|e-posta koduyla devam|kod gönder|create (?:a new |an? )?(?:meta )?account|(?:yeni )?(?:meta )?hesap oluştur|(?:yeni )?(?:meta )?hesabı oluştur|kaydol)(?:\s|$)/i);
        const marker=alternative?name(alternative)+'|'+location.pathname:'';
        if(alternative&&record.passwordAlternative!==marker){await save({passwordAlternative:marker,creationStarted:/create|oluştur|kaydol/i.test(name(alternative))||record.creationStarted});alternative.click();await sleep(700);continue;}
        return {outcome:'challenge',detail:'Kayıt parola adımı istedi. Parola alanı doldurulmadı; profil açık bırakıldı.',diagnostic:{heading,buttons:[...document.querySelectorAll('button,[role="button"]')].filter(visible).map(name).slice(0,20)}};
      }
      // Some Meta signup variants reveal the password field only after the
      // adult birthday has been selected. Do not wait for a password to do this.
      if(record.emailSent&&!record.birthdaySent&&birthdaySelectors.every(selector=>first([selector]))){
        const creating=record.creationStarted||/Meta Hesabını[\s\S]{0,200}oluşturacağız/i.test(text(document.body));
        if(!creating)return {outcome:'challenge',detail:'Doğum tarihi ekranında yeni hesap oluşturma amacı doğrulanamadı.'};
        const issue=await chooseCustomBirthday(command.payload.birthday);
        if(issue)return issue;
        await save({birthdaySent:true,creationStarted:true});
        const next=await until(()=>first(['input[type="password"]'])||button(/^(?:continue|next|devam|ileri)(?:\s|$)/i),10000).catch(()=>null);
        if(!next)return {outcome:'challenge',detail:'Doğum tarihi seçildi; sonraki kayıt adımı hazır değil.'};
        if(next.type!=='password')next.click();
        await sleep(700);continue;
      }
      const otp=first(['input[autocomplete="one-time-code"]','input[name*="code" i]','input[placeholder*="code" i]','input[placeholder*="kod" i]'])||(/confirmation code|enter.{0,20}code|doğrulama kod|kodunu gir|kodu gir/i.test(heading)&&singleText.length===1?singleText[0]:null);
      const single=[...document.querySelectorAll('input[maxlength="1"]')].filter(visible);
      if(otp||single.length===6){
        if(!record.requestedAt)return {outcome:'challenge',detail:'Kod isteğinin başlangıcı doğrulanamadı; eski kod kullanılmadı.'};
        if(record.codeSent){await sleep(800);continue;}
        if(Date.now()/1000-record.requestedAt>600){
          const resend=button(/resend|send (?:another|new) code|yeniden.{0,15}gönder|tekrar.{0,15}gönder|yeni kod/i);
          if(!resend||(record.resendCount||0)>=2)return {outcome:'challenge',detail:'Kod isteği eskimiş; yeni doğrulama kodu istenmesi gerekiyor.'};
          await save({requestedAt:Date.now()/1000,resendCount:(record.resendCount||0)+1});resend.click();await sleep(1000);continue;
        }
        const found=await send('CENTER_MAIL_CODE',{after:record.requestedAt});
        if(!found.code){await sleep(Math.min(60000,Math.max(2000,(found.retry_after||2)*1000)));continue;}
        if(single.length===6)single.forEach((input,index)=>fill(input,found.code[index]));else fill(otp,found.code);
        const next=button(/^(?:continue|next|verify|confirm|devam|ileri|doğrula|onayla)(?:\s|$)/i);
        if(!next)return {outcome:'challenge',detail:'Doğrulama düğmesi tanınmadı; kod hazır, profil açık.'};
        await save({codeSent:true});next.click();await sleep(700);continue;
      }
      const email=first(['input[type="email"]','input[name="email"]','input[autocomplete="email"]','input[autocomplete="username"]'])||(/(?:phone|mobile).{0,40}email|(?:telefonu|telefon).{0,40}e-posta|e-posta adresin nedir|what.{0,10}email/i.test(heading)&&singleText.length===1?singleText[0]:null);
      if(email){
        if(record.emailSent&&Date.now()-(record.emailAttemptAt||0)<15000){await sleep(800);continue;}
        if((record.emailAttempts||0)>=3)return {outcome:'challenge',detail:'Aynı e-posta adımı üç kez ilerlemedi. Sayfadaki doğrulama mesajını kontrol edin.'};
        fill(email,command.payload.email);const next=await until(()=>button(/^(?:continue|next|send code|devam|ileri|kod gönder)(?:\s|$)/i),5000);
        if(!next)return {outcome:'challenge',detail:'E-posta devam düğmesi tanınmadı.'};
        await save({emailSent:true,requestedAt:Date.now()/1000,emailAttemptAt:Date.now(),emailAttempts:(record.emailAttempts||0)+1});next.click();await sleep(700);continue;
      }
      const fieldName=first(['input[name="name"]','input[name="full_name"]','input[autocomplete="name"]','input[placeholder*="full name" i]','input[placeholder="Ad"]'])||(/what.s your name|adın ne|adınız|tam adın|adını gir/i.test(heading)&&singleText.length===1?singleText[0]:null);
      const givenName=first(['input[autocomplete="given-name"]','input[name="first_name"]','input[name="firstName"]']);
      const familyName=first(['input[autocomplete="family-name"]','input[name="last_name"]','input[name="lastName"]']);
      if(givenName&&!record.nameSent){const parts=command.payload.name.trim().split(/\s+/);fill(givenName,parts.shift());if(familyName){if(!parts.length)return {outcome:'challenge',detail:'Meta soyadı istiyor. Tam ad bilgisi gerekli.'};fill(familyName,parts.join(' '));}}
      if(fieldName&&!record.nameSent){fill(fieldName,command.payload.name);const next=button(/^(?:continue|next|devam|ileri)(?:\s|$)/i);if(next){await save({nameSent:true});next.click();await sleep(700);continue;}}
      const birthday=first(['input[type="date"]']);
      if(birthday&&!record.birthdaySent){fill(birthday,command.payload.birthday);const next=button(/^(?:continue|next|devam|ileri)(?:\s|$)/i);if(next){await save({birthdaySent:true});next.click();await sleep(700);continue;}}
      const day=first(['select[name*="day" i]','select[aria-label="Gün"]','select[aria-label="Day"]']);
      const month=first(['select[name*="month" i]','select[aria-label="Ay"]','select[aria-label="Month"]']);
      const year=first(['select[name*="year" i]','select[aria-label="Yıl"]','select[aria-label="Year"]','input[name*="year" i]']);
      if(day&&month&&year&&!record.birthdaySent){
        const [y,m,d]=command.payload.birthday.split('-').map(Number),months=['january|ocak','february|şubat','march|mart','april|nisan','may|mayıs','june|haziran','july|temmuz','august|ağustos','september|eylül','october|ekim','november|kasım','december|aralık'];
        const dayOption=[...day.options].find(x=>Number(x.textContent)===d),monthOption=[...month.options].find(x=>new RegExp('^(?:'+months[m-1]+')$','i').test(x.textContent.trim()))||[...month.options].find(x=>Number(x.textContent)===m);
        if(!dayOption||!monthOption)return {outcome:'challenge',detail:'Doğum tarihi seçenekleri tanınmadı.'};
        fill(day,dayOption.value);fill(month,monthOption.value);fill(year,String(y));const next=button(/^(?:continue|next|devam|ileri)(?:\s|$)/i);if(next){await save({birthdaySent:true});next.click();await sleep(700);continue;}
      }
      const labels=['continue with email','use mobile number or email','use mobile number or email address','cep telefonu numarası veya e-posta adresi kullan','e-postayla devam','e-posta ile devam','create an account','create account','hesap oluştur','sign up','kaydol','log in','giriş yap','get started','başla','i agree','kabul ediyorum'];
      const action=[...document.querySelectorAll('button,[role="button"],a')].find(e=>visible(e)&&!e.disabled&&labels.includes(name(e).toLowerCase()));
      if(action){const signature=name(action)+'|'+location.pathname;if(signature!==lastAction||Date.now()-lastAt>30000){if(++actions>20)return {outcome:'challenge',detail:'Kayıt adımları beklenen biçimde ilerlemedi.'};lastAction=signature;lastAt=Date.now();await save({lastAction:signature});action.click();}}
      await sleep(700);
    }
    return {outcome:'challenge',detail:'Kayıt süresi doldu. Hesap hazır sayılmadı; profil korunuyor.'};
  }
  async function execute(command){
    if(command.payload?.mode==='background_edit'&&(command.kind==='archive'||
       command.kind==='cleanup_media'&&command.payload.scoped_cleanup!==true))
      throw Error('Bu modda yalnızca ürün sohbetinden indirme yapılır.');
    if(command.kind==='check_session')return checkAccount(command);
    const readOnly=['archive','cleanup_media','observe_prompt','observe_edit','save_edit'].includes(command.kind);
    const blocked=problem(readOnly);if(blocked&&!['archive','cleanup_media'].includes(command.kind))
      return {...blocked,...(readOnly?{}:{before_send:true})};
    if(command.kind==='signup')return signup(command);
    if(command.kind==='observe_prompt')return observeResponse(command);
    if(command.kind==='observe_edit'){
      const started=performance.now(),result=await observeResponse(command);
      return {...result,provider_wait_ms:Math.round(performance.now()-started)};
    }
    if(command.kind==='cleanup_media'){
      if(!globalThis.MetaCenterCleanup)return {outcome:'error',detail:'Medya temizleyicisi bu sayfada hazır değil.'};
      await until(()=>{try{return Boolean(globalThis.MetaGallery?.library());}catch{return false;}},30000);
      return globalThis.MetaCenterCleanup(command.payload,command.id);
    }
    if(command.kind==='archive'){
      if(!globalThis.MetaCenterArchive)return {outcome:'error',detail:'Kütüphane indiricisi bu sayfada hazır değil.'};
      await until(()=>{try{return Boolean(globalThis.MetaGallery?.library());}catch{return false;}},30000);
      return globalThis.MetaCenterArchive(command.payload);
    }
    if(!authenticated()){
      try{await until(authenticated,20000);}
      catch(e){return {outcome:e.outcome||'session_required',detail:e.outcome?e.message:'Üretim öncesinde açık Meta AI hesap oturumu doğrulanamadı.'};}
    }
    if(command.kind==='open_chat'){
      const newChat=button(/^(?:new chat|yeni sohbet)/i);
      if(newChat){newChat.click();await sleep(400);}
      else if(location.pathname!=='/')return {outcome:'error',detail:'Yeni sohbet düğmesi bulunamadı. Mevcut sohbete yeni hazırlık gönderilmedi.'};
      await until(composer);
      if(['background_edit','same_chat'].includes(command.payload.mode)){
        editAttachment=null;
        seriesAttachment=null;
        let status=editHomeStatus();
        if(!emptyEditHome(status)){
          try{await until(()=>emptyEditHome(status=editHomeStatus()),3500);}
          catch(error){
            if(error.outcome)throw error;
            return {outcome:'error',detail:'Boş bir ürün sohbeti doğrulanamadı. Ana sayfa '+Number(status.home)+
              ', yazı alanı '+Number(status.composer)+', kullanıcı mesajı '+status.users+', yanıt '+status.assistants+
              ', taslak uzunluğu '+status.draft_length+', ek önizleme '+status.previews+'.',diagnostic:status};
          }
        }
        return {outcome:'ok',empty_chat:true,chat_url:location.href};
      }
      return {outcome:'ok',chat_url:location.href};
    }
    if(command.kind==='upload_reference'){
      const isEdit=command.payload.mode==='background_edit';
      const series=command.payload.mode==='same_chat';
      if(series){
        if(command.payload.chat_url&&seriesRoom(location.href)!==seriesRoom(command.payload.chat_url))
          throw Error('Referansın ekleneceği kayıtlı üretim sohbeti doğrulanamadı.');
        if(seriesAttached(command))
          return {outcome:'ok',attached_sha256:seriesAttachment.sha,chat_url:location.href};
        if(editPreviews().length)throw Error('Sohbet yazı alanında kaynağı doğrulanamayan bir ek var.');
      }
      if(isEdit&&command.payload.single_image===true&&!Number.isSafeInteger(command.payload.image_sequence))
        throw Error('Referans görselin üretim sırası doğrulanamadı.');
      if(isEdit&&(location.pathname!=='/'||messages('user').length||messages('assistant').length))
        throw Error('Referans eklemek için yeni ve boş bir sohbet gerekli.');
      if(command.payload.first_prompt){
        const editor=await until(composer);
        const normalized=series?exactPrompt:x=>x.replace(/\s+/g,' ').trim();
        const draft=isEdit||series?editDraft(editor):editorValue(editor);
        if(draft&&normalized(draft)!==normalized(command.payload.first_prompt))throw Error('Yeni sohbetin yazı alanı boş değil; referans eklenmedi.');
        if(!draft){await fill(editor,command.payload.first_prompt);await sleep(500);}
        if(normalized(editorValue(editor))!==normalized(command.payload.first_prompt))throw Error('İlk prompt referans eklenmeden önce doğrulanamadı.');
      }
      const reference=await send('CENTER_REFERENCE',{id:command.id});
      const bytes=Uint8Array.from(atob(reference.data),c=>c.charCodeAt(0)),file=new File([bytes],reference.name,{type:reference.mime});
      if(isEdit||series){
        const digest=Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',bytes)),b=>b.toString(16).padStart(2,'0')).join('');
        if(digest!==command.payload.reference_id||editPreviews().length||
           isEdit&&(location.pathname!=='/'||messages('user').length||messages('assistant').length))
          throw Error('Kaynak fotoğraf veya sohbet doğrulanamadı.');
      }
      const input=isEdit||series?await editFileInput(file):await until(()=>document.querySelector('input[type="file"]'));
      const transfer=new DataTransfer();transfer.items.add(file);input.files=transfer.files;input.dispatchEvent(new Event('change',{bubbles:true}));
      if(isEdit||series){
        await until(()=>editPreviews().length,30000);
        await until(()=>!busy(),60000);
        const previews=editPreviews(),node=previews[0];
        if(previews.length!==1)throw Error('Sohbet alanında yüklenen görsele ait tek ek önizlemesi doğrulanamadı.');
        const attachment={run:command.payload.run_id,sha:command.payload.reference_id,sequence:command.payload.image_sequence,src:node.currentSrc||node.getAttribute('src')};
        if(series)seriesAttachment=attachment;
        else editAttachment=attachment;
        return {outcome:'ok',attached_sha256:attachment.sha,chat_url:location.href};
      }
      await until(()=>first(['main img[src^="blob:"]','main [data-testid*="attachment"]','main img[alt*="attachment" i]','main img[alt*="yükle" i]']),30000);
      await until(()=>!busy(),60000);return {outcome:'ok',chat_url:location.href};
    }
    if(command.kind==='send_prompt'||command.kind==='send_edit')return prompt(command);
    if(command.kind==='save_edit'){
      const output=await confirmedEditImage(command);
      let download;
      if(output.nativeOnly){
        const {run_id,reference_id,target_message_id,chat_url,output_key}=command.payload;
        download={nativeOnly:true,run_id,reference_id,target_message_id,chat_url,output_key};
        pendingEditDownloads.set(command.id,{command,nativeOnly:true,used:false});
      }else if(output.bytes){
        let binary='';
        for(let offset=0;offset<output.bytes.data.length;offset+=32768)
          binary+=String.fromCharCode(...output.bytes.data.subarray(offset,offset+32768));
        download={output_key:output.key,data:btoa(binary),sha256:output.bytes.sha};
      }else if(output.fromOriginalReply){
        download={url:output.url,output_key:output.key};
      }else{
        const filename=output.image.getAttribute('alt')?.match(/^gallery\/([^/\\<>:"|?*\u0000-\u001f]{1,180}\.(?:jpe?g|png|webp|avif))$/i)?.[1];
        download={url:output.url,output_key:output.key,native:true,filename};
        pendingEditDownloads.set(command.id,{command,url:output.url,used:false});
      }
      try{
        const saved=await send('CENTER_SAVE_EDIT',{id:command.id,...download});
        return {outcome:'ok',sha256:saved.sha256,output_key:output.key,method:saved.method,protected_keys:protectedAttachments()};
      }finally{pendingEditDownloads.delete(command.id);}
    }
    return {outcome:'error',detail:'Üretim komutu tanınmadı.'};
  }
  chrome.runtime.onMessage.addListener((message,sender,respond)=>{
    if(sender.id!==chrome.runtime.id)return false;
    if(message.type==='CENTER_CLICK_EDIT_DOWNLOAD'){
      clickEditDownload(message).then(respond,error=>respond({ok:false,clicked:false,error:error.message}));
      return true;
    }
    if(message.type==='CENTER_PROGRESS'){respond({running:active.has(message.id),diagnostic:{page:location.origin+location.pathname,observation:typeof active.get(message.id)==='object'?active.get(message.id):undefined,heading:text(document.querySelector('h1,h2')).slice(0,150),inputs:[...document.querySelectorAll('input,select')].filter(visible).map(x=>({tag:x.tagName,type:x.type,name:x.name,label:x.getAttribute('aria-label'),autocomplete:x.autocomplete,placeholder:x.placeholder})).slice(0,20),buttons:[...document.querySelectorAll('button,[role="button"]')].filter(visible).map(name).slice(0,20)}});return false;}
    if(message.type!=='CENTER_EXECUTE')return false;
    const command=message.command;
    if(!command?.id){respond({accepted:false});return false;}
    if(message.notBefore&&performance.timeOrigin<message.notBefore-50){respond({accepted:false});return false;}
    if(['archive','cleanup_media'].includes(command.kind)&&location.pathname.replace(/\/$/,'')!=='/create'){respond({accepted:false});return false;}
    if(active.has(command.id)){respond({accepted:true});return false;}
    active.set(command.id,true);respond({accepted:true});
    void (async()=>{
      try{await send('CENTER_START',{id:command.id});const result=await execute(command);await send('CENTER_RESULT',{id:command.id,result});}
      catch(e){try{await send('CENTER_RESULT',{id:command.id,result:{outcome:e.outcome||(['send_prompt','send_edit'].includes(command.kind)?'uncertain':'error'),detail:e.message}});}catch{}}
      finally{active.delete(command.id);}
    })();return false;
  });
  void send('CENTER_LINK').then(result=>{if(result.accountId)globalThis.__metaCenterAccount=result.accountId;}).catch(()=>{});
  setInterval(()=>void send('CENTER_TICK').catch(()=>{}),2000);
})();
