'use strict';

(() => {
  const panel = $('product-pilot');
  const input = $('pilot-file');
  const prompts = $('pilot-prompt');
  const itemText = $('pilot-item-text');
  const accounts = $('pilot-account');
  const bulkChoices = $('pilot-account-choices');
  let bulkSelection = new Set(), bulkChoicesKey = '';
  let model = { batches: [], batch: null, items: [] };
  let currentPage = 1;
  let batchId = '', formId = '', selectedItem = '', previewSignature = '';
  let accountsSignature = '', batchMenuSignature = '', rowsSignature = '';
  let generation = 0, busy = false, timer = 0, pending = false, stateAvailable = false;
  let editingId = '', commonDraft = null;
  let photoRequest = 0;
  const itemDrafts = new Map();

  const names = {
    pending: 'Başlatılmayı bekliyor', preparing: 'Fotoğraf hazırlanıyor', source_wait: 'Kaynak sunucusunun bekleme süresi',
    queued: 'Sırada', running: 'Meta AI çalışıyor', review: 'İnceleme gerekli',
    quality_review: 'Görsel kontrolü bekliyor', rejected: 'Reddedildi', quality_skipped: 'Atlandı — kalite doğrulanamadı',
    approved: 'Onaylandı', linking: 'Link Merkezi’ne gönderiliyor',
    link_error: 'Bağlantı oluşturulamadı', linked: 'Bağlantı hazır',
    failed: 'İşlem başarısız', paused: 'Duraklatıldı', quota: 'Hesap sınırına ulaşıldı',
    waiting: 'Bekliyor', offline: 'Bağlantı bekliyor', cancelled: 'İptal edildi',
    session_required: 'Hesaba giriş gerekiyor', completed: 'Tamamlandı'
  };

  function statusText(value, detail='') {
    if (model.batch?.cell_jobs && value === 'approved') return 'Kaliteyi geçti · Bağlantı sırada';
    if(value==='review'&&detail.startsWith('Meta AI görsel üretme isteğini reddetti.'))return 'Meta görsel üretmeyi reddetti';
    if(value==='review'&&detail.startsWith('Sohbette metin yanıtı görüldü'))return 'Meta metinle yanıt verdi';
    return names[value] || value || '';
  }
  function itemStatusText(item){
    return mediaCleanupPending(item)?labels.cleanup_media_pending:statusText(item.status,item.detail);
  }
  function message(value, error = false) {
    const el = $('pilot-status');
    el.hidden = !value;
    el.classList.toggle('error', error);
    el.textContent = value;
  }
  function currentItem() {
    return model.items.find(item => item.id === selectedItem);
  }
  function canCompare(item) {
    return !model.batch?.cell_jobs || model.batch.finished || item.can_recover_reply;
  }
  function itemOverride(item) {
    return itemDrafts.get(item.id) ?? item.prompt_override ?? '';
  }
  function promptChanges() {
    return Object.fromEntries([...itemDrafts].map(([id, value]) => [id, value.trim() ? (model.batch?.cell_jobs ? value : value.trim()) : '']));
  }
  function closeItemEditor() {
    editingId = '';
    $('pilot-item-editor').hidden = true;
    $('pilot-item-photo').removeAttribute('src');
  }
  async function showEditorPhoto() {
    const itemId = editingId;
    if (!itemId) return;
    const version = ++photoRequest;
    const current = () => version === photoRequest && editingId === itemId;
    const img = $('pilot-item-photo'), info = $('pilot-item-photo-info'), retry = $('pilot-item-photo-retry');
    img.hidden = true;
    img.removeAttribute('src');
    retry.hidden = true;
    info.textContent = 'Kaynak fotoğraf yükleniyor…';
    try {
      const result = await api('/ui/pilot-preview', {item_id:itemId,kind:'source'});
      if (!current()) return;
      img.src = result.data;
      await img.decode();
      if (!current()) return;
      img.hidden = false;
      info.textContent = '';
    } catch (error) {
      if (!current()) return;
      info.textContent = 'Kaynak fotoğraf açılamadı. ' + error.message;
      retry.hidden = false;
    }
  }
  function renderItemEditor() {
    const item = model.items.find(row => row.id === editingId);
    if (!item) return closeItemEditor();
    const fresh = model.batch.status === 'imported';
    const custom = itemOverride(item);
    const inherited = prompts.value;
    $('pilot-item-editor').hidden = false;
    $('pilot-item-title').textContent = item.sku + ' · ' + item.sheet + ' · ' + item.cell + ' · Görsel ' + item.slot;
    const value = fresh ? (custom || inherited) : (item.effective_prompt || custom || inherited);
    // Polling must preserve selection, caret and a temporarily empty edit.
    if (itemText.value !== value && !(fresh && document.activeElement === itemText)) {
      itemText.value = value;
    }
    itemText.readOnly = !fresh || busy;
    $('pilot-item-actions').hidden = !fresh;
    $('pilot-item-reset').disabled = busy || !custom.trim();
    $('pilot-item-mode').textContent = custom.trim() ? 'Bu fotoğrafa özel talimat.' : 'Bu fotoğraf ortak talimatı kullanıyor.';
  }
  function rowPromptLabel(item) {
    return itemOverride(item).trim() ? 'Özel talimat' : 'Ortak talimat';
  }
  function clearPromptDrafts() {
    commonDraft = null;
    itemDrafts.clear();
  }
  function resetReview() {
    selectedItem = '';
    previewSignature = '';
    $('pilot-review').hidden = true;
    $('pilot-decision').value = '';
    $('pilot-send-link').checked = true;
    for (const kind of ['source', 'result']) {
      const img = $('pilot-' + kind);
      img.hidden = true;
      img.removeAttribute('src');
    }
  }
  function externalLink(url) {
    try {
      const link = new URL(url);
      return ['http:', 'https:'].includes(link.protocol) ? link.href : '';
    } catch { return ''; }
  }

  async function loadImage(item, kind, signature) {
    const img = $('pilot-' + kind);
    const info = $('pilot-' + kind + '-info');
    img.hidden = true;
    img.removeAttribute('src');
    if (!item['has_' + kind]) {
      info.textContent = kind === 'source' ? 'Kaynak fotoğraf henüz indirilmedi.' : 'Düzenlenen fotoğraf henüz hazır değil.';
      return;
    }
    info.textContent = 'Fotoğraf yükleniyor…';
    try {
      const response = await api('/ui/pilot-preview', { item_id: item.id, kind });
      if (signature !== previewSignature) return;
      img.src = response.data;
      await img.decode();
      if (signature !== previewSignature) return;
      img.hidden = false;
      info.textContent = '';
    } catch (e) {
      if (signature === previewSignature) info.textContent = 'Fotoğraf açılamadı. ' + e.message;
    }
    if (signature === previewSignature) controls();
  }

  function renderReview() {
    const item = currentItem();
    if (!item || !canCompare(item)) return resetReview();
    $('pilot-review').hidden = false;
    $('pilot-review-title').textContent = 'Görsel karşılaştırması · ' + item.sku;
    $('pilot-review-info').textContent = item.sheet + ' · ' + item.cell + ' · Görsel ' + item.slot;
    const signature = JSON.stringify([item.id, item.run_id, item.has_source, item.has_result]);
    if (signature !== previewSignature) {
      previewSignature = signature;
      $('pilot-decision').value = '';
      void loadImage(item, 'source', signature);
      void loadImage(item, 'result', signature);
    }
    $('pilot-verdict').hidden = Boolean(model.batch?.cell_jobs) || item.status !== 'quality_review';
    $('pilot-recover-reply').hidden = !item.can_recover_reply;
    const linkInfo = $('pilot-link-info');
    linkInfo.replaceChildren();
    const url = externalLink(item.link);
    if (url) {
      const link = document.createElement('a');
      link.href = url;
      link.textContent = 'Link Merkezi’ndeki görseli aç';
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      linkInfo.append(link);
    } else {
      linkInfo.textContent = item.media_detail || item.detail || itemStatusText(item);
    }
    linkInfo.hidden = !linkInfo.textContent;
    const linkButton = $('pilot-retry-link');
    linkButton.hidden = item.status !== 'link_error' && (model.batch?.cell_jobs || item.status !== 'approved');
    linkButton.textContent = item.status === 'approved' ? 'Link Merkezi’ne gönder' : 'Link Merkezi’ni yeniden dene';
  }
  function isBulk(batch) { return Number(batch?.scope_limit) === 15000; }
  function assignedAccounts(batch) {
    return batch.account_ids?.length ? batch.account_ids : batch.account_id ? [batch.account_id] : [];
  }
  function renderBulkAccounts(fresh) {
    const labels = new Map((state?.accounts || []).map(account => [account.id, account.label]));
    const available = model.available_account_ids || [];
    const ids = fresh ? [...new Set([...available, ...bulkSelection])] : [...bulkSelection];
    const signature = JSON.stringify(ids.map(id => [id, labels.get(id)]));
    if (signature !== bulkChoicesKey) {
      bulkChoicesKey = signature;
      bulkChoices.replaceChildren(...ids.map(id => {
        const label = document.createElement('label'), checkbox = document.createElement('input');
        checkbox.type = 'checkbox';
        checkbox.value = id;
        label.className = 'choice';
        label.append(checkbox, document.createTextNode(labels.get(id) || id));
        return label;
      }));
    }
    for (const box of bulkChoices.querySelectorAll('input')) box.checked = bulkSelection.has(box.value);
  }
  function controls() {
    const disabled = busy || !stateAvailable || closingApp || connectionFailed || !state;
    const batch = model.batch;
    const fresh = batch?.status === 'imported';
    const bulk = isBulk(batch);
    const limit = model.account_limit || 1, available = model.available_account_ids || [];
    const pool = state?.accounts || [];
    const memberIds = new Set(bulk && !fresh ? assignedAccounts(batch) : []);
    const members = pool.filter(account => memberIds.has(account.id));
    const readyMembers = members.filter(account => account.state === 'ready').length;
    const membersReady = memberIds.size > 0 && readyMembers === memberIds.size;
    const selectedAvailable = [...bulkSelection].every(id => available.includes(id));
    const accountReady = bulk ? (fresh ? bulkSelection.size > 0 && selectedAvailable && bulkSelection.size <= limit :
      members.some(account => account.state === 'ready' && available.includes(account.id))) :
      state?.accounts?.some(a => a.state === 'ready' &&
        (!fresh && batch?.cell_jobs ? assignedAccounts(batch).includes(a.id) : a.id === accounts.value));
    const bulkOption = $('pilot-limit').querySelector('option[value="15000"]');
    // Static files can be updated before the running center process restarts.
    const bulkEnabled = Number.isInteger(state?.settings?.production_profiles) || Number.isInteger(model.account_limit);
    bulkOption.disabled = !bulkEnabled;
    bulkOption.title = bulkEnabled ? '' : 'Toplu işlem için güncellenen merkezi yeniden açın.';
    if (!bulkEnabled) $('pilot-limit').value = '20';
    $('pilot-import').disabled = disabled || !input.files.length;
    $('pilot-batches').disabled = disabled;
    prompts.readOnly = !fresh || busy;
    const dirty = commonDraft !== null || itemDrafts.size > 0;
    for (const id of ['pilot-save-prompts', 'pilot-item-save']) {
      $(id).disabled = disabled || !fresh || !dirty || !prompts.value.trim();
    }
    $('pilot-save-prompts').hidden = !fresh;
    itemText.readOnly = !fresh || disabled;
    accounts.disabled = disabled || !fresh;
    $('pilot-bulk-accounts').disabled = disabled || !fresh;
    if (bulk) {
      for (const box of bulkChoices.querySelectorAll('input'))
        box.disabled = !box.checked && (bulkSelection.size >= limit || !available.includes(box.value));
      const summary = $('pilot-account-limit');
      if (fresh) {
        summary.textContent = 'En fazla ' + limit + ' hesap seçebilirsin. ' +
          (available.length ? bulkSelection.size + ' hesap seçildi.' : 'Şu anda bu iş için uygun hesap yok.');
      } else {
        const poolReady = pool.filter(account => account.state === 'ready').length;
        const quotaCount = members.filter(account => account.state === 'quota').length;
        const waiting = (state?.queue_handoffs || []).some(work => work.mode === 'cells' && work.id === batch.id);
        summary.textContent = (waiting ? 'Hesap bekliyor. ' : '') +
          'Bu listeye ' + memberIds.size + ' hesap atandı. Listede hazır hesap sayısı ' + readyMembers +
          '. Genel havuzda ' + poolReady + ' hesap hazır.' +
          (quotaCount ? ' Atanan hesaplardan ' + quotaCount + ' tanesi kota bekliyor.' : '');
      }
    }
    $('pilot-balance').hidden = !batch?.can_balance;
    $('pilot-balance').disabled = disabled || !batch?.can_balance || !membersReady;
    const startable = batch?.can_start ?? fresh;
    $('pilot-start').hidden = !startable;
    $('pilot-start').textContent = fresh ? (bulk ? 'Toplu işlemi başlat' : 'Canlı denemeyi başlat') :
      batch?.can_retry_setup ? 'Gönderime hazırlanamayan ürünleri yeniden dene ve devam et' : 'Bekleyen ürünlerle devam et';
    $('pilot-start').disabled = disabled || !batch || !model.items.length || !accountReady || !prompts.value.trim() || !startable;
    const decision = $('pilot-decision').value;
    $('pilot-link-choice').hidden = decision !== 'approve';
    const reject = decision && decision !== 'approve';
    $('pilot-submit-review').textContent = reject
      ? (currentItem()?.can_retry_quality ? 'Reddet ve yeni sohbette yeniden dene' : 'Görseli reddet')
      : 'Değerlendirmeyi kaydet';
    $('pilot-submit-review').disabled = disabled || Boolean(batch?.cell_jobs) || !decision || currentItem()?.status !== 'quality_review' || $('pilot-result').hidden || $('pilot-source').hidden;
    $('pilot-retry-media').disabled = disabled || !(model.stats?.media_pending>0);
    $('pilot-retry-link').disabled = disabled;
    $('pilot-recover-reply').disabled = disabled;
  }
  function render() {
    const batch = model.batch;
    const batches = model.batches;
    const fresh = batch?.status === 'imported';
    const menu = JSON.stringify(batches.map(b => [b.id, b.filename, b.created]));
    if (menu !== batchMenuSignature) {
      batchMenuSignature = menu;
      const options = batches.map(b => {
        const date = b.created ? ' · ' + new Date(b.created * 1000).toLocaleString('tr-TR') : '';
        return new Option(b.filename + date, b.id);
      });
      $('pilot-batches').replaceChildren(...options);
    }
    $('pilot-batches-field').hidden = !batches.length;
    $('pilot-batches').value = batch?.id || '';
    $('pilot-setup').hidden = !batch;
    $('pilot-list').hidden = !batch;
    $('pilot-exports').hidden = !batch?.cell_jobs;
    $('pilot-media-summary').hidden = !batch?.cell_jobs;
    $('pilot-media-column').hidden = !batch?.cell_jobs;
    $('pilot-retry-media').hidden = !batch?.cell_jobs || !(model.stats?.media_pending>0);
    if (!batch) { resetReview(); closeItemEditor(); controls(); return; }

    const ready = (state?.accounts || []).filter(a => a.state === 'ready' || a.id === batch.account_id);
    if (batch.account_id && !ready.some(a => a.id === batch.account_id)) {
      ready.push({id: batch.account_id, label: 'Denemede kayıtlı hesap'});
    }
    const accountKey = JSON.stringify(ready.map(a => [a.id, a.label]));
    if (accountsSignature !== accountKey) {
      const preserve = accounts.value;
      accountsSignature = accountKey;
      accounts.replaceChildren(new Option('Hazır hesap seç', ''), ...ready.map(a => new Option(a.label, a.id)));
      accounts.value = preserve || '';
    }
    const bulk = isBulk(batch);
    $('pilot-single-account').hidden = bulk;
    $('pilot-bulk-accounts').hidden = !bulk;
    if (formId !== batch.id) {
      formId = batch.id;
      accounts.value = batch.account_id || '';
      bulkSelection = new Set(assignedAccounts(batch));
      clearPromptDrafts();
      closeItemEditor();
      resetReview();
    }
    if (!fresh) {
      accounts.value = batch.account_id || '';
      if (bulk) bulkSelection = new Set(assignedAccounts(batch));
      clearPromptDrafts();
    }
    if (bulk) renderBulkAccounts(fresh);
    if (commonDraft === null) prompts.value = batch.prompt || model.default_prompt || '';
    const accountHint = $('pilot-account-hint');
    accountHint.hidden = fresh ? ready.some(a => a.state === 'ready') : !batch.can_start || ready.some(a => a.id === batch.account_id && a.state === 'ready');
    accountHint.textContent = fresh ? 'Önce Hesap havuzu bölümünde bir hesabın oturumunu kontrol et.' : 'Devam etmek için Hesap havuzu bölümünde bu hesabın oturumunu doğrula.';
    if (bulk) {
      const unavailable = [...bulkSelection].some(id => !(model.available_account_ids || []).includes(id));
      accountHint.hidden = !unavailable || (!fresh && !batch.can_start);
      accountHint.textContent = fresh ? 'Seçili hesaplardan biri artık uygun değil. Devam etmek için seçimini güncelle.' :
        'Devam etmek için atanmış hesapların durumunu Hesap havuzunda kontrol et.';
    }
    $('pilot-batch-title').textContent = batch.filename;
    const total = model.stats?.total ?? model.items.length;
    $('pilot-count').textContent = total.toLocaleString('tr-TR') + (batch.cell_jobs ? ' görsel hücresi' : ' ürün');
    const pages = Math.max(1, Math.ceil(total / (model.page_size || 50)));
    currentPage = model.page || 1;
    $('pilot-pagination').hidden = pages <= 1;
    $('pilot-page-number').textContent = currentPage + ' / ' + pages;
    $('pilot-prev').disabled = currentPage <= 1;
    $('pilot-next').disabled = currentPage >= pages;
    const downloaded = model.stats?.downloaded ?? model.items.filter(i => i.has_result).length;
    const approved = model.stats?.approved ?? model.items.filter(i => ['approved', 'linking', 'linked', 'link_error'].includes(i.status)).length;
    const rejected = model.stats?.rejected ?? model.items.filter(i => i.status === 'rejected').length;
    if (batch.cell_jobs) {
      const stats = model.stats || {};
      const errors = (stats.link_error || 0) + (stats.source_error || 0) + (stats.run_error || 0);
      const summary = [`${stats.successful || 0} bağlantı hazır`, `${stats.skipped || 0} kalite nedeniyle atlandı`];
      if (errors) summary.push(`${errors} işlem hatası`);
      if (batch.output_error) summary.push(`Çıktı yazma hatası. ${batch.output_error}`);
      else if (batch.finished) summary.push('Excel ve rapor kaydedildi');
      else if (batch.outputs_pending) summary.push('Excel ve rapor hazırlanıyor');
      $('pilot-progress').textContent = summary.join(' · ');
    } else {
      $('pilot-progress').textContent = downloaded + ' indirildi · ' + approved + ' onaylandı · ' + rejected + ' reddedildi';
    }
    if(batch.cell_jobs) $('pilot-media-stats').innerHTML=mediaCountsMarkup(model.stats);
    const accountLabels = new Map((state?.accounts || []).map(account => [account.id, account.label]));
    const signature = JSON.stringify([batch.id, batch.finished, batch.cell_jobs, model.items, bulk && model.items.map(item => accountLabels.get(item.assigned_account))]);
    if (rowsSignature !== signature) {
      rowsSignature = signature;
      const rows = model.items.map(item => {
        const tr = document.createElement('tr');
        const sku = tr.insertCell();
        sku.textContent = item.sku;
        const cell = tr.insertCell();
        cell.textContent = item.sheet + ' · ' + item.cell;
        const slot = document.createElement('small');
        slot.textContent = 'Görsel ' + item.slot;
        cell.append(slot);
        const promptButton = document.createElement('button');
        promptButton.className = 'text-button';
        promptButton.dataset.promptItem = item.id;
        promptButton.textContent = rowPromptLabel(item);
        tr.insertCell().append(promptButton);
        const status = tr.insertCell();
        status.textContent = itemStatusText(item);
        if(mediaCleanupPending(item)) status.classList.add('pending-cleanup');
        if (bulk && item.assigned_account) {
          const owner = document.createElement('small');
          owner.textContent = 'Hesap · ' + (accountLabels.get(item.assigned_account) || item.assigned_account);
          status.append(owner);
        }
        const detailText=mediaCleanupPending(item)?item.media_detail:item.detail;
        if (detailText) {
          const detail = document.createElement('small');
          detail.textContent = detailText;
          status.append(detail);
        }
        if(batch.cell_jobs) tr.insertCell().innerHTML=mediaCountsMarkup(item);
        const action = tr.insertCell();
        if ((item.has_source || item.has_result) && canCompare(item)) {
          const btn = document.createElement('button');
          btn.className = 'text-button';
          btn.dataset.item = item.id;
          btn.textContent = item.has_result ? 'Karşılaştır' : 'Kaynağı gör';
          action.append(btn);
        } else action.textContent = '—';
        if (item.chat_url && /^https:\/\/(?:www\.)?meta\.ai\/(?:prompt|chat)\/[A-Za-z0-9_-]+\/?$/.test(item.chat_url)) {
          const link = document.createElement('a');
          link.href = item.chat_url;
          link.target = '_blank';
          link.rel = 'noopener noreferrer';
          link.textContent = 'Sohbeti aç';
          action.append(document.createTextNode(' '), link);
        }
        return tr;
      });
      $('pilot-rows').replaceChildren(...rows);
    }
    renderItemEditor();
    renderReview();
    controls();
  }

  async function load() {
    if (panel.hidden || closingApp) return;
    const version = ++generation;
    const result = await api('/ui/pilot-state', { batch_id: batchId || undefined, page: currentPage });
    if (version !== generation || panel.hidden) return;
    model = result;
    batchId = result.batch?.id || '';
    stateAvailable = true;
    render();
  }
  async function poll() {
    if (busy || pending || panel.hidden || closingApp) return;
    pending = true;
    try {
      await load();
      if ($('pilot-status').dataset.pollError) {
        delete $('pilot-status').dataset.pollError;
        message('');
      }
    } catch (e) {
      stateAvailable = false;
      $('pilot-status').dataset.pollError = '1';
      message('Deneme bilgileri alınamadı. ' + e.message, true);
      controls();
    } finally { pending = false; }
  }
  async function action(callback) {
    if (busy || closingApp || connectionFailed) return;
    busy = true;
    generation++;
    controls();
    delete $('pilot-status').dataset.pollError;
    message('');
    try { await callback(); }
    catch (e) { message(e.message || 'İşlem tamamlanamadı.', true); }
    finally {
      try { await load(); } catch (e) { stateAvailable = false; message(e.message, true); }
      busy = false;
      controls();
    }
  }

  async function importWorkbook(file) {
    if(!state?.queue_handoffs)throw Error('Excel hücre modunu etkinleştirmek için Merkez’i yeniden açın.');
    if (file.size > 16 * 1024 * 1024) {
      const response = await fetch('/ui/pilot-workbook', {
        method: 'POST',
        headers: {
          Authorization: 'Bearer ' + key,
          'X-Product-Limit': $('pilot-limit').value,
          'X-Product-Mode': 'cells',
          'X-Workbook-Name': encodeURIComponent(file.name),
          'Content-Type': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        },
        body: file
      });
      const result = await response.json();
      if (!response.ok || result.ok === false) throw Error(result.error || 'Excel dosyası yüklenemedi.');
      return result;
    }
    const data = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(reader.result);
      reader.onerror = () => reject(Error('Excel dosyası okunamadı.'));
      reader.readAsDataURL(file);
    });
    return api('/ui/pilot-import', { filename: file.name, data, limit:Number($('pilot-limit').value), cell_jobs:true });
  }

  async function downloadExport(kind){
    const query=new URLSearchParams({batch_id:model.batch.id,kind});
    const response=await fetch('/ui/pilot-export?'+query,{headers:{Authorization:'Bearer '+key}});
    if(!response.ok)throw Error((await response.json()).error||'Dosya hazırlanamadı.');
    const encoded=response.headers.get('Content-Disposition')?.split("UTF-8''")[1];
    const link=document.createElement('a');
    link.href=URL.createObjectURL(await response.blob());
    link.download=encoded?decodeURIComponent(encoded):(kind==='excel'?'Cikti.xlsx':'Atlananlar.csv');
    link.click();
    setTimeout(()=>URL.revokeObjectURL(link.href),1000);
  }
  $('pilot-retry-media').onclick=()=>action(async()=>{
    const result=await api('/ui/retry-media-cleanup',{batch_id:model.batch.id});
    message(mediaRetryMessage(result));
  });
  $('pilot-download-excel').onclick=()=>action(()=>downloadExport('excel'));
  $('pilot-download-skipped').onclick=()=>action(()=>downloadExport('report'));
  input.onchange = controls;
  prompts.oninput = () => {
    commonDraft = prompts.value === (model.batch?.prompt || model.default_prompt) ? null : prompts.value;
    renderItemEditor();
    controls();
  };
  function updateItemDraft(value) {
    const item = model.items.find(row => row.id === editingId);
    if (!item || model.batch?.status !== 'imported') return;
    if (value === (item.prompt_override || '')) itemDrafts.delete(item.id);
    else itemDrafts.set(item.id, value);
    const rowButton = $('pilot-rows').querySelector(`[data-prompt-item="${CSS.escape(item.id)}"]`);
    if (rowButton) rowButton.textContent = rowPromptLabel(item);
    renderItemEditor();
    controls();
  }
  itemText.oninput = () => {
    const value = itemText.value === prompts.value ? '' : itemText.value;
    updateItemDraft(value);
  };
  $('pilot-item-reset').onclick = () => { itemText.value = prompts.value; updateItemDraft(''); };
  $('pilot-item-close').onclick = closeItemEditor;
  $('pilot-item-photo-retry').onclick = showEditorPhoto;
  function savePrompts() {
    return action(async () => {
      const payload = { batch_id: batchId, item_prompts: promptChanges() };
      if (commonDraft !== null) payload.prompt = model.batch?.cell_jobs ? prompts.value : prompts.value.trim();
      await api('/ui/pilot-prompts', payload);
      clearPromptDrafts();
      message('Talimatlar kaydedildi.');
    });
  }
  $('pilot-item-save').onclick = savePrompts;
  $('pilot-save-prompts').onclick = savePrompts;
  accounts.onchange = controls;
  bulkChoices.onchange = event => {
    const box = event.target;
    if (box.type !== 'checkbox' || busy || model.batch?.status !== 'imported') return;
    if (box.checked) bulkSelection.add(box.value); else bulkSelection.delete(box.value);
    render();
  };
  $('pilot-decision').onchange = controls;
  $('pilot-import').onclick = () => action(async () => {
    const file = input.files[0];
    if (!file || !/\.xlsx$/i.test(file.name)) throw Error('Bir .xlsx ürün listesi seç.');
    const result = await importWorkbook(file);
    currentPage = 1;
    batchId = result.batch_id;
    input.value = '';
    message('Liste hazır. Canlı deneme için hesabı ve fotoğraf düzenleme talimatını kontrol et.');
  });
  function changePage(delta) {
    if (busy) return;
    resetReview();
    closeItemEditor();
    currentPage += delta;
    void action(async () => {});
  }
  $('pilot-prev').onclick = () => changePage(-1);
  $('pilot-next').onclick = () => changePage(1);
  $('pilot-batches').onchange = () => action(async () => { currentPage = 1; batchId = $('pilot-batches').value; resetReview(); });
  $('pilot-balance').onclick = () => action(async () => {
    const result=await api('/ui/pilot-balance',{batch_id:batchId});
    message(result.moved ? result.moved+' bekleyen ürün seçili hesaplara yeniden dağıtıldı.' : 'Bekleyen işler seçili hesaplar arasında dengeli.');
  });
  $('pilot-start').onclick = () => action(async () => {
    const payload = { batch_id: batchId, prompt: model.batch?.cell_jobs ? prompts.value : prompts.value.trim() };
    if (isBulk(model.batch)) payload.account_ids = [...bulkSelection];
    else payload.account_id = accounts.value;
    if (model.batch.status === 'imported' && itemDrafts.size) payload.item_prompts = promptChanges();
    if (model.batch.status !== 'imported' && model.batch.can_retry_setup) payload.retry_setup = true;
    await api('/ui/pilot-start', payload);
    clearPromptDrafts();
    message('Seçilen ürünler için canlı deneme başlatıldı.');
  });
  $('pilot-rows').onclick = event => {
    const promptButton = event.target.closest('button[data-prompt-item]');
    if (promptButton) {
      const changed = editingId !== promptButton.dataset.promptItem;
      editingId = promptButton.dataset.promptItem;
      renderItemEditor();
      if (changed) void showEditorPhoto();
      itemText.focus({preventScroll:true});
      $('pilot-item-editor').scrollIntoView({block:'center'});
      return;
    }
    const btn = event.target.closest('button[data-item]');
    if (!btn) return;
    resetReview();
    selectedItem = btn.dataset.item;
    renderReview();
    controls();
    $('pilot-review').scrollIntoView({ block: 'start' });
  };
  $('pilot-close-review').onclick = resetReview;
  $('pilot-recover-reply').onclick = () => action(async () => {
    await api('/ui/pilot-recover-reply', { item_id: selectedItem });
    message('Ürün görseli gönderildiği sohbetten indirilecek.');
  });
  $('pilot-submit-review').onclick = () => action(async () => {
    const select = $('pilot-decision');
    const approve = select.value === 'approve';
    const result = await api('/ui/pilot-review', {
      item_id: selectedItem, run_id: currentItem().run_id, decision: approve ? 'approve' : 'reject',
      reason: select.selectedOptions[0].textContent, send_link: approve && $('pilot-send-link').checked
    });
    message(result.detail || 'Görsel değerlendirmesi kaydedildi.');
    select.value = '';
  });
  $('pilot-retry-link').onclick = () => action(async () => {
    const result = await api('/ui/pilot-link', { item_id: selectedItem });
    message(result.detail || 'Fotoğraf Link Merkezi’ne gönderilmek üzere sıraya alındı.', result.status === 'link_error');
  });

  const description = document.querySelector('header p');
  const normalDescription = description.textContent;
  document.querySelectorAll('[data-tab]').forEach(tab => tab.addEventListener('click', () => {
    clearInterval(timer);
    const active = tab.dataset.tab === 'product-pilot';
    document.querySelector('main > .stats').hidden = active;
    description.textContent = active ? 'Excel’deki ürün görsellerini düzenle ve doğrulanan bağlantıları çıktı dosyasına kaydet.' : normalDescription;
    if (active) {
      void poll();
      timer = setInterval(poll, 2000);
    } else {
      generation++;
      resetReview();
    }
  }));
})();

