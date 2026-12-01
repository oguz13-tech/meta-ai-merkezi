'use strict';
const assert=require('node:assert/strict');
const path=require('node:path');
const {createHash}=require('node:crypto');
const {chromium}=require('playwright');
const reference=Buffer.from('fixture attachment'),sha=createHash('sha256').update(reference).digest('hex');
const base={mode:'background_edit',run_id:'test-run',reference_id:sha};
const prompt='Ürünü koru; fonu değiştir.';
async function execute(page,kind,payload){
  const id=kind+Date.now();
  await page.evaluate(command=>{
    window.runCommand=command;
    window.receiver({type:'CENTER_EXECUTE',command},{id:'fixture'},answer=>{if(!answer.accepted)throw Error('Command rejected');});
  },{id,kind,payload});
  await page.waitForFunction(id=>window.finished[id],id,{timeout:25000});
  return page.evaluate(id=>window.finished[id],id);
}
(async()=>{
  const browser=await chromium.launch({headless:true});
  try{
    const page=await browser.newPage();
    await page.route('**/*',route=>{
      if(route.request().resourceType()!=='document')return route.abort();
      return route.fulfill({contentType:'text/html',body:
        '<nav><button data-testid="user-menu-button">Hesap</button></nav><main><article></article><form><textarea>\u200b</textarea><input type="file" accept="application/pdf"><div data-testid="composer-add-attachment-button-skeleton">+</div><button data-testid="composer-add-attachment-button" type="button">+</button><button type="button" data-testid="composer-send-button">Gönder</button></form></main>'});
    });
    await page.goto('https://www.meta.ai/');
    await page.evaluate(({data,prompt})=>{
      window.finished={};window.downloads=[];window.sends=0;window.native=[];window.clicked=[];
      window.chrome={runtime:{id:'fixture',onMessage:{addListener(fn){window.receiver=fn;}},
        async sendMessage(message){
          if(message.type==='CENTER_RESULT')window.finished[message.id]=message.result;
          if(message.type==='CENTER_REFERENCE')return {ok:true,data,name:'fixture.png',mime:'image/png'};
          if(message.type==='CENTER_SAVE_EDIT'){

            if(message.nativeOnly){
              window.assertNative={...message};
              const click=overrides=>new Promise(resolve=>window.receiver({type:'CENTER_CLICK_EDIT_DOWNLOAD',
                ...message,...overrides},{id:'fixture'},resolve));
              const good=await click({type:'CENTER_CLICK_EDIT_DOWNLOAD'}),again=await click({type:'CENTER_CLICK_EDIT_DOWNLOAD'});
              window.nativeOnly=[good,again];return {ok:true,method:'chat_button',sha256:'native-confirmed'};
            }
            let method='chat_original';
            if(message.native){
              const {run_id,chat_url}=window.runCommand.payload;
              const ticket={type:'CENTER_CLICK_EDIT_DOWNLOAD',id:message.id,run_id,chat_url,output_key:message.output_key,url:message.url};
              const click=properties=>new Promise(resolve=>window.receiver({...ticket,...properties},{id:'fixture'},resolve));
              const wrong=await click({url:'https://cdn.fbcdn.net/stale.jpg'}),result=await click({}),duplicate=await click({});
              window.native.push({wrong,result,duplicate,filename:message.filename});
              if(result.clicked)method='chat_button';
            }
            window.downloads.push(message.data?{sha:message.sha256,data:message.data,key:message.output_key}:message.url);
            return {ok:true,sha256:message.sha256||'verified-output',method};
          }
          return {ok:true};
        }}};
      window.menuClicks=0;
      document.querySelector('[data-testid=composer-add-attachment-button]').onclick=()=>{
        window.menuClicks++;
        const input=document.createElement('input');input.type='file';input.hidden=true;input.accept='image/*';
        document.body.append(input);
        input.onchange=async()=>{
          const file=input.files[0];window.attachedData=btoa(String.fromCharCode(...new Uint8Array(await file.arrayBuffer())));
          const image=document.createElement('img');image.dataset.testid='attachment-preview';
          image.width=48;image.height=64;image.src=URL.createObjectURL(file);
          document.querySelector('form').append(image);
        };
      };
      document.querySelector('[data-testid=composer-send-button]').onclick=()=>{
        window.sends++;
        document.querySelector('article').innerHTML=
          '<div data-message-role="user" data-message-id="turn42"><div data-message-type="user"><span data-slot="text"></span></div><img src="https://cdn.fbcdn.net/uploaded-source.jpg"></div>'+
          '<div data-testid="assistant-message" data-streaming-complete="true">Tamam<img data-testid="generated-image" src="https://cdn.fbcdn.net/new-background.jpg"></div>';
        document.querySelector('[data-slot=text]').textContent=prompt;
        history.pushState({},'',window.sends===1?'/chat/fixture':'/chat/fixture-'+window.sends);
      };
    },{data:reference.toString('base64'),prompt});
    for(const name of ['common','gallery','production'])await page.addScriptTag({path:path.resolve(__dirname,'..',name+'.js')});
    await page.locator('textarea').fill('taslak');
    const notFresh=await execute(page,'open_chat',base);assert.equal(notFresh.outcome,'error');assert.equal(notFresh.diagnostic.draft_length,6);
    await page.locator('textarea').fill('\u200b');
    const fresh=await execute(page,'open_chat',base);assert.equal(fresh.empty_chat,true);
    const upload=await execute(page,'upload_reference',{...base,first_prompt:prompt});assert.equal(upload.attached_sha256,sha);
    assert.equal(await page.evaluate(()=>window.menuClicks),1);
    assert.equal(await page.evaluate(()=>window.attachedData),reference.toString('base64'));
    const result=await execute(page,'send_edit',{...base,text:prompt,produces_images:true,expected:1});
    assert.equal(result.outcome,'ok',JSON.stringify(result));
    const params={...base,text:prompt,...result};
    const wrong=await execute(page,'save_edit',{...params,target_message_id:'different-turn'});assert.equal(wrong.outcome,'error');
    const saved=await execute(page,'save_edit',params);assert.equal(saved.sha256,'verified-output');
    const tile=page.locator('img[data-testid=generated-image]');
    await tile.evaluate(el=>{const copy=el.cloneNode();copy.src='https://cdn.fbcdn.net/another.jpg';el.after(copy);});
    assert.equal((await execute(page,'observe_edit',{...params,produces_images:true,expected:1})).output_key,params.output_key);
    assert.equal((await execute(page,'save_edit',{...params,output_key:'missing-recorded-output'})).outcome,'error');
    await tile.last().evaluate(el=>el.remove());
    await tile.evaluate(el=>{el.src='https://cdn.fbcdn.net/uploaded-source.jpg';});
    assert.equal((await execute(page,'save_edit',params)).outcome,'error');
    assert.deepEqual(await page.evaluate(()=>window.downloads),['https://cdn.fbcdn.net/new-background.jpg']);
    await page.evaluate(async()=>{
      const root=document.querySelector('[data-testid=assistant-message]');
      const canvas=document.createElement('canvas');canvas.width=600;canvas.height=900;
      canvas.getContext('2d').fillRect(6,10,17,23);
      const file=await new Promise(resolve=>canvas.toBlob(resolve,'image/png'));
      window.artifactRaw=btoa(String.fromCharCode(...new Uint8Array(await file.arrayBuffer())));
      const img=new Image();img.alt='paten_1200x1800';img.width=120;img.src=URL.createObjectURL(file);
      const button=document.createElement('button');button.append(img);
      root.replaceChildren('İstediğiniz görsel hazır.',button);
      await img.decode();
    });
    const recovered=await execute(page,'observe_edit',{...base,text:prompt,chat_url:result.chat_url,produces_images:true,expected:1});
    assert.equal(recovered.outcome,'ok',JSON.stringify(recovered));
    const artifact=await execute(page,'save_edit',{...base,text:prompt,...recovered});
    const {downloads,raw}=await page.evaluate(()=>({downloads:window.downloads,raw:window.artifactRaw}));
    const artifactSha=createHash('sha256').update(Buffer.from(raw,'base64')).digest('hex');
    assert.equal(artifact.sha256,artifactSha);
    assert.deepEqual(downloads[1],{sha:artifactSha,data:raw,key:'chat-image:'+artifactSha});
    const fileUrl='https://cdn.fbsbx.com/v/t65.102178-21/test-asset.jpg?oh=one&oe=two';
    await page.evaluate(url=>{
      const article=document.querySelector('article');
      const reply=article.querySelector('[data-testid=assistant-message]');reply.replaceChildren('Düzenlenen ürün.');
      const chip=document.createElement('button');chip.setAttribute('aria-label','Medya önizlemesi');
      const image=document.createElement('img');image.dataset.testid='ur-image-tile';image.alt='gallery/paten_1200x1800.jpg';
      image.width=180;image.height=270;image.src=url;chip.append(image);
      const card=document.createElement('div');card.id='result-card';card.append(chip);reply.after(card);
      const make=(parent,label,id)=>{
        const button=document.createElement('button');button.setAttribute('aria-label',label);
        button.onclick=()=>window.clicked.push(id);parent.append(button);return button;
      };
      make(article.querySelector('[data-message-role=user]'),'İndir','source');
      make(card,'Ekle','plus');
      card.onmouseover=()=>{if(!card.querySelector('[aria-label="İndir"]'))make(card,'İndir','result');};
    },fileUrl);
    const fileResult=await execute(page,'observe_edit',{...base,text:prompt,chat_url:result.chat_url,produces_images:true,expected:1});
    assert.equal(fileResult.outcome,'ok',JSON.stringify(fileResult));
    const fileParams={...base,text:prompt,...fileResult};
    const downloadResult=await execute(page,'save_edit',fileParams);
    assert.equal(downloadResult.method,'chat_button',JSON.stringify(downloadResult));
    assert.equal(await page.evaluate(()=>window.downloads.at(-1)),fileUrl);
    const native=await page.evaluate(()=>window.native.at(-1));
    assert.equal(native.wrong.clicked,false);assert.equal(native.result.clicked,true);assert.equal(native.duplicate.clicked,false);
    assert.equal(native.filename,'paten_1200x1800.jpg');
    assert.deepEqual(await page.evaluate(()=>window.clicked),['result']);
    await page.evaluate(()=>{
      const card=document.querySelector('#result-card'),download=card.querySelector('[aria-label="İndir"]');
      card.append(download.cloneNode(true));
    });
    assert.equal((await execute(page,'save_edit',fileParams)).method,'chat_original');
    assert.deepEqual(await page.evaluate(()=>window.clicked),['result']);
    await page.evaluate(()=>{
      const card=document.querySelector('#result-card');card.onmouseover=null;
      card.querySelectorAll('[aria-label="İndir"]').forEach(node=>node.remove());
      const trigger=card.querySelector('button');
      trigger.onclick=()=>{
        window.clicked.push('viewer');
        const viewer=document.createElement('div');viewer.setAttribute('role','dialog');
        viewer.append(trigger.querySelector('img').cloneNode(true));
        const dl=document.createElement('button');dl.setAttribute('title','Download image');
        dl.onclick=()=>window.clicked.push('viewer-result');viewer.append(dl);document.body.append(viewer);
      };
    });
    assert.equal((await execute(page,'save_edit',fileParams)).method,'chat_button');
    assert.deepEqual(await page.evaluate(()=>window.clicked),['result','viewer','viewer-result']);
    await assert.rejects(execute(page,'archive',base),/Command rejected/);
    assert.equal((await execute(page,'observe_edit',{...base,text:prompt,chat_url:'https://www.meta.ai/chat/other'})).outcome,'error');
    assert.equal(await page.evaluate(()=>window.sends),1);
    await page.evaluate(()=>{
      document.querySelector('[role="dialog"]').remove();
      const start=document.createElement('button');start.textContent='Yeni sohbet';
      start.onclick=()=>{
        document.querySelector('article').replaceChildren();
        document.querySelector('form').querySelectorAll('img').forEach(node=>node.remove());
        document.querySelector('textarea').value='';
        history.pushState({},'','/');
      };
      document.querySelector('nav').append(start);
    });
    const chatUrls=[];
    for(const sequence of [1,2]){
      const single={...base,run_id:'classic-series',single_image:true,image_sequence:sequence};
      assert.equal((await execute(page,'open_chat',single)).empty_chat,true);
      if(sequence===1)assert.equal((await execute(page,'upload_reference',{...single,image_sequence:undefined,first_prompt:prompt})).outcome,'error');
      assert.equal((await execute(page,'upload_reference',{...single,first_prompt:prompt})).attached_sha256,sha);
      const send={...single,text:prompt,produces_images:true,expected:1};
      assert.equal((await execute(page,'send_edit',{...send,image_sequence:sequence+1})).before_send,true);
      await page.evaluate(()=>history.pushState({},'','/prompt/old'));
      assert.equal((await execute(page,'send_edit',send)).before_send,true);
      await page.evaluate(()=>history.pushState({},'','/'));
      const output=await execute(page,'send_edit',send);
      assert.equal(output.outcome,'ok',JSON.stringify(output));chatUrls.push(output.chat_url);
    }
    assert.equal(new Set(chatUrls).size,2);assert.equal(await page.evaluate(()=>window.sends),3);
    await page.evaluate(()=>{
      const initial=Date.now(),steady=performance.now();
      Date.now=()=>initial+Math.round((performance.now()-steady)*40);
      document.querySelector('[data-testid=assistant-message]').textContent='İsteğinizdeki kupa üzerinde yer alan Batman karakteri koruma altında olduğu için bu görseli birebir koruyarak e-ticaret görseline dönüştürme isteğinizi yerine getiremiyorum. Eğer başka bir ürün yüklerseniz yardımcı olabilirim.';
      const reply=document.querySelector('[data-testid=assistant-message]');
      for(const url of ['https://www.meta.ai/images/cot_logo_static/orbit.png','https://cdn.fbcdn.net/opaque-id.png']){
        const icon=new Image();icon.src=url;icon.width=32;icon.height=32;
        Object.defineProperties(icon,{naturalWidth:{value:240},naturalHeight:{value:240}});
        reply.prepend(icon);
      }
    });
    const observe={...base,text:prompt,chat_url:chatUrls.at(-1),target_message_id:'turn42',produces_images:true,expected:1};
    const denied=await execute(page,'observe_edit',observe);
    assert.equal(denied.provider_refusal,true);assert.equal(denied.response_complete,true);assert.match(denied.detail,/Batman/);
    assert.doesNotMatch(denied.detail,/başka bir ürün/);assert.equal(denied.chat_url,observe.chat_url);
    assert.equal(await page.evaluate(()=>MetaCore.goodChatUrl('https://www.meta.ai/images/cot_logo_static/orbit.png')),false);
    await page.evaluate(()=>{document.querySelector('[data-testid=assistant-message]').textContent='Görsel üzerinde çalışıyorum.';});
    const plain=await execute(page,'observe_edit',observe);
    assert.equal(plain.outcome,'uncertain');assert.equal(plain.provider_refusal,undefined);
    await page.evaluate(()=>{
      const reply=document.querySelector('[data-testid=assistant-message]');
      reply.textContent='Bu görseli tam istediğin şekilde oluşturamıyorum.';reply.dataset.streamingComplete='false';
      setTimeout(()=>{reply.textContent='Hazır.';
        const image=new Image();image.dataset.testid='generated-image';image.src='https://cdn.fbcdn.net/ready.jpg';reply.append(image);
        reply.dataset.streamingComplete='true';
      },700);
    });
    assert.equal((await execute(page,'observe_edit',observe)).outcome,'ok');
    await execute(page,'open_chat',base);
    await execute(page,'upload_reference',{...base,first_prompt:prompt});
    await page.evaluate(()=>{
      const button=document.querySelector('[data-testid=composer-send-button]'),original=button.onclick;
      button.onclick=()=>{original();document.querySelector('[data-testid=assistant-message]').textContent=
        'Bu görseli tam istediğin şekilde oluşturamıyorum. Kaynak fotoğraftaki ahşap çerçevenin üzerindeki TETRIS ve Omz Toyz yazıları korunuyor.';};
    });
    const directRefusal=await execute(page,'send_edit',{...base,text:prompt,expected:1,produces_images:true});
    assert.equal(directRefusal.provider_refusal,true);assert.match(directRefusal.detail,/TETRIS ve Omz Toyz/);
    assert.equal(await page.evaluate(()=>window.sends),4);
    const knownUrl='https://scontent.xx.fbcdn.net/v/t39.105495-1/930355229_1716830593162143_373594405660038920_n.webp?sdl=0';
    const key=await page.evaluate(url=>{
      const reply=document.querySelector('[data-testid=assistant-message]');reply.replaceChildren('Hazır.');
      const output=new Image();output.dataset.testid='ur-image-tile';output.src=url;output.alt='gallery/original.webp';reply.append(output);
      const decoration=new Image();decoration.src='https://unrelated.invalid/ui-image';decoration.setAttribute('role','presentation');
      Object.defineProperties(decoration,{naturalWidth:{value:400},naturalHeight:{value:400}});reply.append(decoration);
      return MetaCore.identity(url);
    },knownUrl);
    const pinned={...observe,chat_url:directRefusal.chat_url,target_message_id:directRefusal.target_message_id,output_key:key};
    assert.equal((await execute(page,'observe_edit',pinned)).output_key,key);
    assert.equal((await execute(page,'observe_edit',{...pinned,output_key:undefined})).output_key,key);
    assert.equal((await execute(page,'save_edit',pinned)).outcome,'ok');
    assert.equal(await page.evaluate(()=>window.downloads.at(-1)),knownUrl);
    await page.evaluate(()=>{window.hiddenNode=document.querySelector('[data-testid=assistant-message] img');window.hiddenNode.remove();});
    assert.equal((await execute(page,'save_edit',{...pinned,run_id:'other-work'})).outcome,'error');
    assert.equal((await execute(page,'save_edit',pinned)).outcome,'ok');
    assert.equal(await page.evaluate(()=>window.downloads.at(-1)),knownUrl);
    await page.evaluate(()=>{document.querySelector('[data-testid=assistant-message]').append(window.hiddenNode);});
    await page.evaluate(()=>{const root=document.querySelector('[data-testid=assistant-message]');root.append(root.querySelector('[data-testid=ur-image-tile]').cloneNode(true));});
    assert.equal((await execute(page,'save_edit',pinned)).outcome,'error');
    await page.evaluate(url=>{
      const root=document.querySelector('[data-testid=assistant-message]');root.replaceChildren('Hazır.');
      const image=document.createElement('img');image.alt='gallery/saved.webp';image.dataset.testid='ur-image-tile';
      image.scrollIntoView=()=>{image.src=url;};
      root.insertAdjacentElement('afterend',image);
    },knownUrl);
    assert.equal((await execute(page,'observe_edit',pinned)).output_key,key);
    await page.evaluate(url=>{
      document.querySelector('img[alt="gallery/saved.webp"]').remove();
      const box=document.createElement('div');box.setAttribute('aria-label','Öncesi ve sonrası görsel karşılaştırması');
      const before=document.createElement('img');before.src='https://cdn.fbsbx.com/m1/v/t0.71334-21/source.jpg';before.alt='';const clip=document.createElement('div');clip.style.clipPath='inset(0px 100% 0px 0px)';clip.append(before);box.append(clip);
      const after=document.createElement('img');after.alt='gallery/1129_144716.webp';after.setAttribute('data-nimg','1');
      after.scrollIntoView=()=>{after.src=url;};box.prepend(after);
      document.querySelector('[data-testid=assistant-message]').insertAdjacentElement('afterend',box);
    },knownUrl);
    assert.equal((await execute(page,'observe_edit',pinned)).output_key,key);
    assert.equal((await execute(page,'observe_edit',{...pinned,output_key:undefined})).output_key,key);
    assert.equal((await execute(page,'save_edit',pinned)).outcome,'ok');
    assert.equal(await page.evaluate(()=>window.downloads.at(-1)),knownUrl);
    await page.evaluate(()=>{
      document.querySelector('[aria-label="Öncesi ve sonrası görsel karşılaştırması"]').remove();
      document.querySelector('[data-testid=assistant-message]').replaceChildren('Bu Spider-Man figürlü motosiklet oyuncağının profesyonel ürün görselini oluşturamam.');
    });
    const declined=await execute(page,'observe_edit',{...pinned,output_key:undefined});
    assert.equal(declined.provider_refusal,true);
    await page.evaluate(()=>document.querySelector('[data-testid=assistant-message]').replaceChildren('Hangi arka planı tercih edersiniz?'));
    const textOnly=await execute(page,'observe_edit',{...pinned,output_key:undefined});
    assert.equal(textOnly.outcome,'uncertain');
    assert.equal(textOnly.observed_text_only,true);
    assert.equal(textOnly.reply_text,'Hangi arka planı tercih edersiniz?');
    assert.equal(textOnly.provider_refusal,undefined);
    assert.equal(textOnly.target_message_id,pinned.target_message_id);
    assert.equal(await page.evaluate(()=>window.sends),4);
    const placeholderParams=await page.evaluate(({pinned,key})=>{
      const user=document.querySelector('[data-message-role="user"]');const chatId=location.pathname.split('/').at(-1);
      user.dataset.messageId=chatId+'_7532772111706732463_user';
      const assistant=document.querySelector('[data-testid=assistant-message]');assistant.replaceChildren('Hazır.');
      const slider=document.createElement('div');slider.setAttribute('aria-label','Öncesi ve sonrası görsel karşılaştırması');
      const after=document.createElement('img');after.alt='gallery/image_20261129_144716.webp';after.height=1920;slider.append(after);
      const before=document.createElement('img');before.alt='';before.src='https://cdn.fbsbx.com/m1/v/t0.71334-21/reference.jpg';
      const clip=document.createElement('div');clip.style.clipPath='inset(0px 100% 0px 0px)';clip.append(before);slider.append(clip);
      const control=document.createElement('button');control.setAttribute('title','İndir');control.textContent='İndir';
      window.nativeOnlyClicks=0;control.onclick=()=>window.nativeOnlyClicks++;slider.append(control);assistant.append(slider);
      return {...pinned,chat_url:location.href,target_message_id:user.dataset.messageId,output_key:key};
    },{pinned,key});
    const reread=await execute(page,'observe_edit',placeholderParams);
    assert.equal(reread.output_key,key);assert.equal(reread.pinned_download_control,true);
    assert.equal(await page.evaluate(()=>window.nativeOnlyClicks),0);
    const restored=await execute(page,'save_edit',placeholderParams);
    assert.equal(restored.outcome,'ok');assert.equal(restored.method,'chat_button');
    assert.equal(await page.evaluate(()=>window.nativeOnlyClicks),1);
    assert.equal(await page.evaluate(()=>window.assertNative.url),undefined);
    assert.equal(await page.evaluate(()=>window.nativeOnly[0].clicked),true);
    assert.ok(!await page.evaluate(()=>window.nativeOnly[1].clicked));
    await page.evaluate(()=>{const c=document.querySelector('[aria-label="Öncesi ve sonrası görsel karşılaştırması"]');c.prepend(c.firstChild.cloneNode(true));});
    assert.equal((await execute(page,'save_edit',placeholderParams)).outcome,'error');
    assert.equal(await page.evaluate(()=>window.nativeOnlyClicks),1);
    console.log('Synthetic Chromium passed: isolated chats per image, exact attachment, one send per item, scoped chat button, matching turn, ambiguity and source rejection.');
  }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});

