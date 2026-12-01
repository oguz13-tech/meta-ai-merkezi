'use strict';
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const {chromium}=require('playwright');
const out=path.resolve(__dirname,'..','..','Merkez_test_kanitlari','password-gate-result.json');
(async()=>{const browser=await chromium.launch({headless:true});try{
 const results=[];
 for(const scenario of ['password-only','combined','combined-custom','existing-login'])for(const allowed of [false,true]){
  const page=await browser.newPage();await page.setContent('<main></main>');
  await page.evaluate(scenario=>{
   window.results=[];window.signupState={emailSent:true};window.secretReads=0;window.written=false;
   window.chrome={runtime:{id:'fixture',onMessage:{addListener(fn){window.listener=fn;}},async sendMessage(m){if(m.type==='CENTER_GET_SIGNUP')return {ok:true,state:window.signupState};if(m.type==='CENTER_SIGNUP_STATE'){Object.assign(window.signupState,m.state);return {ok:true};}if(m.type==='CENTER_SIGNUP_SECRET'){window.secretReads++;return {ok:true,password:'Synthetic-Only-Aa9!_123456789012345'};}if(m.type==='CENTER_RESULT')window.results.push(m.result);return {ok:true};}}};
   document.querySelector('main').innerHTML='<h1>Yeni bir parola oluştur</h1><input type="password" autocomplete="new-password"><div role="button">Devam</div>';
   if(scenario.startsWith('combined')){
    document.querySelector('main').innerHTML='<h1>Meta AI\'ı kullanmaya başla</h1><p>Meta Hesabını synthetic@grabmail.io adresini kullanarak oluşturacağız</p><select>'+Array.from({length:31},(_,i)=>`<option value="d${i+1}">${i+1}</option>`).join('')+'</select><select>'+['Ocak','Şubat','Mart','Nisan','Mayıs','Haziran','Temmuz','Ağustos','Eylül','Ekim','Kasım','Aralık'].map((x,i)=>`<option value="m${i}">${x}</option>`).join('')+'</select><select>'+[2026,1999].map(x=>`<option value="y${x}">${x}</option>`).join('')+'</select><input type="password"><div role="button">Devam</div><div role="button">Zaten bir hesabım var</div>';
    if(scenario==='combined-custom')for(const [i,select] of [...document.querySelectorAll('select')].entries()){
     const box=document.createElement('div');box.setAttribute('role','combobox');box.setAttribute('aria-label',['Gün Seç','Ay Seç','Yıl Seç'][i]);box.textContent=['Gün 23','Ay Kasım','Yıl 2026'][i];const choices=[...select.options].map(x=>x.textContent);select.replaceWith(box);box.onclick=()=>{const list=document.createElement('div');list.setAttribute('role','listbox');for(const choice of choices.filter(x=>i!==0||x!=='31'||document.querySelectorAll('[role=combobox]')[1].textContent==='Ağustos')){const option=document.createElement('div');option.setAttribute('role','option');option.textContent=choice;option.onclick=()=>{box.textContent=choice;list.remove();if(i===2&&choice==='1999')document.querySelector('input[type=password]').hidden=false;};list.append(option);}document.body.append(list);};
    }
    if(scenario==='combined-custom')document.querySelector('input[type=password]').hidden=true;
   }else if(scenario==='existing-login')document.querySelector('main').innerHTML='<h1>Parolanı gir</h1><input type="password" autocomplete="current-password"><div role="button">Devam</div>';
   const finish=()=>{document.querySelector('main').innerHTML='<textarea></textarea>';const nav=document.createElement('nav');nav.innerHTML='<div data-testid="user-menu-button">fixture</div>';document.body.prepend(nav);};
   document.querySelector('[role=button]').onclick=()=>{window.written=document.querySelector('input').value==='Synthetic-Only-Aa9!_123456789012345';window.dates=[...document.querySelectorAll('select')].map(x=>x.value);window.customDates=[...document.querySelectorAll('[role=combobox]')].map(x=>x.textContent);if(scenario==='combined-custom'){document.querySelector('main').innerHTML='<h1>Meta AI detaylarını düzenle</h1><input type="text" value="fixture_username"><input type="text"><div role="button" aria-disabled="true">Onayla</div>';const confirm=document.querySelector('[role=button]');setTimeout(()=>confirm.removeAttribute('aria-disabled'),1200);confirm.onclick=()=>{window.profileName=document.querySelectorAll('input')[1].value;finish();};}else finish();};
  },scenario);
  await page.addScriptTag({path:path.resolve(__dirname,'..','production.js')});
  await page.evaluate(allowed=>window.listener({type:'CENTER_EXECUTE',command:{id:'gate-'+allowed,kind:'signup',payload:{email:'synthetic@grabmail.io',name:'Synthetic Name',birthday:'1999-08-31',allow_password_creation:allowed}}},{id:'fixture'},()=>{}),allowed);
  await page.waitForFunction(()=>window.results.length===1,null,{timeout:10000});
  const result=await page.evaluate(()=>({outcome:window.results[0].outcome,reads:window.secretReads,written:window.written,dates:window.dates,customDates:window.customDates,profileName:window.profileName}));
  const permitted=allowed&&scenario!=='existing-login';
  assert.equal(result.outcome,permitted?'ok':'challenge');assert.equal(result.reads,permitted?1:0);assert.equal(result.written,permitted);if(permitted&&scenario==='combined')assert.deepEqual(result.dates,['d31','m7','y1999']);if(permitted&&scenario==='combined-custom'){assert.deepEqual(result.customDates,['31','Ağustos','1999']);assert.equal(result.profileName,'Synthetic Name');}results.push({scenario,allowed,...result});await page.close();
 }
 fs.writeFileSync(out,JSON.stringify({passed:true,kind:'synthetic password gate; no real account/password',results},null,2));console.log(JSON.stringify({passed:true,cases:results.length}));
}catch(e){fs.writeFileSync(out,JSON.stringify({passed:false,error:e.stack},null,2));throw e;}finally{await browser.close();}})().catch(e=>{console.error(e);process.exitCode=1;});
