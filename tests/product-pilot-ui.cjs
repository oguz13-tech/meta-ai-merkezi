'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');
const web = path.join(__dirname, '..', 'meta_ai_center', 'web');
const oldRecipe = { prompts: ['Eski talimat', '', '', ''], batch_size: 3, max_cycles: 1 };
const mainState = { accounts: [{id:'acc',label:'Test hesabı',state:'ready'}], runs:[], events:[], enrollments:[],
  counts:{ready:1,files:0}, queue_handoffs:[], flows:[], recipe:oldRecipe, settings:{}, mail:{} };
const base = 'http://127.0.0.1:19463';
const dataURL = 'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jdosAAAAASUVORK5CYII=';

(async () => {
  const browser = await chromium.launch({headless:true});
  try {
    const page = await browser.newPage();
    const requests = [], errors = [];
    let batch = null, items = [], mediaStats = {};
    let missingSourceOnce = true, limit = 2, available = ['acc'];
    page.on('pageerror', e => errors.push(e.message));
    page.on('console', e => { if(e.type()==='error') errors.push(e.text()); });
    await page.route(base+'/**', async route => {
      const req = route.request(), name = new URL(req.url()).pathname;
      const file = { '/':'index.html', '/app.js':'app.js', '/product-pilot.js':'product-pilot.js', '/style.css':'style.css' }[name];
      if (file) return route.fulfill({body:fs.readFileSync(path.join(web,file)), contentType:file.endsWith('.js')?'application/javascript':file.endsWith('.css')?'text/css':'text/html'});
      if (name === '/favicon.ico') return route.fulfill({status:204});
      if (name === '/ui/pilot-workbook') {
        const headers = req.headers();
        assert.equal(headers.authorization,'Bearer fixture');
        assert.equal(headers['x-workbook-name'],encodeURIComponent('Görselli liste.xlsx'));
        assert.equal(headers['content-type'],'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet');
        assert.equal(req.postDataBuffer().length,16 * 1024 * 1024 + 1);
        assert.equal(headers['x-product-limit'],'15000');
        assert.equal(headers['x-product-mode'],'cells');
        batch = {id:'large',filename:'Görselli liste.xlsx',status:'imported',created:15,scope_limit:15000};
        mainState.accounts.push(...['İkinci hesap','Üçüncü hesap','Meşgul hesap'].map((label,i) => ({id:'acc'+(i+2),label,state:'ready'})));
        available = ['acc','acc2','acc3'];
        items = [{id:'bulk1',sku:'TOPLU-1',sheet:'Sayfa1',cell:'A2',slot:1,status:'pending'}];
        return route.fulfill({json:{ok:true,batch_id:batch.id}});
      }
      const payload = req.method()==='POST' ? req.postDataJSON() : {};
      requests.push({name,payload});
      let result = {};
      if (name === '/ui/state') result = mainState;
      if (name === '/ui/queue-handoff') {
        assert.equal(payload.mode,'cells');
        assert.equal(payload.account_id,'new');
        mainState.queue_handoffs=[];
        result = {run_id:'existing-run',capacity_check:true};
      }
      if (name === '/ui/control' && payload.action === 'retry_media_cleanup') {
        assert.equal(payload.run_id,'series-cleanup');
        result={queued:1};
      }
      if (name === '/ui/retry-media-cleanup') {
        assert.deepEqual(payload,{batch_id:'large'});
        result={queued:0};
      }
      if (name === '/ui/pilot-state') result = {batches:batch?[batch]:[], batch, items, available_account_ids:available, account_limit:limit, default_prompt:'Ürünü koru. Arka planı değiştir.',
        stats:batch?.cell_jobs?{total:items.length,successful:items.filter(item=>item.status==='linked').length,...mediaStats}:undefined};
      if (name === '/ui/pilot-export') {
        const query = new URL(req.url()).searchParams;
        assert.equal(query.get('batch_id'), batch.id);
        const filename = query.get('kind') === 'excel' ? 'sonuc.xlsx' : 'kalite_raporu.csv';
        return route.fulfill({body:'Test dosyası',headers:{'Content-Disposition':`attachment; filename*=UTF-8''${filename}`}});
      }
      if (name === '/ui/pilot-import') {
        assert.equal(payload.filename,'liste.xlsx');
        assert.equal(payload.cell_jobs,true);
        batch = {id:'batch',filename:payload.filename,status:'imported',created:10};
        items = ['SKU-101','SKU-102'].map((sku,index) => ({id:'item'+(index+1),sku,sheet:'Ürünler',excel_row:4+index,slot:2,cell:'F'+(4+index),status:'pending',has_source:false,has_result:false}));
        result = {batch_id:batch.id};
      }
      if (name === '/ui/pilot-prompts') {
        assert.equal(payload.batch_id, batch.id);
        assert.equal(batch.status, 'imported');
        if (payload.prompt) batch.prompt = payload.prompt;
        for (const [id,text] of Object.entries(payload.item_prompts)) {
          items.find(i=>i.id===id).prompt_override = text;
        }
      }
      if (name === '/ui/pilot-start' && batch.id === 'large') {
        assert.deepEqual(payload.account_ids,['acc2','acc']);assert.equal('account_id' in payload,false);
        Object.assign(batch,{account_ids:payload.account_ids,account_id:payload.account_ids[0],status:'started',can_start:true,prompt:payload.prompt});
        items[0].assigned_account='acc2';
        limit = 1;
      } else if (name === '/ui/pilot-start') {
        const resumed = batch.status === 'started';
        const expected = {batch_id:'batch',account_id:'acc',prompt:'Yeni deneme talimatı'};
        if (!resumed) expected.item_prompts = {item1:'',item2:'Yalnız kutunun arka planını değiştir.'};
        if (resumed) expected.retry_setup = true;
        assert.deepEqual(payload, expected);
        for (const item of items) {
          item.prompt_override = payload.item_prompts?.[item.id] ?? item.prompt_override ?? '';
          item.effective_prompt = item.prompt_override || payload.prompt;
        }
        Object.assign(batch,{account_id:payload.account_id,prompt:payload.prompt,status:'started',can_start:!resumed,can_retry_setup:!resumed,can_retry_sources:false});
        items.forEach(item => Object.assign(item,{status:resumed?'quality_review':'paused',has_source:true,has_result:resumed,run_id:'run-'+item.id,can_retry_quality:true}));
        if (resumed) Object.assign(items[0], {status:'review',has_result:false,can_recover_reply:true});
        if (!resumed) mainState.accounts[0].state = 'session_required';
      }
      if (name === '/ui/pilot-recover-reply') {
        assert.deepEqual(payload,{item_id:'item1'});
        Object.assign(items[0],{status:'quality_review',has_result:true,can_recover_reply:false});
      }
      if (name === '/ui/pilot-preview') {
        if (missingSourceOnce && batch.status === 'imported' && payload.item_id === 'item2') {
          missingSourceOnce = false;
          return route.fulfill({json:{ok:false,error:'Kaynak sunucusu yanıt vermedi.'}});
        }
        result = {data:dataURL};
      }
      if (name === '/ui/pilot-review') {
        if (payload.item_id === 'item1') {
          assert.equal(payload.decision,'reject');
          assert.equal(payload.reason,'Arka plan değişmedi');
          assert.equal(payload.send_link,false);
          assert.equal(payload.run_id,'run-item1');
          Object.assign(items[0],{run_id:'retry1',status:'queued',has_result:false,detail:'Yeni sohbet için 2. deneme sırada.'});
          result.detail=items[0].detail;
        } else {
          assert.equal(payload.item_id,'item2');
          assert.equal(payload.decision,'approve');
          assert.equal(payload.send_link,true);
          Object.assign(items[1],{status:'linked',link:'https://images.example/102.png'});
        }
      }
      await route.fulfill({json:{ok:true,...result}});
    });
    await page.goto(base+'/#fixture');
    await page.waitForFunction(() => document.querySelector('#prompt1').value === 'Eski talimat');
    assert.equal(await page.locator('#production').isVisible(),true);
    const startMode = page.locator('#chat-mode');
    await startMode.selectOption({label:'Yeni bir sohbetle seri başlat'});
    await startMode.selectOption({label:'Kayıtlı sohbetten devam et'});
    assert.equal(await page.getByText('Talimatlar aynı sohbette ayrı mesajlar olarak gönderilir.',{exact:false}).isVisible(),true);
    await page.getByRole('button',{name:'Ürün arka planı · Excel',exact:true}).click();
    await page.locator('#pilot-limit').selectOption('20');
    await page.locator('#pilot-file').setInputFiles({name:'liste.xlsx',mimeType:'application/octet-stream',buffer:Buffer.from('fixture')});
    await page.getByRole('button',{name:'Listeyi hazırla'}).click();
    await page.getByRole('cell',{name:'SKU-101'}).waitFor();
    assert.equal(requests.some(x=>x.name==='/ui/pilot-start'), false);
    assert.equal(await page.locator('#pilot-start').isEnabled(), false);
    await page.locator('#pilot-account').selectOption('acc');
    await page.locator('#pilot-prompt').fill('Yeni deneme talimatı');
    const promptOf = sku => page.getByRole('row').filter({hasText:sku}).locator('[data-prompt-item]');
    const itemText = page.getByRole('textbox',{name:'Bu fotoğraf için talimat'});
    assert.equal(requests.filter(x=>x.name==='/ui/pilot-preview').length,0);
    await promptOf('SKU-101').click();
    await page.locator('#pilot-item-photo:visible').waitFor();
    assert.deepEqual(requests.filter(x=>x.name==='/ui/pilot-preview').map(x=>x.payload),[{item_id:'item1',kind:'source'}]);
    assert.equal(await itemText.inputValue(),'Yeni deneme talimatı');
    await itemText.fill('Beyaz stüdyo fonu.\nÜrünün gölgesini koru.');
    await page.waitForResponse(r=>r.url().endsWith('/ui/pilot-state'));
    assert.equal(requests.filter(x=>x.name==='/ui/pilot-preview').length,1);
    assert.equal(await itemText.inputValue(),'Beyaz stüdyo fonu.\nÜrünün gölgesini koru.');
    await page.locator('#pilot-item-save').click();
    await page.getByText('Talimatlar kaydedildi.').waitFor();
    await page.reload();
    await page.getByRole('button',{name:'Ürün arka planı · Excel',exact:true}).click();
    await promptOf('SKU-101').click();
    assert.equal(await itemText.inputValue(),'Beyaz stüdyo fonu.\nÜrünün gölgesini koru.');
    assert.equal(await page.locator('#pilot-prompt').inputValue(),'Yeni deneme talimatı');
    await page.getByRole('button',{name:'Ortak talimatı kullan'}).click();
    await promptOf('SKU-102').click();
    await page.getByRole('button',{name:'Fotoğrafı yeniden yükle'}).click();
    await page.locator('#pilot-item-photo:visible').waitFor();
    assert.equal(requests.filter(x=>x.name==='/ui/pilot-preview' && x.payload.item_id==='item2').length,2);
    assert.equal(requests.filter(x=>x.name==='/ui/pilot-start').length,0);
    await itemText.fill('Yalnız kutunun arka planını değiştir.');
    await page.locator('#pilot-account').selectOption('acc');
    await page.getByRole('button',{name:'Canlı denemeyi başlat'}).click();
    const resume = page.getByRole('button',{name:'Gönderime hazırlanamayan ürünleri yeniden dene ve devam et'});
    await resume.waitFor();
    await page.locator('#pilot-account-hint:visible').waitFor();
    assert.equal(await resume.isEnabled(),false);
    assert.equal(await page.locator('#pilot-account').inputValue(),'acc');
    await promptOf('SKU-101').click();
    assert.equal(await itemText.inputValue(),'Yeni deneme talimatı');
    assert.equal(await itemText.getAttribute('readonly'),'');
    await promptOf('SKU-102').click();
    assert.equal(await itemText.inputValue(),'Yalnız kutunun arka planını değiştir.');
    mainState.accounts[0].state = 'ready';
    await resume.click();
    assert.equal(requests.filter(x=>x.name==='/ui/pilot-start').length,2);
    await page.getByRole('row').filter({hasText:'SKU-101'}).getByRole('button',{name:'Kaynağı gör',exact:true}).click();
    const recoverReply = page.getByRole('button',{name:'Görseli aynı sohbetten indir'});
    await recoverReply.click();
    await recoverReply.waitFor({state:'hidden'});
    assert.equal(requests.filter(x=>x.name==='/ui/pilot-recover-reply').length,1);
    await page.locator('#pilot-result:visible').waitFor();
    await page.locator('#pilot-source:visible').waitFor();
    assert.equal(await page.locator('#pilot-submit-review').isEnabled(),false);
    await page.locator('#pilot-decision').selectOption('unchanged');
    await page.getByRole('button',{name:'Reddet ve yeni sohbette yeniden dene'}).click();
    await page.getByRole('cell',{name:/Yeni sohbet için 2. deneme/}).waitFor();
    await page.getByRole('row').filter({hasText:'SKU-102'}).getByRole('button',{name:'Karşılaştır',exact:true}).click();
    await page.locator('#pilot-decision').selectOption('approve');
    assert.equal(await page.locator('#pilot-send-link').isChecked(),true);
    await page.getByRole('button',{name:'Değerlendirmeyi kaydet'}).click();
    await page.getByRole('cell',{name:'Bağlantı hazır'}).waitFor();
    assert.equal(await page.getByRole('link',{name:'Link Merkezi’ndeki görseli aç'}).getAttribute('href'),'https://images.example/102.png');
    await page.locator('#pilot-limit').selectOption('15000');
    await page.locator('#pilot-file').setInputFiles({name:'Görselli liste.xlsx',mimeType:'application/octet-stream',buffer:Buffer.alloc(16 * 1024 * 1024 + 1)});
    await page.getByRole('button',{name:'Listeyi hazırla'}).click();
    await page.getByRole('heading',{name:'Görselli liste.xlsx'}).waitFor();
    assert.equal(requests.filter(x=>x.name==='/ui/pilot-start').length,2);
    const bulk = page.locator('#pilot-bulk-accounts'), startBulk = page.getByRole('button',{name:'Toplu işlemi başlat'});
    assert.equal(await page.locator('#pilot-account').isVisible(),false);
    assert.equal(await startBulk.isEnabled(),false);
    const first = bulk.getByRole('checkbox',{name:'Test hesabı'}), second = bulk.getByRole('checkbox',{name:'İkinci hesap'}), third = bulk.getByRole('checkbox',{name:'Üçüncü hesap'});
    await second.check();await first.check();
    assert.equal(await third.isEnabled(),false);
    assert.equal(await bulk.getByRole('checkbox',{name:'Meşgul hesap'}).count(),0);
    available = ['acc','acc3'];
    await page.getByText('Seçili hesaplardan biri artık uygun değil. Devam etmek için seçimini güncelle.').waitFor();
    assert.equal(await second.isChecked(),true);assert.equal(await startBulk.isEnabled(),false);
    available = ['acc','acc2','acc3'];
    await startBulk.click();
    const continueBulk = page.getByRole('button',{name:'Bekleyen ürünlerle devam et'});
    await continueBulk.waitFor();
    await page.getByText('Hesap · İkinci hesap').waitFor();
    assert.equal(await first.isChecked(),true);assert.equal(await second.isChecked(),true);
    assert.equal(await first.isEnabled(),false);assert.equal(await second.isEnabled(),false);
    assert.equal(await continueBulk.isEnabled(),true);
    await page.reload();await page.getByRole('button',{name:'Ürün arka planı · Excel',exact:true}).click();
    await second.waitFor();assert.equal(await second.isChecked(),true);
    await continueBulk.click();
    assert.equal(requests.filter(x=>x.name==='/ui/pilot-start').length,4);
    batch.can_start=false;items[0].status='source_wait';items[0].detail='Kaynak sunucusu 12:00 itibarıyla devam etmenizi istedi.';
    await page.getByRole('cell',{name:/Kaynak sunucusunun bekleme süresi/}).waitFor();
    assert.equal(await continueBulk.isVisible(),false);
    batch.can_start=true;batch.can_retry_sources=true;
    await continueBulk.waitFor();assert.equal(await continueBulk.isEnabled(),true);
    batch.can_balance = true;
    const balance = page.locator('#pilot-balance');
    const accountSummary = page.locator('#pilot-account-limit');
    const members = mainState.accounts.filter(a => batch.account_ids.includes(a.id));
    for (const member of members) member.state = 'quota';
    await accountSummary.filter({hasText: /Listede hazır hesap sayısı 0\. Genel havuzda 2 hesap hazır\./}).waitFor();
    assert.equal(await balance.isVisible(), true);
    assert.equal(await balance.isEnabled(), false);
    assert.equal(await continueBulk.isEnabled(), false);
    members[0].state = 'ready';
    await accountSummary.filter({hasText: /Listede hazır hesap sayısı 1\./}).waitFor();
    assert.equal(await balance.isEnabled(), false);
    members[1].state = 'ready';
    await accountSummary.filter({hasText: /Listede hazır hesap sayısı 2\./}).waitFor();
    assert.equal(await balance.isEnabled(), true);
    assert.equal(await continueBulk.isEnabled(), true);
    assert.equal(requests.filter(x => x.name === '/ui/pilot-balance').length, 0);
    const reviewed = requests.filter(x => x.name === '/ui/pilot-review').length;
    Object.assign(batch, {cell_jobs:1, finished:false, can_start:false});
    Object.assign(items[0], {status:'approved', has_source:true, has_result:true});
    await page.getByRole('cell',{name:/Kaliteyi geçti · Bağlantı sırada/}).waitFor();
    assert.equal(await page.getByRole('button',{name:'Karşılaştır',exact:true}).count(),0);
    Object.assign(batch, {finished:true, outputs_saved:true});
    Object.assign(items[0], {status:'linked', link:'https://images.example/large.png'});
    await page.getByText(/Excel ve rapor kaydedildi/).waitFor();
    await page.getByRole('button',{name:'Karşılaştır',exact:true}).click();
    await page.locator('#pilot-result:visible').waitFor();
    assert.equal(await page.locator('#pilot-verdict').isVisible(),false);
    assert.equal(await page.locator('#pilot-retry-link').isVisible(),false);
    assert.equal(requests.filter(x => x.name === '/ui/pilot-review').length,reviewed);
    for (const [button, filename] of [['Çıktı Excel’ini indir','sonuc.xlsx'],['Atlananlar raporunu indir','kalite_raporu.csv']]) {
      const [download] = await Promise.all([page.waitForEvent('download'),page.getByRole('button',{name:button}).click()]);
      assert.equal(download.suggestedFilename(),filename);
    }
    await page.getByRole('button',{name:'Üretim · Aynı sohbet',exact:true}).click();
    assert.equal(await page.locator('#production').isVisible(),true);
    assert.equal(await page.locator('#prompt1').inputValue(),'Eski talimat');
    assert.equal(await page.locator('#batch-size').inputValue(),'3');
    assert.equal(requests.filter(x=>['/ui/reference','/ui/start','/ui/draft','/ui/pilot-link'].includes(x.name)).length,0);
    mainState.queue_handoffs = [{mode:'cells',id:'large',title:'Görselli liste.xlsx',account_reasons:[{id:'acc',reason:'Meta görsel kotasının dolduğunu bildirdi.'}]}];
    const dialog = page.getByRole('dialog',{name:'Hesap bekliyor'});
    await dialog.getByText('Üretim, kullanılabilir bir hesap doğrulanınca devam eder.').waitFor();
    mainState.accounts.push({id:'new',label:'Yeni hesap',state:'ready'});
    await dialog.getByText('Test hesabı · Meta görsel kotasının dolduğunu bildirdi.').waitFor();
    await dialog.getByRole('option',{name:'Yeni hesap · Kota Bilinmiyor'}).waitFor({state:'attached'});
    await dialog.getByRole('combobox',{name:'Hesap',exact:true}).selectOption('new');
    await dialog.getByRole('button',{name:'Yeni hesap açıldı devam et'}).click();
    await dialog.waitFor({state:'hidden'});
    assert.equal(requests.filter(x=>x.name==='/ui/queue-handoff').length,1);
    assert.equal(requests.filter(x=>x.name==='/ui/pilot-start').length,4);
    mainState.runs=[{id:'series-cleanup',account_id:'acc',mode:'same_chat',state:'completed',phase:'repeat',
      created:10,cycle:1,generated:15,archived:15,requested:20,series_observed:15,series_verified:15,
      media_downloaded:15,media_deleted:13,media_pending:2,media_detail:'İki görselin silinmesi bekleniyor.'}];
    const series=page.locator('#runs').getByRole('row').filter({hasText:'Test hesabı'});
    await series.locator('.state.cleanup_media_pending').waitFor();
    assert.equal(await series.getByText('Tamamlandı',{exact:true}).count(),0);
    assert.equal(await series.getByText('İki görselin silinmesi bekleniyor.').count(),1);
    assert.equal(await series.locator('[data-count="media_downloaded"]').textContent(),'15');
    assert.equal(await series.locator('[data-count="media_deleted"]').textContent(),'13');
    assert.equal(await series.locator('[data-count="media_pending"]').textContent(),'2');
    await series.getByRole('button',{name:'Temizliği yeniden dene'}).click();
    assert.equal(requests.filter(x=>x.name==='/ui/control'&&x.payload.action==='retry_media_cleanup').length,1);
    assert.equal(await series.getByText('Tamamlandı',{exact:true}).count(),0);
    Object.assign(mainState.runs[0],{media_deleted:15,media_pending:0,media_detail:''});
    await series.getByText('Tamamlandı',{exact:true}).waitFor();
    assert.equal(await series.getByRole('button',{name:'Temizliği yeniden dene'}).count(),0);

    batch.cell_jobs=1;
    mediaStats={total:1,successful:0,media_downloaded:1,media_deleted:0,media_pending:1};
    Object.assign(items[0],{status:'linked',link:'https://images.example/large.png',
      media_downloaded:1,media_deleted:0,media_pending:1,media_detail:'Medya silme yanıtı bekleniyor.'});
    await page.getByRole('button',{name:'Ürün arka planı · Excel',exact:true}).click();
    const media=page.locator('#pilot-media-summary');
    const work=page.locator('#pilot-rows').getByRole('row').filter({hasText:'TOPLU-1'});
    await media.waitFor();
    await work.locator('.pending-cleanup').waitFor();
    assert.match(await work.locator('.pending-cleanup').textContent(),/^Temizlik bekliyor/);
    assert.equal(await work.getByRole('cell',{name:/^Bağlantı hazır/}).count(),0);
    assert.equal(await work.locator('[data-count="media_pending"]').textContent(),'1');
    assert.equal(await media.locator('[data-count="media_downloaded"]').textContent(),'1');
    assert.equal(await media.locator('[data-count="media_deleted"]').textContent(),'0');
    assert.equal(await media.locator('[data-count="media_pending"]').textContent(),'1');
    await media.getByRole('button',{name:'Temizliği yeniden dene'}).click();
    assert.equal(requests.filter(x=>x.name==='/ui/retry-media-cleanup').length,1);
    await page.getByText('Yeniden sıraya alınabilecek doğrulanmış temizlik kaydı bulunamadı.').waitFor();
    assert.equal(await work.getByRole('cell',{name:/^Bağlantı hazır/}).count(),0);
    Object.assign(mediaStats,{successful:1,media_deleted:1,media_pending:0});
    Object.assign(items[0],{media_deleted:1,media_pending:0,media_detail:''});
    await work.getByRole('cell',{name:/^Bağlantı hazır/}).waitFor();
    assert.equal(await media.locator('[data-count="media_deleted"]').textContent(),'1');
    assert.equal(await media.getByRole('button',{name:'Temizliği yeniden dene'}).isVisible(),false);
    assert.equal(requests.filter(x=>['/ui/pilot-start','/ui/start','/ui/pilot-link'].includes(x.name)).length,4);
    assert.deepEqual(errors,[]);
    console.log('Geçti: Mod 2 otomatik sonuç, isteğe bağlı karşılaştırma ve çıktı indirme. Eski kayıtların inceleme akışı da geçti.');
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exitCode=1; });

