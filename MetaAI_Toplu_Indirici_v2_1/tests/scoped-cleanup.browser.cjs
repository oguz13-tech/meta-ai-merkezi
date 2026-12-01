'use strict';

const assert=require('node:assert/strict'),path=require('node:path');
const {chromium}=require('playwright');
const root=path.resolve(__dirname,'..');
const png=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jdosAAAAASUVORK5CYII=','base64');
const old='fixture.fbcdn.net/old.png',one='fixture.fbcdn.net/result.png',two='cdn.fbsbx.com/v/product.jpg?asset=2';
const card=(key,id)=>'<div class="group/media-item" data-id="'+id+'"><img data-testid="generated-image" src="https://'+key+'"><button aria-label="Diğer seçenekler" onclick="openMenu(this)">...</button></div>';

(async()=>{
 const browser=await chromium.launch({headless:true}),page=await browser.newPage();
 const errors=[];page.on('pageerror',e=>errors.push(e.message));
 await page.route('**/*',route=>{
   const url=new URL(route.request().url());
   if(url.hostname==='www.meta.ai')return route.fulfill({contentType:'text/html',body:'<!doctype html><meta charset="utf-8">'});
   return route.fulfill({contentType:'image/png',body:png});
 });
 await page.goto('https://www.meta.ai/create');
 async function prepare(cards){
   await page.setContent('<!doctype html><meta charset="utf-8"><style>main{height:500px;overflow:auto} img{width:80px;height:80px} div[role]{padding:8px}</style><main><h1>Oluşturulanlar</h1>'+cards+'</main><script>'+
   'window.operations=[];window.openMenu=b=>{const card=b.closest("[data-id]"),menu=document.createElement("div");menu.role="menu";menu.innerHTML="<button role=menuitem>Sil</button>";document.body.append(menu);menu.firstChild.onclick=()=>{menu.remove();const d=document.createElement("div");d.role="alertdialog";d.innerHTML=card.dataset.id==="chat"?"<h2>Sohbeti sil</h2><button>Sil</button>":"<h2>Medyayı sil</h2><button>Sil</button>";document.body.append(d);d.querySelector("button").onclick=()=>{operations.push(card.dataset.id);card.remove();d.remove();};};};'+
   '</script>');
   for(const name of ['common.js','gallery.js','cleanup.js'])await page.addScriptTag({path:path.join(root,name)});
 }
 function cleanup(keys,allowed=keys){
   return page.evaluate(async ({keys,allowed})=>{
     const proofs=[],checked=[];
     const result=await MetaMediaCleanup.run(keys,{scoped:true,guard:async()=>{},
       authorize:async keys=>{checked.push(...keys);return keys.filter(k=>allowed.includes(k));},
       verified:async key=>proofs.push(key)});
     return {result,proofs,checked,operations};
   },{keys,allowed});
 }
 try{
   await prepare(card(old,'old')+card(one,'turn')+card(two+'&sig=volatile','product'));
   const success=await cleanup([one,two]);
   assert.equal(success.result.cleanup_complete,true);
   assert.deepEqual(success.result.removed_keys,[one,two]);
   assert.deepEqual(success.proofs,[one,two]);
   assert.deepEqual(success.operations,['turn','product']);
   assert.equal(await page.locator('[data-id=old]').count(),1);

   await prepare(card(old,'old')+card(one,'turn')+card(two,'denied'));
   const partial=await cleanup([one,two,'fixture.fbcdn.net/not-visible.png'],[one]);
   assert.equal(partial.result.cleanup_complete,false);
   assert.deepEqual(partial.result.removed_keys,[one]);
   assert.deepEqual(partial.result.absent_keys,[]);
   assert.deepEqual(partial.operations,['turn']);
   assert.equal(await page.locator('[data-id=denied]').count(),1);

   await prepare(card(old,'old')+card(one,'current')+card(one,'duplicate'));
   const ambiguous=await cleanup([one]);
   assert.equal(ambiguous.result.cleanup_complete,false);
   assert.deepEqual(ambiguous.checked,[]);
   assert.deepEqual(ambiguous.operations,[]);

   await prepare(card(one,'chat')+card(old,'old'));
   const wrongDialog=await cleanup([one]);
   assert.equal(wrongDialog.result.cleanup_complete,false);
   assert.match(wrongDialog.result.detail,/Sohbet silme onayı reddedildi/);
   assert.deepEqual(wrongDialog.operations,[]);
   assert.deepEqual(errors,[]);
   console.log('Scoped Media cleanup · 4 synthetic browser scenarios passed.');
 }finally{await browser.close();}
})().catch(error=>{console.error(error);process.exitCode=1;});
