'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {chromium}=require('playwright');
const out=path.resolve(__dirname,'..','..','Merkez_test_kanitlari','signup-dom-result.json');
(async()=>{const browser=await chromium.launch({headless:true});try{
 const page=await browser.newPage();
 await page.setContent('<main></main>');
 await page.evaluate(()=>{
   window.results=[];window.signupState={emailSent:true,emailAttempts:3,attemptCommand:'previous-attempt',requestedAt:Date.now()/1000-1200};window.stage=0;window.passwordUntouched=true;window.codeReads=0;
  window.chrome={runtime:{id:'fixture',onMessage:{addListener(fn){window.listener=fn;}},async sendMessage(m){if(m.type==='CENTER_GET_SIGNUP')return {ok:true,state:window.signupState};if(m.type==='CENTER_SIGNUP_STATE'){Object.assign(window.signupState,m.state);return {ok:true};}if(m.type==='CENTER_MAIL_CODE'){window.codeReads++;return {ok:true,code:'123456'};}if(m.type==='CENTER_RESULT')window.results.push(m.result);return {ok:true};}}};
  window.draw=()=>{const main=document.querySelector('main');
   const states=[['Giriş yap veya hesap oluştur','<div role="button">Cep telefonu numarası veya e-posta adresi kullan</div>'],['Cep telefonu numaran veya e-posta adresin nedir?','<input type="text"><div role="button">Devam</div>'],['Parolanı gir','<input type="password"><div role="button">Hesap oluştur</div>'],['Adın ne?','<input type="text"><div role="button">Devam</div>'],['Doğum tarihin nedir?','<input type="date"><div role="button">Devam</div>'],['Doğrulama kodunu gir','<input type="text"><div role="button">Doğrula</div>']];
   if(window.stage===6){main.innerHTML='<textarea></textarea>';const nav=document.createElement('nav');nav.innerHTML='<div data-testid="user-menu-button">fixture</div>';document.body.prepend(nav);return;}
   const [heading,form]=states[window.stage];main.innerHTML='<h1>'+heading+'</h1>'+form;
   main.querySelector('[role=button]').onclick=()=>{
    const input=main.querySelector('input');if(window.stage===1&&input.value!=='ours@grabmail.io')throw Error('Wrong email');if(window.stage===2)window.passwordUntouched=input.value==='';if(window.stage===3&&input.value!=='Deniz Arda')throw Error('Wrong name');if(window.stage===4&&input.value!=='1990-01-02')throw Error('Wrong date');if(window.stage===5&&input.value!=='123456')throw Error('Wrong code');window.stage++;window.draw();
   };
  };window.draw();
 });
 await page.addScriptTag({path:path.resolve(__dirname,'..','production.js')});
 await page.evaluate(()=>window.listener({type:'CENTER_EXECUTE',command:{id:'signup-fixture',kind:'signup',payload:{email:'ours@grabmail.io',name:'Deniz Arda',birthday:'1990-01-02'}}},{id:'fixture'},()=>{}));
 await page.waitForFunction(()=>window.results.length===1,null,{timeout:20000});
 const proof=await page.evaluate(()=>({result:window.results[0],stage:window.stage,passwordUntouched:window.passwordUntouched,codeReads:window.codeReads}));assert.equal(proof.result.outcome,'ok');assert.equal(proof.result.session_confirmed,true);assert.equal(proof.stage,6);assert.equal(proof.passwordUntouched,true);assert.equal(proof.codeReads,1);
 fs.writeFileSync(out,JSON.stringify({passed:true,kind:'synthetic Turkish signup DOM; no real signup or mail',...proof},null,2));console.log(JSON.stringify({passed:true,stages:6,passwordUntouched:true}));
}catch(e){fs.writeFileSync(out,JSON.stringify({passed:false,error:e.stack},null,2));throw e;}finally{await browser.close();}})().catch(e=>{console.error(e);process.exitCode=1;});
