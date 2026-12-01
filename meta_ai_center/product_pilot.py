"""Excel product-photo background editing and saved pilot batches."""
from __future__ import annotations

import base64
import io
import json
import os
import shutil
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from itertools import islice
from pathlib import Path
from urllib.parse import urlsplit
from zipfile import ZipFile

from PIL import Image, ImageOps

from .archive import PRODUCT_ORBIT_SHA, file_hash, inspect, verify_product_result
from .engine import EDIT_CHAT, MAX_PRODUCT_ATTEMPTS, confirmed_quota_reply
from .product_links import LinkDeferred, LinkReview
from .product_pipeline import AdaptiveLimit, prepare_cell_sources, source_candidates, source_slots
from .product_sources import MAX_FILE, SourceDeferred, fetch_public_image, iter_image_cells, select_products, source_waits, upload_result
from .storage_space import StorageSpaceUnavailable, require_space
from .media_cleanup import COUNTS as MEDIA_COUNTS
from .store import digest, encode, uid

DEFAULT_PROMPT = """Yüklediğim fotoğrafı profesyonel, fotogerçekçi bir e-ticaret ürün görseline dönüştür. 2:3 dikey kadraj kullan. Hedef çıktı 1200 × 1800 piksel. Her yeni fotoğrafı kendi ürününe, malzemesine ve çekim biçimine göre değerlendir.

ÜRÜN VE MARKA DÜZENLEMESİ

Ürünün veya ambalajın üzerindeki marka adlarını ve logolarını kendin tespit edip sil. Marka adı önceden verilmeyecek. Silinen alanları çevresindeki renk, baskı, doku ve ışıkla doğal biçimde tamamla. Ürün adı, model numarası, yaş işareti, ölçüler, kullanım ve güvenlik bilgileri yerinde kalsın.

Ürünün şeklini, orijinal rengini, malzemesini, desenini, çekim açısını ve görünür parçalarını koru. Kutulu ürünlerde kutunun bütün köşeleri ve varsa şeffaf pencerenin içi görünür kalsın. Ürünü yeniden tasarlama veya fotoğrafta görünmeyen bir yüz oluşturma.

YENİ KADRAJ VE ÖLÇEK

Ürünü eski konumundan hafifçe kaydır. Kaynakta ortadaysa sahnenin boşluğuna göre sağa veya sola al. Kenara sıkışmışsa merkeze yaklaştır. Kadraj içindeki görüntü boyutunu yaklaşık %5–8 büyüt veya küçült. Ürünün en-boy oranını koru. Ürünü, kutuyu veya küçük parçaları kesme. Kaynak fotoğraf ölçü çizgili veya çok parçalı bir kolajsa bütün kareyi tek parça olarak orantılı sığdır.

SAHNE VE IŞIK

Ürüne uygun bir stüdyo veya lifestyle sahnesi seç. Kullanım ortamı ürünü daha anlaşılır kılıyorsa sade, doğal ve gerçekçi bir sahne kur. Örneğin masa üstü bir ürünü gün ışığı alan bir yüzeyde sun. Kullanımı gösteren buhar, ışık veya ürünün perdeyle teması gibi kaynak ayrıntılarını koru. Dikkat dağıtan dekoru sadeleştir. Sahne öğeleri satışa dâhil ürün gibi görünmesin.

Stüdyo çekimi daha uygunsa ürünle ayrışan bir fon seç. Koyu ürünlerde sıcak açık gri veya krem, açık renkli ürünlerde hafif koyu taş tonu kullanabilirsin. Fon rengini ürüne bulaştırma. Yumuşak yan ışıkla mevcut dikiş, örgü, deri veya metal dokusunu görünür kıl. Doğal temas gölgesi ekle. Zemin yansıtıcıysa kısa ve hafif bir yansıma kullan, mat zeminde yansımayı atla.

ÜRÜNE GÖRE EK KOMPOZİSYON

Aşağıdaki seçeneklerden ürüne en çok katkı sağlayan en fazla birini seç. Uygun bir seçenek yoksa temiz tam görünümü kullan.

- Minimal podyum. Ürün doğal biçimde oturuyorsa alçak, mat taş görünümlü bir podyum kullan. Podyum ürünün hiçbir parçasını kapatmasın.
- Gerçek doku yakın planı. Kaynak fotoğraftan dikiş, düğme, bağlantı noktası veya malzeme ayrıntısı al. Ürünün yanındaki ya da altındaki boş alanda küçük bir daire içinde göster.
- Bölünmüş detay düzeni. Solda ürünün tamamını, sağda aynı kaynak fotoğraftan alınan en fazla iki anlamlı ayrıntıyı göster. Yeni kamera açısı üretme.
- Bilgi kartı alanı. Ürünü kadrajda hafifçe kaydır ve sağda veya altta sade bir boşluk bırak. Metin ve ölçü bilgisini daha sonra ben ekleyeceğim.

Tek bir bitmiş görsel üret. Ürün ilk bakışta öne çıksın. Yakın plan, dekor, gölge veya bilgi alanı ürünün üstüne binmesin. Kaynakta bulunmayan aksesuar, parça, özellik, slogan veya rozet ekleme.

Kaynakta çift veya takım varsa her parça aynı adet ve yönde görünür kalsın. Kutunun içeriği, araçları, ölçü çizgileri, mekanizma açıklamaları ve güvenlik yazıları dahil tüm bilgi alanlarını kaynakla karşılaştırarak koru. Aynı renkteki eski sahneyi yeniden çizmekle yetinme. Ürünün sınırları dışında, karşılaştırmada görülebilen bir fon değişikliği yap."""

CELL_OUTPUT_STATES = "('linked','quality_skipped','link_error','link_review','failed')"
CELL_RUN_ISSUES = "('review','failed','cancelled','completed')"
CELL_SETTLED = f"""(i.status IN {CELL_OUTPUT_STATES} OR
    (i.status='submitted' AND COALESCE(r.state, '') IN {CELL_RUN_ISSUES}))"""
MAX_CELL_LINKS = 4

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS pilot_batches(
        id TEXT PRIMARY KEY, filename TEXT NOT NULL, workbook_sha TEXT NOT NULL,
        created REAL NOT NULL, status TEXT NOT NULL DEFAULT 'imported',
        account_id TEXT NOT NULL DEFAULT '', prompt TEXT NOT NULL, generation INTEGER NOT NULL DEFAULT 0,
        scope_limit INTEGER NOT NULL DEFAULT 20, cell_jobs INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS pilot_batch_accounts(
        batch_id TEXT NOT NULL REFERENCES pilot_batches(id),account_id TEXT NOT NULL REFERENCES accounts(id),
        position INTEGER NOT NULL, PRIMARY KEY(batch_id,account_id), UNIQUE(batch_id,position))""",
    """CREATE TABLE IF NOT EXISTS pilot_items(
        id TEXT PRIMARY KEY, batch_id TEXT NOT NULL REFERENCES pilot_batches(id), sku TEXT NOT NULL, barcode TEXT NOT NULL,
        sheet TEXT NOT NULL, excel_row INTEGER NOT NULL, slot INTEGER NOT NULL, cell TEXT NOT NULL,
        url TEXT NOT NULL, member TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'pending', detail TEXT NOT NULL DEFAULT '',
        reference_id TEXT NOT NULL DEFAULT '', run_id TEXT UNIQUE REFERENCES runs(id),
        prompt_override TEXT NOT NULL DEFAULT '', assigned_account TEXT NOT NULL DEFAULT '',
        source_retry_at REAL NOT NULL DEFAULT 0, source_retry_host TEXT NOT NULL DEFAULT '',
        link TEXT NOT NULL DEFAULT '', receipt TEXT NOT NULL DEFAULT '', review_reason TEXT NOT NULL DEFAULT '',
        uploaded_via TEXT NOT NULL DEFAULT '{}', link_retry_at REAL NOT NULL DEFAULT 0, link_failures INTEGER NOT NULL DEFAULT 0,
        UNIQUE(batch_id,sheet,cell))""",
    """CREATE TABLE IF NOT EXISTS pilot_quality_attempts(
        item_id TEXT NOT NULL REFERENCES pilot_items(id), attempt INTEGER NOT NULL,
        run_id TEXT NOT NULL UNIQUE REFERENCES runs(id), verdict TEXT NOT NULL, reason TEXT NOT NULL,
        PRIMARY KEY(item_id,attempt))""",
    """CREATE TABLE IF NOT EXISTS pilot_cell_outputs(
        batch_id TEXT PRIMARY KEY REFERENCES pilot_batches(id), version INTEGER NOT NULL DEFAULT 1,
        saved_version INTEGER NOT NULL DEFAULT 0, next_write_at REAL NOT NULL DEFAULT 0,
        error TEXT NOT NULL DEFAULT '')""",
    f"""CREATE TRIGGER IF NOT EXISTS pilot_cell_outputs_changed AFTER UPDATE OF status, detail ON pilot_items
        WHEN (NEW.status!=OLD.status OR NEW.detail!=OLD.detail)
          AND (NEW.status IN {CELL_OUTPUT_STATES} OR OLD.status IN {CELL_OUTPUT_STATES})
          AND EXISTS (SELECT 1 FROM pilot_batches WHERE id=NEW.batch_id AND cell_jobs=1)
        BEGIN
            INSERT INTO pilot_cell_outputs(batch_id) VALUES(NEW.batch_id)
            ON CONFLICT(batch_id) DO UPDATE SET version=version+1;
        END""",
    f"""CREATE TRIGGER IF NOT EXISTS pilot_cell_run_issue_changed AFTER UPDATE OF state, detail ON runs
        WHEN (NEW.state!=OLD.state OR NEW.detail!=OLD.detail)
          AND (NEW.state IN {CELL_RUN_ISSUES} OR OLD.state IN {CELL_RUN_ISSUES})
        BEGIN
            INSERT INTO pilot_cell_outputs(batch_id)
            SELECT i.batch_id FROM pilot_items i JOIN pilot_batches b ON b.id=i.batch_id
            WHERE i.run_id=NEW.id AND i.status='submitted' AND b.cell_jobs=1
            ON CONFLICT(batch_id) DO UPDATE SET version=version+1;
        END""",
)

INDEXES = (
    "CREATE INDEX IF NOT EXISTS pilot_member_lookup ON pilot_batch_accounts(account_id,batch_id)",
    "CREATE INDEX IF NOT EXISTS pilot_batch_queue ON pilot_items(batch_id,status,run_id)",
    "CREATE INDEX IF NOT EXISTS pilot_batch_order ON pilot_items(batch_id)",
    "CREATE INDEX IF NOT EXISTS pilot_source_url ON pilot_items(batch_id,url) WHERE reference_id!='' AND url!=''",
    """CREATE INDEX IF NOT EXISTS pilot_source_wait_url ON pilot_items(batch_id,url,source_retry_at)
                        WHERE status='source_wait'""",
    """CREATE INDEX IF NOT EXISTS pilot_source_wait_time ON pilot_items(batch_id,source_retry_at)
                        WHERE status='source_wait'""",
    "CREATE INDEX IF NOT EXISTS pilot_source_member ON pilot_items(batch_id,member) WHERE reference_id!='' AND member!=''",
    "CREATE INDEX IF NOT EXISTS pilot_pending_link ON pilot_items(status,batch_id) WHERE status IN ('approved','linking')",
    "CREATE INDEX IF NOT EXISTS pilot_account_stage ON pilot_items(batch_id,assigned_account,status)",
    """CREATE INDEX IF NOT EXISTS pilot_cell_inputs ON pilot_items(batch_id,assigned_account)
        WHERE run_id IS NULL AND status IN ('pending','source_wait')""",
)

# Older extension versions recorded confirmed quota replies as uncertain.
REVIEW_REPLY = """CASE WHEN r.state='review' AND r.phase IN ('edit_send','edit_observe')
    THEN (SELECT CASE WHEN reply.state='finished' AND json_extract(reply.result,'$.chat_url')=r.chat_url
                      THEN reply.result END
          FROM commands reply WHERE reply.run_id=r.id AND reply.account_id=r.account_id
            AND reply.kind IN ('send_edit','observe_edit')
          ORDER BY reply.created DESC,reply.rowid DESC LIMIT 1) END"""

ITEMS = f"""SELECT i.*,b.workbook_sha,b.cell_jobs,b.prompt AS batch_prompt,r.account_id AS run_account,r.chat_url,r.state AS run_state,r.phase AS run_phase,r.detail AS run_detail,r.recipe,
                  (SELECT count(*) FROM pilot_quality_attempts q WHERE q.item_id=i.id) AS quality_attempt_count,
                  a.width AS result_width,a.height AS result_height,{REVIEW_REPLY} AS review_reply
           FROM pilot_items i JOIN pilot_batches b ON b.id=i.batch_id LEFT JOIN runs r ON r.id=i.run_id
           LEFT JOIN artifacts a ON a.sha256=json_extract(r.recipe,'$.result_sha256')"""

MAX_SETUP_RETRIES = 2
RETRY_SETUP = """SELECT i.id,i.run_id FROM pilot_items i JOIN runs r ON r.id=i.run_id
    JOIN pilot_batches b ON b.id=i.batch_id
    JOIN pilot_batch_accounts a ON a.batch_id=b.id AND a.account_id=i.assigned_account
    WHERE i.batch_id=:batch AND r.account_id=i.assigned_account AND r.state='review'
      AND r.phase IN ('open','reference') AND r.generated=0 AND r.cycle=0
      AND json_extract(r.recipe,'$.mode')='background_edit'
      AND json_extract(r.recipe,'$.item_id')=i.id AND json_extract(r.recipe,'$.batch_id')=i.batch_id
      AND json_extract(r.recipe,'$.reference_id')=i.reference_id
      AND (json_extract(r.recipe,'$.setup_retry_version') IS NOT :version OR
           COALESCE(json_extract(r.recipe,'$.setup_retries'),0)<:limit)
      AND EXISTS (SELECT 1 FROM commands c WHERE c.run_id=r.id AND c.account_id=r.account_id AND c.state='finished'
                  AND c.kind=CASE r.phase WHEN 'open' THEN 'open_chat' ELSE 'upload_reference' END
                  AND json_extract(c.result,'$.outcome') IN ('error','session_required','challenge','quota'))
      AND NOT EXISTS (SELECT 1 FROM commands c WHERE c.run_id=r.id AND
           (c.account_id!=r.account_id OR c.kind NOT IN ('open_chat','upload_reference') OR c.state!='finished' OR
            COALESCE(json_extract(c.result,'$.outcome'),'uncertain')='uncertain' OR
            json_extract(c.result,'$.message_confirmed')=1))"""

RECOVER_REPLY = f"""SELECT i.id,i.run_id,r.account_id,r.chat_url,c.result,{REVIEW_REPLY} AS review_reply FROM pilot_items i
    JOIN pilot_batches b ON b.id=i.batch_id JOIN runs r ON r.id=i.run_id JOIN commands c ON c.run_id=r.id
    JOIN pilot_batch_accounts a ON a.batch_id=b.id AND a.account_id=i.assigned_account
    WHERE i.batch_id=? AND i.status='submitted' AND r.state='review' AND r.account_id=i.assigned_account
      AND r.phase IN ('edit_send','edit_observe','edit_save') AND r.generated=0
      AND json_extract(r.recipe,'$.mode')='background_edit' AND json_extract(r.recipe,'$.item_id')=i.id
      AND json_extract(r.recipe,'$.reference_id')=i.reference_id AND json_extract(r.recipe,'$.batch_id')=b.id
      AND c.kind='send_edit' AND c.state='finished' AND c.account_id=r.account_id
      AND json_extract(c.result,'$.message_confirmed')=1 AND json_extract(c.result,'$.chat_url')=r.chat_url
      AND json_extract(c.payload,'$.text')=json_extract(r.recipe,'$.prompt')
      AND json_extract(c.payload,'$.reference_id')=i.reference_id AND json_extract(c.payload,'$.run_id')=r.id
      AND NOT EXISTS(SELECT 1 FROM commands x WHERE x.run_id=r.id AND
           (x.account_id!=r.account_id OR x.state IN ('pending','dispatched') OR (x.kind='send_edit' AND x.id!=c.id)
            OR (x.kind IN ('send_edit','observe_edit') AND json_extract(x.result,'$.provider_refusal')=1)))
      AND NOT EXISTS(SELECT 1 FROM runs other WHERE other.id!=r.id AND other.chat_url=r.chat_url AND other.chat_url!=''
           AND other.account_id=r.account_id)"""


def review_reports_quota(row):
    reply = row["review_reply"]
    return bool(reply and confirmed_quota_reply(json.loads(reply)))


class ProductPilot:
    def __init__(self, center):
        self.center, self.store = center, center.store
        self.files = center.data / "product_pilot"
        from .storage_layout import StorageLayout
        layout = getattr(center, 'layout', None) or StorageLayout(center.data.parent, center.data)
        self.temporary = layout.temporary
        self.outputs = layout.outputs
        self.closed = False
        self.initialized = False
        self.source_pool = ThreadPoolExecutor(max_workers=4, thread_name_prefix="pilot-cell-source")
        self.source_limit = AdaptiveLimit(4, 2)
        self.writing_outputs = False
        self.quality_running = False

    def setup(self):
        with self.store.lock:
            if not self.initialized:
                if self.schema_update_needed():
                    self.store.backup_before_schema()
                with self.store.transaction() as db:
                    for statement in SCHEMA[:3]:
                        db.execute(statement)
                    columns = {row["name"] for row in db.execute("PRAGMA table_info(pilot_items)")}
                    if "prompt_override" not in columns:
                        db.execute("ALTER TABLE pilot_items ADD COLUMN prompt_override TEXT NOT NULL DEFAULT ''")
                    if "source_retry_at" not in columns:
                        db.execute("ALTER TABLE pilot_items ADD COLUMN source_retry_at REAL NOT NULL DEFAULT 0")
                    if "source_retry_host" not in columns:
                        db.execute("ALTER TABLE pilot_items ADD COLUMN source_retry_host TEXT NOT NULL DEFAULT ''")
                    if "uploaded_via" not in columns:
                        db.execute("ALTER TABLE pilot_items ADD COLUMN uploaded_via TEXT NOT NULL DEFAULT '{}'")
                        db.execute("""UPDATE pilot_items SET uploaded_via='{"legacy":true}'
                            WHERE status IN ('linking','link_error') AND link='' AND receipt=''""")
                    if "link_retry_at" not in columns:
                        db.execute("ALTER TABLE pilot_items ADD COLUMN link_retry_at REAL NOT NULL DEFAULT 0")
                    if "link_failures" not in columns:
                        db.execute("ALTER TABLE pilot_items ADD COLUMN link_failures INTEGER NOT NULL DEFAULT 0")
                    if "assigned_account" not in columns:
                        db.execute("ALTER TABLE pilot_items ADD COLUMN assigned_account TEXT NOT NULL DEFAULT ''")
                        db.execute("""UPDATE pilot_items SET assigned_account=(SELECT b.account_id FROM pilot_batches b WHERE b.id=batch_id)
                            WHERE batch_id IN (SELECT id FROM pilot_batches WHERE account_id!='')""")
                    if not any(c["name"]=="scope_limit" for c in db.execute("PRAGMA table_info(pilot_batches)")):
                        db.execute("ALTER TABLE pilot_batches ADD COLUMN scope_limit INTEGER NOT NULL DEFAULT 20")
                        db.execute("""UPDATE pilot_batches SET scope_limit=15000 WHERE id IN
                            (SELECT batch_id FROM pilot_items GROUP BY batch_id HAVING count(*)>20)""")
                    if not any(c["name"] == "cell_jobs" for c in db.execute("PRAGMA table_info(pilot_batches)")):
                        db.execute("ALTER TABLE pilot_batches ADD COLUMN cell_jobs INTEGER NOT NULL DEFAULT 0")
                    self.allow_shared_skus(db)
                    for statement in SCHEMA[3:]:
                        db.execute(statement)
                    db.execute(f"""INSERT OR IGNORE INTO pilot_cell_outputs(batch_id)
                        SELECT b.id FROM pilot_batches b WHERE b.cell_jobs=1 AND EXISTS (
                            SELECT 1 FROM pilot_items i LEFT JOIN runs r ON r.id=i.run_id
                            WHERE i.batch_id=b.id AND {CELL_SETTLED})""")
                    db.execute("""INSERT OR IGNORE INTO pilot_batch_accounts(batch_id,account_id,position)
                        SELECT b.id,b.account_id,0 FROM pilot_batches b JOIN accounts a ON a.id=b.account_id
                        WHERE b.account_id!=''""")
                    for statement in INDEXES:
                        db.execute(statement)
                    for host,until in db.execute("""SELECT source_retry_host,MAX(source_retry_at) FROM pilot_items
                            WHERE status='source_wait' AND source_retry_at>? GROUP BY source_retry_host""", (time.time(),)):
                        source_waits.record(host,until)
                self.initialized = True

    def schema_update_needed(self):
        if self.store.schema_missing(*SCHEMA, *INDEXES):
            return True
        db = self.store.db
        item_columns = {row['name'] for row in db.execute("PRAGMA table_info(pilot_items)")}
        batch_columns = {row['name'] for row in db.execute("PRAGMA table_info(pilot_batches)")}
        if ({'prompt_override', 'source_retry_at', 'source_retry_host', 'assigned_account',
             'uploaded_via', 'link_retry_at', 'link_failures'} - item_columns
                or {'scope_limit', 'cell_jobs'} - batch_columns or self.legacy_sku_constraint(db)):
            return True
        return bool(db.execute("""SELECT 1 FROM pilot_batches b JOIN accounts a ON a.id=b.account_id
            WHERE b.account_id!='' AND NOT EXISTS (SELECT 1 FROM pilot_batch_accounts p
                WHERE p.batch_id=b.id AND (p.account_id=b.account_id OR p.position=0)) LIMIT 1""").fetchone())

    @staticmethod
    def legacy_sku_constraint(db):
        return any(index['unique'] and tuple(row['name'] for row in db.execute(
            "SELECT name FROM pragma_index_info(?)", (index['name'],))) == ('batch_id', 'sku')
            for index in db.execute("PRAGMA index_list(pilot_items)"))

    @classmethod
    def allow_shared_skus(cls, db):
        if not cls.legacy_sku_constraint(db):
            return
        has_attempts = db.execute("SELECT 1 FROM sqlite_master WHERE name='pilot_quality_attempts'").fetchone()
        if has_attempts:
            db.execute("CREATE TEMP TABLE previous_quality_attempts AS SELECT * FROM pilot_quality_attempts")
            db.execute("DROP TABLE pilot_quality_attempts")
        # The previous table-level unique SKU constraint cannot be dropped by ALTER TABLE.
        # Preserve rowids because they are the queue and display order.
        db.execute("ALTER TABLE pilot_items RENAME TO pilot_items_unique_sku")
        db.execute(SCHEMA[2])
        old_columns = {row['name'] for row in db.execute("PRAGMA table_info(pilot_items_unique_sku)")}
        new_columns = [row['name'] for row in db.execute("PRAGMA table_info(pilot_items)")]
        if not old_columns.issubset(new_columns):
            raise ValueError("Kayıtlı ürün kuyruğunda tanınmayan alan var. Kayıtlar korunarak güncelleme durduruldu.")
        fields = ','.join(['rowid', *(name for name in new_columns if name in old_columns)])
        db.execute(f"INSERT INTO pilot_items({fields}) SELECT {fields} FROM pilot_items_unique_sku")
        db.execute("DROP TABLE pilot_items_unique_sku")
        if has_attempts:
            db.execute(SCHEMA[-1])
            db.execute("INSERT INTO pilot_quality_attempts SELECT * FROM previous_quality_attempts")
            db.execute("DROP TABLE previous_quality_attempts")

    def exists(self):
        return self.store.one("SELECT 1 AS ok FROM sqlite_master WHERE type='table' AND name='pilot_batches'")

    def close(self):
        with self.store.lock:
            self.closed = True
        self.source_pool.shutdown(wait=False, cancel_futures=True)

    def busy(self):
        with self.store.lock:
            return self.quality_running or self.writing_outputs or bool(self.exists() and self.store.one(
                "SELECT 1 FROM pilot_items WHERE status='linking' LIMIT 1"))

    def run_quality(self):
        engine = self.center.engine
        while not self.center.stop.wait(1):
            try:
                with self.store.lock:
                    job = engine.next_cell_quality() if not engine.stopping and engine.product_edits_available else None
                    self.quality_running = bool(job)
                if job:
                    engine.finish_cell_quality(job)
            except Exception as exc:
                if not self.center.stop.is_set():
                    self.store.event('quality_error', str(exc)[:400])
            finally:
                with self.store.lock:
                    self.quality_running = False

    def resume(self):
        """Resume preparation and let each interrupted upload consult its provider."""
        if not self.exists():
            return
        self.setup()
        with self.store.transaction() as db:
            db.execute("DELETE FROM pilot_items WHERE batch_id IN (SELECT id FROM pilot_batches WHERE status='importing')")
            db.execute("DELETE FROM pilot_batches WHERE status='importing'")
            db.execute("""UPDATE pilot_items SET status='link_wait',detail='Önceki yükleme kaydı kontrol edilecek.',link_retry_at=0
                          WHERE status='linking'""")
            batches = db.execute("SELECT id,generation FROM pilot_batches WHERE status='preparing'").fetchall()
        for batch in batches:
            self.spawn(self.prepare, batch["id"], batch["generation"])

    @staticmethod
    def pause_preparation(db):
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='pilot_batches'").fetchone():
            db.execute("UPDATE pilot_batches SET status='paused',generation=generation+1 WHERE status='preparing'")
            db.execute("UPDATE pilot_items SET status='pending' WHERE status='preparing' AND run_id IS NULL")
            if any(column['name'] == 'cell_jobs' for column in db.execute('PRAGMA table_info(pilot_batches)')):
                db.execute("""UPDATE pilot_batches SET status='paused',generation=generation+1
                    WHERE status='started' AND EXISTS (SELECT 1 FROM pilot_items i
                        WHERE i.batch_id=pilot_batches.id AND i.status NOT IN ('linked','quality_skipped'))""")

    @staticmethod
    def spawn(target, *args):
        threading.Thread(target=target, args=args, daemon=True, name="product-pilot").start()

    def action(self, path, data):
        self.setup()
        if path == "/ui/pilot-state":
            return self.snapshot(data.get("batch_id"), data.get("page", 1))
        if path == "/ui/pilot-import":
            return self.import_book(data.get("filename"), data.get("data"), limit=data.get("limit", 20),
                                    cell_jobs=data.get("cell_jobs") is True)
        if path == "/ui/pilot-start":
            return self.start(data.get("batch_id"), data.get("account_id"), data.get("prompt"), data.get("item_prompts"),
                              retry_setup=data.get("retry_setup") is True, retry_item_id=data.get("retry_item_id"),
                              account_ids=data.get("account_ids"))
        if path == "/ui/pilot-balance":
            from .pilot_balance import rebalance_unsent
            return rebalance_unsent(self, data.get("batch_id"))
        if path == "/ui/pilot-prompts":
            with self.store.transaction() as db:
                self.save_prompts(db, data.get("batch_id"), data.get("prompt"), data.get("item_prompts"))
            return {"batch_id": data["batch_id"]}
        if path == "/ui/pilot-preview":
            return self.preview(data.get("item_id"), data.get("kind"))
        if path == "/ui/pilot-recover-reply":
            return self.recover_reply(data.get("item_id"))
        if path == "/ui/pilot-review":
            return self.review(data)
        if path == "/ui/pilot-link":
            return self.queue_link(data.get("item_id"))
        raise ValueError("Ürün pilotu işlemi bulunamadı.")

    def import_book(self, filename, data, *, limit=20, cell_jobs=False):
        encoded = str(data or "").rsplit(",", 1)[-1]
        if len(encoded) > (MAX_FILE+2)//3*4:
            raise ValueError("Excel en fazla 16 MB olabilir.")
        raw = base64.b64decode(encoded, validate=True)
        if not 0 < len(raw) <= MAX_FILE:
            raise ValueError("Boş veya 16 MB sınırını aşan Excel.")
        self.temporary.mkdir(parents=True, exist_ok=True)
        temp = self.temporary / (uid() + ".part")
        try:
            temp.write_bytes(raw)
            return self.import_path(filename, temp, owned=True, limit=limit, cell_jobs=cell_jobs)
        finally:
            temp.unlink(missing_ok=True)

    def import_path(self, filename, path, *, owned=False, limit=20, cell_jobs=False):
        """Accept a server-side upload. Always parse the same immutable bytes we retain."""
        name = Path(str(filename or "")).name
        if Path(name).suffix.lower() != ".xlsx":
            raise ValueError(".xlsx ürün listesini seçin.")
        self.setup()
        self.files.mkdir(parents=True, exist_ok=True)
        source = Path(path)
        self.temporary.mkdir(parents=True, exist_ok=True)
        staging_roots = (self.temporary.resolve(), self.files.resolve())
        if owned and (source.resolve().parent not in staging_roots or source.suffix != ".part" or source.is_symlink()):
            raise ValueError("Geçici yükleme konumu doğrulanamadı.")
        temp = source if owned else self.temporary / (uid() + ".part")
        try:
            if not owned:
                with source.open("rb") as inp, temp.open("xb") as out:
                    shutil.copyfileobj(inp, out, 1024 * 1024)
            workbook_sha = file_hash(temp)
            dest = self.files / (workbook_sha + ".xlsx")
            batch_id = uid()
            if cell_jobs:
                return self.import_cells(name, temp, dest, batch_id, workbook_sha)
            products = select_products(temp, limit)
            if not dest.exists():
                os.replace(temp, dest)
        finally:
            temp.unlink(missing_ok=True)
        with self.store.transaction() as db:
            db.execute("INSERT INTO pilot_batches(id,filename,workbook_sha,created,prompt,scope_limit,cell_jobs) VALUES(?,?,?,?,?,?,?)",
                       (batch_id, name, workbook_sha, time.time(), DEFAULT_PROMPT, limit, int(cell_jobs)))
            self.insert_products(db, batch_id, (dict(product, id=uid()) for product in products))
        return {"batch_id": batch_id, "count": len(products)}

    @staticmethod
    def insert_products(db, batch_id, products):
        db.executemany("""INSERT INTO pilot_items(id,batch_id,sku,barcode,sheet,excel_row,slot,cell,url,member)
            VALUES(:id,:batch_id,:sku,:barcode,:sheet,:excel_row,:slot,:cell,:url,:member)""",
            (dict(product, batch_id=batch_id) for product in products))

    def import_cells(self, name, path, destination, batch_id, workbook_sha):
        with self.store.transaction() as db:
            db.execute("""INSERT INTO pilot_batches(id,filename,workbook_sha,created,prompt,scope_limit,cell_jobs,status)
                VALUES(?,?,?,?,?,15000,1,'importing')""", (batch_id, name, workbook_sha, time.time(), DEFAULT_PROMPT))
        total = 0
        try:
            with closing(iter_image_cells(path)) as stream:
                while (rows := list(islice(stream, 1024))):
                    products = (dict(row, id=digest(encode([batch_id, workbook_sha, row['sheet'], row['cell']]))) for row in rows)
                    with self.store.transaction() as db:
                        self.insert_products(db, batch_id, products)
                    total += len(rows)
            with self.store.transaction() as db:
                if not destination.exists():
                    os.replace(path, destination)
                elif file_hash(destination) != workbook_sha:
                    raise ValueError("Kayıtlı kaynak Excel'in içeriği değişti.")
                db.execute("UPDATE pilot_batches SET status='imported' WHERE id=?", (batch_id,))
        except BaseException:
            with self.store.transaction() as db:
                db.execute("DELETE FROM pilot_items WHERE batch_id=?", (batch_id,))
                db.execute("DELETE FROM pilot_batches WHERE id=?", (batch_id,))
            raise
        return {"batch_id": batch_id, "count": total}

    def save_prompts(self, db, batch_id, common, overrides, *, starting=False):
        batch = self.store.one("SELECT * FROM pilot_batches WHERE id=?", (batch_id,))
        if not batch or batch["status"] == "importing":
            raise ValueError("Pilot dosyası bulunamadı.")
        locked = batch["status"] != "imported" or bool(batch["account_id"])
        if locked and not starting:
            raise ValueError("Deneme başlatıldığı için görsel talimatları kilitli.")
        common = batch["prompt"] if common is None else common
        if not isinstance(common, str) or not common.strip() or len(common) > 8000:
            raise ValueError("Ortak düzenleme talimatı 1–8000 karakter olmalı.")
        if overrides is not None and not isinstance(overrides, dict):
            raise ValueError("Görsel talimatları ürün kaydına göre belirtilmeli.")
        if overrides:
            items = {r["id"]: r["prompt_override"] for r in db.execute(
                "SELECT id,prompt_override FROM pilot_items WHERE batch_id=?", (batch_id,))}
            for identifier, value in overrides.items():
                if identifier not in items:
                    raise ValueError("Talimat için seçilen görsel bu listeye ait değil.")
                if not isinstance(value, str) or len(value) > 8000:
                    raise ValueError("Görsel talimatı en fazla 8000 karakter olabilir.")
                value = value if value.strip() else ""
                if items[identifier] != value:
                    if locked:
                        raise ValueError("Başlatılan görselin talimatı değiştirilemez.")
                    db.execute("UPDATE pilot_items SET prompt_override=? WHERE id=? AND batch_id=?",
                               (value, identifier, batch_id))
        if batch["prompt"] != common:
            if locked:
                raise ValueError("Başlatılan pilot aynı talimatla sürdürülebilir.")
            db.execute("UPDATE pilot_batches SET prompt=? WHERE id=?", (common, batch_id))
            batch["prompt"] = common
        return batch

    def setup_recovery(self, batch_id, *, first_only=False):
        extension = self.store.setting("extension_path", str(self.center.base / "MetaAI_Toplu_Indirici_v2_1"))
        try:
            manifest = json.loads((Path(extension) / "manifest.json").read_text(encoding="utf-8-sig"))
            version = str(manifest["version"])
        except (OSError, ValueError, KeyError):
            version = "local"
        params = {"batch": batch_id, "version": version, "limit": MAX_SETUP_RETRIES}
        return version, self.store.all(RETRY_SETUP + (" LIMIT 1" if first_only else ""), params)

    @staticmethod
    def members(db, batch_id):
        return [row[0] for row in db.execute(
            "SELECT account_id FROM pilot_batch_accounts WHERE batch_id=? ORDER BY position", (batch_id,))]

    def claim_accounts(self, db, batch, account_id, requested, retry_item_id):
        saved = self.members(db, batch["id"])
        if requested is None:
            selected = saved or [account_id]
            if account_id and saved and account_id != saved[0] and retry_item_id is None:
                if not batch['cell_jobs'] or account_id not in saved:
                    raise ValueError("Başlatılan parti aynı hesaplarla sürdürülebilir.")
        else:
            if not isinstance(requested, list) or (account_id and (not requested or requested[0] != account_id)):
                raise ValueError("Seçilen hesap listesi geçersiz.")
            selected = requested
        if not selected or any(not isinstance(a,str) or not a for a in selected) or len(set(selected)) != len(selected):
            raise ValueError("Hazır hesapları yalnızca birer kez seçin.")
        if saved and batch['cell_jobs']:
            if any(member not in saved for member in selected):
                raise ValueError("Üretime yeni hesabı Hesap bekliyor penceresinden doğrulayarak ekleyin.")
        elif (saved and set(selected) != set(saved)) or (batch["account_id"] and not saved):
            raise ValueError("Başlatılan parti aynı hesaplarla sürdürülebilir.")
        if not saved:
            limit = self.store.setting("production_profiles",1) if batch["scope_limit"] == 15000 else 1
            if len(selected) > limit:
                raise ValueError(f"Bu liste için en fazla {limit} hazır hesap seçilebilir.")
        selected = saved or selected
        verify = selected
        if saved and batch['cell_jobs'] and retry_item_id is None:
            verify = [member for member in selected if db.execute(
                "SELECT 1 FROM accounts WHERE id=? AND state='ready' AND token_hash!=''", (member,)).fetchone()]
            if not verify:
                raise ValueError("Üretim için Hesap bekliyor penceresinden doğrulanmış bir hesap ekleyin.")
        if retry_item_id is not None:
            item = db.execute("SELECT assigned_account FROM pilot_items WHERE id=? AND batch_id=?", (retry_item_id,batch["id"])).fetchone()
            if not item or item[0] not in selected or (account_id and requested is None and item[0] != account_id):
                raise ValueError("Bu görsel seçili hesaba ve listeye ait değil.")
            verify = [item[0]]
        for member in verify:
            account = db.execute("SELECT state,token_hash FROM accounts WHERE id=?", (member,)).fetchone()
            if not account or account["state"] != "ready" or not account["token_hash"]:
                raise ValueError("Oturumu doğrulanmış hazır bir Meta hesabı seçin.")
            self.center.engine.ensure_pilot_account_available(db, member, batch["id"])
        if not saved:
            db.executemany("INSERT INTO pilot_batch_accounts(batch_id,account_id,position) VALUES(?,?,?)",
                           ((batch["id"],member,pos) for pos,member in enumerate(selected)))
            rows = db.execute("SELECT id FROM pilot_items WHERE batch_id=? ORDER BY rowid",(batch["id"],)).fetchall()
            db.executemany("UPDATE pilot_items SET assigned_account=? WHERE id=?",
                           ((selected[pos % len(selected)],row[0]) for pos,row in enumerate(rows)))
        return selected

    def start(self, batch_id, account_id, prompt, item_prompts=None, *, retry_setup=False, retry_item_id=None, account_ids=None):
        with self.store.transaction() as db:
            batch = self.save_prompts(db, batch_id, prompt, item_prompts, starting=True)
            if retry_item_id is not None and (not retry_setup or not isinstance(retry_item_id, str)):
                raise ValueError("Tek görseli yeniden denemek için açık bir kurtarma isteği gerekli.")
            if retry_setup and not batch["account_id"]:
                raise ValueError("Gönderim öncesi kurtarma yalnızca başlatılmış bir denemede kullanılabilir.")
            members = self.claim_accounts(db,batch,account_id,account_ids,retry_item_id)
            if batch["status"] == "preparing":
                return {"batch_id": batch_id}
            if self.center.engine.stopping or self.closed:
                raise ValueError("Merkez kapanıyor.")
            if retry_setup:
                version, eligible = self.setup_recovery(batch_id)
                if retry_item_id is not None:
                    eligible = [item for item in eligible if item["id"] == retry_item_id]
                    if not eligible:
                        raise ValueError("Bu görsel bu listede güvenle yeniden denenebilir durumda değil.")
                for item in eligible:
                    db.execute("""UPDATE runs SET state='queued',phase='open',chat_url='',quota=0,updated=?,
                        detail='Gönderim öncesi hazırlık yeniden başlatıldı.',
                        recipe=json_set(recipe,'$.setup_retry_version',?,'$.setup_retries',
                            CASE WHEN json_extract(recipe,'$.setup_retry_version')=?
                                 THEN COALESCE(json_extract(recipe,'$.setup_retries'),0)+1 ELSE 1 END)
                        WHERE id=?""", (time.time(),version,version,item["run_id"]))
                if retry_item_id is not None:
                    return {"batch_id": batch_id, "retried_setup": len(eligible)}
            for paused in db.execute("""SELECT i.run_id FROM pilot_items i JOIN runs r ON r.id=i.run_id
                JOIN pilot_batch_accounts a ON a.batch_id=i.batch_id AND a.account_id=i.assigned_account
                WHERE i.batch_id=? AND r.account_id=i.assigned_account AND r.state='paused'
                  AND (?=0 OR EXISTS (SELECT 1 FROM accounts a WHERE a.id=r.account_id AND a.state='ready'))
                UNION SELECT r.id FROM runs r WHERE r.state='paused' AND r.phase='cleanup_media'
                    AND json_extract(r.recipe,'$.batch_id')=?""", (batch_id,batch['cell_jobs'],batch_id)).fetchall():
                self.center.engine.control(paused["run_id"], "resume")
            db.execute("UPDATE pilot_items SET status='pending' WHERE batch_id=? AND run_id IS NULL AND status='failed'", (batch_id,))
            pending = db.execute("""SELECT 1 FROM pilot_items WHERE batch_id=? AND run_id IS NULL
                AND (status!='source_wait' OR source_retry_at<=?) LIMIT 1""", (batch_id,time.time())).fetchone()
            if not pending:
                if batch['status'] == 'paused':
                    db.execute("UPDATE pilot_batches SET status='started' WHERE id=?", (batch_id,))
                return {"batch_id": batch_id}
            generation = batch["generation"] + 1
            db.execute("""UPDATE pilot_batches SET status='preparing', account_id=?,generation=? WHERE id=?""",
                       (members[0], generation, batch_id))
        self.spawn(self.prepare, batch_id, generation)
        return {"batch_id": batch_id}

    def current(self, batch_id, generation):
        return not self.closed and not self.center.engine.stopping and self.store.one(
            "SELECT * FROM pilot_batches WHERE id=? AND generation=? AND status='preparing'", (batch_id, generation))

    def resume_cell_preparation(self, batch_id):
        if self.closed or self.center.engine.stopping:
            return
        with self.store.transaction() as db:
            batch = db.execute("SELECT generation FROM pilot_batches WHERE id=? AND cell_jobs=1 AND status='started'",
                               (batch_id,)).fetchone()
            if not batch or not source_candidates(db, batch_id, source_slots(db, batch_id), []):
                return
            generation = batch['generation'] + 1
            db.execute("UPDATE pilot_batches SET status='preparing',generation=? WHERE id=?", (generation, batch_id))
        self.spawn(self.prepare, batch_id, generation)

    def retry_sources(self):
        if self.closed or self.center.engine.stopping or not self.exists():
            return
        for row in self.store.all("SELECT id FROM pilot_batches WHERE status='started'"):
            self.resume_cell_preparation(row['id'])

    def source_reference(self, item, workbook_sha):
        if item["reference_id"]:
            return item["reference_id"]
        field = "member" if item["member"] else "url"
        # Freeze identical source positions within one imported catalog. Outputs still belong to separate jobs.
        existing = self.store.one(f"SELECT reference_id FROM pilot_items WHERE batch_id=? AND {field}=? AND {field}!='' AND reference_id!='' LIMIT 1",
                                  (item["batch_id"], item[field]))
        if existing:
            with self.store.transaction() as db:
                db.execute("UPDATE pilot_items SET reference_id=? WHERE id=? AND reference_id=''", (existing["reference_id"], item["id"]))
                return db.execute("SELECT reference_id FROM pilot_items WHERE id=?", (item["id"],)).fetchone()[0]
        require_space((self.center.layout.temporary, MAX_FILE), (self.center.layout.references, 0))
        if item["member"]:
            with ZipFile(self.files / (workbook_sha + ".xlsx")) as book:
                info = book.getinfo(item["member"])
                if info.file_size > MAX_FILE:
                    raise ValueError("Gömülü görsel 16 MB sınırını aşıyor.")
                raw = book.read(info)
        else:
            # Several rows can use the same supplier URL that redirects to a throttled CDN.
            waiting = self.store.one("""SELECT source_retry_host,source_retry_at FROM pilot_items
                WHERE batch_id=? AND url=? AND status='source_wait' AND source_retry_host!=''
                  AND source_retry_at>? ORDER BY source_retry_at DESC LIMIT 1""",
                (item["batch_id"],item["url"],time.time()))
            if waiting:
                host = waiting["source_retry_host"]
                raise SourceDeferred(host or urlsplit(item["url"]).hostname, waiting["source_retry_at"], shared=bool(host))
            raw = fetch_public_image(item["url"])
        with self.store.lock:
            if self.closed or self.center.engine.stopping:
                raise ValueError("Merkez kapanıyor.")
            # Concurrent preview and start may fetch the same URL. Whichever
            # commits first pins the exact bytes used by both requests.
            with self.store.transaction() as db:
                current = db.execute("SELECT reference_id FROM pilot_items WHERE id=?", (item["id"],)).fetchone()
                if current["reference_id"]:
                    return current["reference_id"]
                reference = self.center.reference_bytes(raw)["reference_id"]
                db.execute("UPDATE pilot_items SET reference_id=? WHERE id=?", (reference, item["id"]))
                return reference

    def load_cell_source(self, item, batch):
        with self.source_limit.worker():
            started = time.monotonic()
            try:
                reference, error = self.source_reference(item, batch["workbook_sha"]), None
            except Exception as exc:
                reference, error = "", exc
            self.source_limit.observe(time.monotonic() - started,
                                      blocked=isinstance(error, (SourceDeferred, StorageSpaceUnavailable)))
            return reference, error

    def prepare(self, batch_id, generation):
        initial = self.current(batch_id, generation)
        if not initial:
            return
        if initial["cell_jobs"]:
            try:
                prepare_cell_sources(self, batch_id, generation)
            except (OSError, RuntimeError) as exc:
                if self.current(batch_id, generation):
                    with self.store.transaction() as db:
                        db.execute("UPDATE pilot_batches SET status='paused' WHERE id=? AND generation=?", (batch_id, generation))
                        self.store.event("product_source_error", str(exc)[:400])
            return

        def load_source(item):
            try:
                return self.source_reference(item, batch["workbook_sha"]), None
            except Exception as exc:
                return "", exc

        last = 0
        with ThreadPoolExecutor(max_workers=4, thread_name_prefix="pilot-source") as pool:
            while (batch := self.current(batch_id, generation)):
                items = self.store.all("""SELECT rowid AS position,* FROM pilot_items
                    WHERE batch_id=? AND run_id IS NULL AND rowid>? AND status IN ('pending','source_wait') AND source_retry_at<=?
                    ORDER BY rowid LIMIT 16""", (batch_id,last,time.time()))
                if not items:
                    with self.store.transaction() as db:
                        db.execute("UPDATE pilot_batches SET status='started' WHERE id=? AND generation=? AND status='preparing'", (batch_id,generation))
                    return
                last = items[-1]["position"]
                futures = {}
                for item in items:
                    key = item["reference_id"] or (item["member"], item["url"])
                    if key not in futures:
                        futures[key] = pool.submit(load_source,item)
                results = {key:future.result() for key,future in futures.items()}
                with self.store.transaction() as db:
                    if not self.current(batch_id,generation):
                        return
                    for item in items:
                        reference, error = results[item["reference_id"] or (item["member"],item["url"])]
                        self.save_prepared_item(db, item, batch, reference, error)

    def save_prepared_item(self, db, item, batch, reference, error):
        if error:
            deferred = isinstance(error, SourceDeferred)
            waiting = deferred or isinstance(error, StorageSpaceUnavailable)
            retry_at = error.until if deferred else time.time() + 60 if waiting else 0
            db.execute("""UPDATE pilot_items SET status=?,detail=?,source_retry_host=?,source_retry_at=?
                WHERE id=? AND run_id IS NULL""",("source_wait" if waiting else "failed",str(error)[:400],
                error.host if deferred and error.shared else "",retry_at,item["id"]))
            return
        try:
            # A concurrent preview may already have pinned bytes for this exact row.
            db.execute("UPDATE pilot_items SET reference_id=? WHERE id=? AND reference_id=''",(reference,item["id"]))
            current = db.execute("""SELECT i.reference_id,i.assigned_account,a.state AS account_state FROM pilot_items i
                LEFT JOIN accounts a ON a.id=i.assigned_account WHERE i.id=?""", (item["id"],)).fetchone()
            if batch['cell_jobs'] and current['account_state'] != 'ready':
                db.execute("UPDATE pilot_items SET status='pending',detail=? WHERE id=?",
                           ("Görsel hazır. Kullanılabilir hesap bekleniyor.", item['id']))
                return
            prompt = item["prompt_override"] or batch["prompt"]
            run = self.center.engine.enqueue_background(db,current['assigned_account'],current['reference_id'],prompt,item["id"],batch["id"])
            if batch['cell_jobs']:
                db.execute("UPDATE runs SET recipe=json_set(recipe,'$.cell_jobs',1) WHERE id=?", (run,))
            db.execute("""UPDATE pilot_items SET status='submitted',run_id=?,detail='',source_retry_host='',source_retry_at=0
                WHERE id=?""",(run,item["id"]))
        except ValueError as exc:
            db.execute("UPDATE pilot_items SET status='failed',detail=? WHERE id=?",(str(exc)[:400],item["id"]))

    def item(self, item_id):
        row = self.store.one(ITEMS + " WHERE i.id=?", (item_id,))
        if not row:
            raise ValueError("Ürün kaydı bulunamadı.")
        return row

    @staticmethod
    def output(row):
        recipe = json.loads(row["recipe"] or "{}")
        cleanup_after_pass = (row['cell_jobs'] and row['run_phase'] == 'cleanup_media'
                              and recipe.get('cleanup_return', {}).get('state') == 'completed')
        if ((row["run_state"] == "completed" or cleanup_after_pass)
                and row["run_account"] == row["assigned_account"] and recipe.get("item_id") == row["id"]
                and recipe.get("batch_id") == row["batch_id"] and recipe.get("reference_id") == row["reference_id"]
                and recipe.get("mode") == "background_edit" and recipe.get("result_sha256") != row["reference_id"]
                and recipe.get("result_path") and recipe.get("result_sha256")):
            try:
                verify_product_result(recipe["result_sha256"], row.get("result_width"), row.get("result_height"), recipe.get("output_key"))
            except ValueError:
                return None
            return recipe["result_sha256"], Path(recipe["result_path"])
        return None

    @classmethod
    def view(cls, row):
        status, detail = row["status"], row["detail"]
        output = cls.output(row)
        if status == "submitted":
            status = row["run_state"] or "failed"
            detail = row["run_detail"] or ""
            if status == "completed":
                status = "quality_review" if output and not row['cell_jobs'] else "review"
                if row['cell_jobs']:
                    detail = "Bu görselin otomatik kalite kaydı doğrulanamadı."
            elif status == "review" and review_reports_quota(row):
                status = "quota"
        if row['run_phase'] == 'cleanup_media':
            status = 'paused' if row['run_state'] == 'paused' else 'cleanup_media'
            detail = row['run_detail'] or ''
        if not output and row["run_state"] == "completed" and status in ("approved","linked","linking","link_error"):
            status = "link_error" if row['cell_jobs'] else "review"
            detail = "Bu ürüne ait doğrulanmış çıktı yok."
        fields = ("id","sku","barcode","sheet","excel_row","slot","cell","run_id","review_reason","prompt_override","assigned_account")
        effective = row["prompt_override"] or row["batch_prompt"]
        recipe = json.loads(row["recipe"] or "{}")
        effective = recipe.get("prompt", effective)
        rejected_candidate = status in ("rejected", "quality_skipped") and recipe.get("rejected_sha256")
        return {**{k:row[k] for k in fields}, "status":status, "detail":detail, "has_source":bool(row["reference_id"]),
                "can_retry_quality":not row['cell_jobs'] and recipe.get("quality_attempt",1) < MAX_PRODUCT_ATTEMPTS,
                "quality_attempt_count":row['quality_attempt_count'],
                "has_result":bool(output or rejected_candidate), "link":row["link"] if output else "", "effective_prompt":effective,
                "chat_url":row["chat_url"] if EDIT_CHAT.fullmatch(row["chat_url"] or "") else ""}

    def recoverable_replies(self, batch_id, item_ids=None):
        item_ids = list(item_ids or [])
        predicate = " AND i.id IN (" + ",".join("?" for _ in item_ids) + ")" if item_ids else ""
        return {row["id"]: row for row in self.store.all(RECOVER_REPLY + predicate, (batch_id,*item_ids))
                if EDIT_CHAT.fullmatch(row["chat_url"] or "") and not review_reports_quota(row)}

    def recover_reply(self, item_id):
        with self.store.transaction() as db:
            item = self.item(item_id)
            row = self.recoverable_replies(item["batch_id"], [item_id]).get(item_id)
            if not row or self.closed or self.center.engine.stopping:
                raise ValueError("Bu ürünün gönderildiği sohbet kesin olarak doğrulanamadı.")
            account = db.execute("SELECT state,token_hash FROM accounts WHERE id=?", (row["account_id"],)).fetchone()
            if account["state"] != "ready" or not account["token_hash"]:
                raise ValueError("Bu ürünün gönderildiği hesabın oturumunu doğrulayın.")
            self.center.engine.ensure_pilot_account_available(db, row["account_id"], item["batch_id"])
            recipe = json.loads(item["recipe"])
            sent = json.loads(row["result"])
            for key in ("target_message_id", "output_key"):
                if sent.get(key):
                    if recipe.get(key) and recipe[key] != sent[key]:
                        raise ValueError("Ürün yanıtı gönderim kaydıyla eşleşmedi.")
                    recipe[key] = sent[key]
            # A late acknowledgement of a lost read/download must not advance the new observation.
            db.execute("""UPDATE commands SET state='resolved',updated=? WHERE run_id=? AND state='uncertain'
                          AND kind IN ('observe_edit','save_edit')""", (time.time(), row["run_id"]))
            db.execute("""UPDATE runs SET state='queued',phase='edit_observe',recipe=?,detail=?,updated=? WHERE id=?""",
                       (encode(recipe), "Gönderilen sohbetteki görsel aranıyor.", time.time(), row["run_id"]))
        return {"item_id": item_id, "run_id": row["run_id"]}

    def snapshot(self, batch_id=None, page=1):
        batches = self.store.all("""SELECT id,filename,created,status,cell_jobs FROM pilot_batches
                                    WHERE status!='importing' ORDER BY created DESC""")
        batch = self.store.one("SELECT * FROM pilot_batches WHERE id=?", (batch_id or (batches[0]["id"] if batches else ""),))
        items, stats, available = [], {}, []
        page = max(1, int(page))
        if batch:
            counts = self.store.all("""SELECT i.status,r.state AS run_state,count(*) AS n FROM pilot_items i
                LEFT JOIN runs r ON r.id=i.run_id WHERE i.batch_id=? GROUP BY i.status,r.state""",(batch["id"],))
            total = sum(c["n"] for c in counts)
            page = min(page,max(1,(total+49)//50))
            stats = {"total":total, "downloaded":sum(c["n"] for c in counts if c["run_state"]=="completed"),
                     "approved":sum(c["n"] for c in counts if c["status"] in ("approved","linked","linking","link_wait","link_review","link_error")),
                     "rejected":sum(c["n"] for c in counts if c["status"]=="rejected")}
            if batch['cell_jobs']:
                output = self.store.one("SELECT * FROM pilot_cell_outputs WHERE batch_id=?", (batch['id'],))
                stats.update(successful=sum(c['n'] for c in counts if c['status'] == 'linked'),
                             skipped=sum(c['n'] for c in counts if c['status'] == 'quality_skipped'),
                             link_error=sum(c['n'] for c in counts if c['status'] in ('link_error','link_review')),
                             source_error=sum(c['n'] for c in counts if c['status'] == 'failed'),
                             run_error=sum(c['n'] for c in counts if c['status'] == 'submitted' and
                                           c['run_state'] in ('review', 'failed', 'cancelled', 'completed')))
                batch['outputs_saved'] = bool(output and output['saved_version'])
                settled = sum(stats[key] for key in ('successful', 'skipped', 'link_error', 'source_error', 'run_error'))
                batch['outputs_pending'] = bool(output and output['version'] != output['saved_version'])
                batch['output_error'] = output['error'] if output else ''
                cleanup_due = self.store.one("""SELECT 1 FROM runs WHERE phase='cleanup_media'
                    AND json_extract(recipe,'$.batch_id')=? AND state IN ('queued','running','paused','review') LIMIT 1""", (batch['id'],))
                batch['finished'] = batch['outputs_saved'] and settled == total and not batch['outputs_pending'] and not cleanup_due
                if self.center.engine.media_cleanup:
                    stats.update(self.store.one(f"SELECT {MEDIA_COUNTS} FROM media_cleanup_jobs WHERE batch_id=?", (batch['id'],)))
                    waiting = self.store.all("""SELECT i.status,count(*) AS n FROM pilot_items i
                        WHERE i.batch_id=? AND i.status IN ('linked','quality_skipped') AND EXISTS (
                          SELECT 1 FROM media_cleanup_jobs j WHERE j.batch_id=i.batch_id AND j.item_id=i.id
                          AND j.deleted_at IS NULL) GROUP BY i.status""",(batch['id'],))
                    for group in waiting:
                        stats['successful' if group['status']=='linked' else 'skipped'] -= group['n']
                    batch['finished'] = batch['finished'] and not stats['media_pending']
            # Historical orbit receipts remain in the archive. Looking up this one indexed
            # digest avoids reading every image, recipe or artifact for the status counter.
            icons = self.store.all("""SELECT i.status,count(*) AS n FROM media m JOIN pilot_items i ON i.run_id=m.run_id
                JOIN runs r ON r.id=m.run_id AND r.account_id=m.account_id
                WHERE m.sha256=? AND m.source_key='edit:'||m.run_id AND i.batch_id=? AND r.state='completed'
                GROUP BY i.status""",(PRODUCT_ORBIT_SHA,batch["id"]))
            stats["downloaded"] -= sum(c["n"] for c in icons)
            stats["approved"] -= sum(c["n"] for c in icons if c["status"] in ("approved","linked","linking","link_error"))
            has_review = any(c["run_state"]=="review" and c["status"]=="submitted" for c in counts)
            items = [self.view(r) for r in self.store.all(ITEMS + """ WHERE i.rowid IN (SELECT rowid FROM pilot_items WHERE batch_id=? ORDER BY rowid LIMIT 50 OFFSET ?) ORDER BY i.rowid""", (batch["id"],(page-1)*50))]
            if batch['cell_jobs'] and items and self.center.engine.media_cleanup:
                rows = self.store.all(f"""SELECT item_id,{MEDIA_COUNTS},
                    MAX(CASE WHEN deleted_at IS NULL THEN detail END) AS media_detail
                    FROM media_cleanup_jobs WHERE batch_id=? AND item_id IN (SELECT value FROM json_each(?))
                    GROUP BY item_id""",(batch['id'],encode([i['id'] for i in items])))
                by_id = {row.pop('item_id'):row for row in rows}
                for item in items:
                    item.update(by_id.get(item['id'],{'media_downloaded':0,'media_deleted':0,'media_pending':0}))
            recoverable = self.recoverable_replies(batch["id"], [i["id"] for i in items if i["status"] == "review"]) if any(i["status"] == "review" for i in items) else {}
            for item in items:
                item["can_recover_reply"] = item["id"] in recoverable
            batch["can_retry_setup"] = bool(has_review
                                             and self.setup_recovery(batch["id"], first_only=True)[1])
            batch["can_retry_sources"] = any(c["status"] == "failed" and c["run_state"] is None for c in counts)
            if any(c["status"]=="source_wait" for c in counts):
                retry = self.store.one("""SELECT MIN(source_retry_at) AS earliest FROM pilot_items
                    WHERE batch_id=? AND status='source_wait'""",(batch["id"],))
                if retry["earliest"] is not None:
                    batch["next_source_retry"] = retry["earliest"]
                    batch["can_retry_sources"] |= retry["earliest"]<=time.time()
            batch["can_start"] = (batch["status"] in ("imported","paused") or batch["status"] != "preparing" and
                                  (batch["can_retry_sources"] or batch["can_retry_setup"] or
                                   any(c["run_state"] == "paused" for c in counts)))
            with self.store.lock:
                db = self.store.db
                batch["account_ids"] = self.members(db,batch["id"])
                batch["can_balance"] = (batch["status"]=="started" and len(batch["account_ids"])>1
                                        and any(c["run_state"]=="queued" for c in counts))
                if batch["can_start"]:
                    for account in db.execute("SELECT id FROM accounts WHERE state='ready' AND token_hash!='' ORDER BY id"):
                        try:
                            self.center.engine.ensure_pilot_account_available(db,account[0],batch["id"])
                        except ValueError:
                            continue
                        available.append(account[0])
        return dict(batch=batch, batches=batches, items=items, stats=stats, page=page, page_size=50,
                    account_limit=self.store.setting("production_profiles",1),available_account_ids=available,
                    default_prompt=DEFAULT_PROMPT)

    def result_file(self, row):
        output = self.output(row)
        if not output:
            raise ValueError("Bu ürüne ait doğrulanmış çıktı yok.")
        digest, path = output
        if not path.is_file() or file_hash(path) != digest:
            raise ValueError("İndirilen çıktı bulunamadı veya içeriği değişti.")
        width, height, _ = inspect(path)
        verify_product_result(digest, width, height)
        return digest, path

    def output_paths(self, batch_id):
        folder = self.outputs / 'Mod_2' / batch_id
        return folder / 'sonuc.xlsx', folder / 'kalite_raporu.csv'

    def write_pending_excel(self):
        if self.closed or self.center.engine.stopping or not self.exists():
            return
        self.setup()
        with self.store.lock:
            if self.writing_outputs or self.closed:
                return
            batch = self.store.one(f"""SELECT b.id,b.filename,b.workbook_sha,o.version,o.saved_version
                FROM pilot_cell_outputs o JOIN pilot_batches b ON b.id=o.batch_id
                WHERE o.version>o.saved_version AND o.next_write_at<=? AND b.status!='paused'
                  AND NOT EXISTS (SELECT 1 FROM pilot_items i LEFT JOIN runs r ON r.id=i.run_id
                    WHERE i.batch_id=b.id AND NOT {CELL_SETTLED})
                  AND NOT EXISTS (SELECT 1 FROM media_cleanup_jobs j
                    WHERE j.batch_id=b.id AND j.deleted_at IS NULL)
                ORDER BY o.next_write_at,b.created LIMIT 1""",
                (time.time(),))
            if not batch:
                return
            self.writing_outputs = True
        self.spawn(self.save_cell_outputs, batch)

    def linked_cells(self, batch_id):
        return self.store.all("""SELECT i.sheet,i.cell,i.link FROM pilot_items i
            JOIN pilot_quality_attempts q ON q.item_id=i.id AND q.run_id=i.run_id AND q.verdict='pass'
            WHERE i.batch_id=? AND i.status='linked' AND i.link!='' AND i.receipt!='' ORDER BY i.rowid""", (batch_id,))

    def cell_errors(self, batch_id):
        failures = self.store.all(f"""SELECT i.id,i.sheet,i.cell,i.excel_row,i.slot,i.sku,i.barcode,q.reason,
                   CASE i.status WHEN 'submitted' THEN r.detail ELSE i.detail END AS detail,
                   CASE i.status WHEN 'link_error' THEN 'Bağlantı hatası' WHEN 'link_review' THEN 'Yükleme incelemesi'
                                 WHEN 'failed' THEN 'Hazırlık hatası'
                                 WHEN 'submitted' THEN 'Üretim doğrulanamadı' END AS issue
            FROM pilot_items i LEFT JOIN runs r ON r.id=i.run_id
            LEFT JOIN pilot_quality_attempts q ON q.item_id=i.id AND i.status='quality_skipped'
            WHERE i.batch_id=? AND i.status!='linked' AND {CELL_SETTLED} ORDER BY i.rowid,q.attempt""", (batch_id,))
        grouped = {}
        for row in failures:
            item = grouped.setdefault(row['id'], {**row, 'attempts': []})
            if row['reason'] is not None:
                item['attempts'].append(row['reason'])
        return list(grouped.values())

    def write_cell_workbook(self, batch, destination, links):
        from .product_workbook import write_linked_workbook

        source = self.files / (batch['workbook_sha'] + '.xlsx')
        if not source.is_file() or file_hash(source) != batch['workbook_sha']:
            raise ValueError("Kaynak Excel bulunamadı veya içeriği değişti.")
        require_space((destination.parent, source.stat().st_size))
        write_linked_workbook(source, destination, ((r['sheet'], r['cell'], r['link']) for r in links))

    @staticmethod
    def write_cell_report(batch, destination, links, failures):
        from .product_workbook import write_skipped_report

        errors = sum(bool(row['issue']) for row in failures)
        stats = {'successful': len(links), 'skipped': len(failures) - errors, 'errors': errors}
        write_skipped_report(destination, batch['filename'], stats, failures)

    def save_cell_outputs(self, batch):
        error = ''
        try:
            with self.store.lock:
                if self.closed:
                    return
                links = self.linked_cells(batch['id'])
                failures = self.cell_errors(batch['id'])
            workbook, report = self.output_paths(batch['id'])
            self.write_cell_workbook(batch, workbook, links)
            self.write_cell_report(batch, report, links, failures)
        except Exception as exc:
            error = str(exc)[:400] or type(exc).__name__
        finally:
            with self.store.lock:
                self.writing_outputs = False
                if not self.closed:
                    with self.store.transaction() as db:
                        db.execute("""UPDATE pilot_cell_outputs SET saved_version=?,next_write_at=?,error=? WHERE batch_id=?""",
                            (batch['saved_version'] if error else batch['version'], time.time() + 30 if error else 0,
                             error, batch['id']))

    def export(self, batch_id, kind):
        self.setup()
        if kind not in ('excel', 'report'):
            raise ValueError("Çıktı Excel'i veya kalite raporunu seçin.")
        batch = self.store.one("""SELECT b.filename,b.workbook_sha,o.version,o.saved_version FROM pilot_batches b
            LEFT JOIN pilot_cell_outputs o ON o.batch_id=b.id WHERE b.id=? AND b.cell_jobs=1""", (batch_id,))
        if not batch:
            raise ValueError("Dosyaya ait hücre üretim kaydı bulunamadı.")
        workbook, report = self.output_paths(batch_id)
        stem = Path(batch['filename']).stem
        excel = kind == 'excel'
        saved = workbook if excel else report
        self.temporary.mkdir(parents=True, exist_ok=True)
        destination = self.temporary / ('export-' + uid() + saved.suffix)
        try:
            if batch['saved_version'] and batch['version'] == batch['saved_version'] and saved.is_file():
                require_space((destination.parent, saved.stat().st_size))
                shutil.copyfile(saved, destination)
            else:
                with self.store.lock:
                    links = self.linked_cells(batch_id)
                    failures = self.cell_errors(batch_id) if not excel else []
                if excel:
                    self.write_cell_workbook(batch, destination, links)
                else:
                    self.write_cell_report(batch, destination, links, failures)
        except BaseException:
            destination.unlink(missing_ok=True)
            raise
        if excel:
            return destination, stem + '_sonuc.xlsx', 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
        return destination, stem + '_kalite_raporu.csv', 'text/csv; charset=utf-8'

    def preview(self, item_id, kind):
        row = self.item(item_id)
        if kind == "source":
            reference = self.source_reference(row, row["workbook_sha"])
            source = self.store.setting("reference_" + reference)
            if not source:
                raise ValueError("Kaynak fotoğraf henüz hazırlanmadı.")
            path = Path(source["path"])
            if not path.is_file() or file_hash(path) != reference:
                raise ValueError("Kaynak dosya bulunamadı veya değişti.")
        elif kind == "result":
            rejected = json.loads(row["recipe"] or "{}").get("rejected_sha256")
            if row["status"] in ("rejected", "quality_skipped") and rejected:
                receipt = self.store.one("SELECT sha256 FROM media WHERE account_id=? AND run_id=? AND source_key=?",
                                         (row["assigned_account"],row["run_id"],"edit:"+row["run_id"]))
                if not receipt or receipt["sha256"] != rejected:
                    raise ValueError("Reddedilen denemenin dosyası doğrulanamadı.")
                artifact = self.center.engine.archive.for_run(row["assigned_account"],rejected,row["run_id"])
                if not artifact:
                    raise ValueError("Reddedilen dosya arşivde bulunamadı.")
                path = Path(artifact["path"])
            else:
                _, path = self.result_file(row)
        else:
            raise ValueError("Kaynak veya sonuç önizlemesini seçin.")
        with Image.open(path) as image:
            preview = ImageOps.exif_transpose(image)
            preview.thumbnail((1200,1800))
            # Preserve alpha so a transparent original remains distinguishable from an opaque backdrop.
            fmt = "PNG" if "A" in preview.getbands() or "transparency" in preview.info else "JPEG"
            with io.BytesIO() as buf:
                if fmt == "JPEG":
                    preview = preview.convert("RGB")
                preview.save(buf, fmt)
                return {"data":"data:image/" + fmt.lower() + ";base64," + base64.b64encode(buf.getvalue()).decode()}

    def review(self, data):
        item_id = data.get("item_id")
        decision = data.get("decision")
        if decision not in ("approve","reject"):
            raise ValueError("İnceleme kararı geçersiz.")
        row = self.item(item_id)
        if row['cell_jobs']:
            raise ValueError("Bu işte kalite kararı otomatik kaydedilir.")
        run_id = row["run_id"]
        recipe = json.loads(row["recipe"] or "{}")
        if (self.view(row)["status"] != "quality_review" or data.get("run_id", run_id) != run_id
                or (recipe.get("previous_run") and not data.get("run_id"))):
            raise ValueError("İncelenen deneme değişti veya karar zaten kaydedildi. Güncel sonucu açın.")
        digest, path = self.result_file(row)
        verdict = recipe.get("product_check")
        if decision == "approve" and not verdict:
            # Older downloads are checked before their first approval.
            from .product_quality import check_files
            source = self.store.setting("reference_" + row["reference_id"])
            if not source:
                raise ValueError("Kayıtlı kaynak fotoğraf bulunamadı.")
            verdict = check_files(source["path"], row["reference_id"], path, prompt=recipe.get("prompt",""))
        with self.store.transaction() as db:
            current = self.item(item_id)
            if (current["run_id"] != run_id or self.view(current)["status"] != "quality_review"
                    or self.output(current)[0] != digest):
                raise ValueError("İncelenen deneme değişti. Güncel sonucu açın.")
            reason = str(data.get("reason") or "")[:500]
            if verdict:
                recipe["product_check"] = verdict
            if decision == "reject" or verdict["verdict"] == "reject":
                run = db.execute("SELECT * FROM runs WHERE id=?", (run_id,)).fetchone()
                reason = reason if decision == "reject" else verdict["reason"]
                detail = self.center.engine.reject_product(db, run, recipe, digest, reason or "Görsel reddedildi.")
                db.execute("UPDATE runs SET recipe=?,state='review',phase='quality_rejected',generated=0,detail=?,updated=? WHERE id=?",
                           (encode(recipe),detail,time.time(),run_id))
                return {"item_id": item_id, "status": self.view(self.item(item_id))["status"], "detail": detail}
            db.execute("UPDATE runs SET recipe=? WHERE id=?", (encode(recipe),run_id))
            status = "approved"
            db.execute("UPDATE pilot_items SET status=?,review_reason=?,detail=? WHERE id=?", (status,reason,reason,item_id))
        if data.get("send_link", True):
            return self.queue_link(item_id)
        return {"item_id": item_id, "status":status}

    def queue_link(self, item_id):
        with self.store.transaction() as db:
            row = self.item(item_id)
            if self.closed or self.center.engine.stopping:
                raise ValueError("Merkez kapanıyor.")
            if row["status"] in ("linking","linked"):
                return {"item_id": item_id, "status":row["status"]}
            if row["status"] not in ("approved","link_error","link_wait","link_review"):
                raise ValueError("Link Merkezi için kalite kontrolü geçmiş bir görsel gerekli." if row['cell_jobs']
                                 else "Link Merkezi’ne aktarmadan önce ürün fotoğrafını onaylayın.")
            if row['run_phase'] == 'cleanup_media':
                raise ValueError("Bu görselin Medya temizliği tamamlanınca bağlantı sırası açılır.")
            if db.execute("SELECT status FROM pilot_batches WHERE id=?", (row['batch_id'],)).fetchone()[0] == 'paused':
                raise ValueError("Bu Excel işi duraklatıldı.")
            if row['status'] == 'link_wait' and row['link_retry_at'] > time.time():
                return {"item_id": item_id, "status":"link_wait", "detail":row['detail']}
            valid_output = self.output(row)
            if row['cell_jobs']:
                passed = db.execute("""SELECT 1 FROM pilot_quality_attempts
                    WHERE item_id=? AND run_id=? AND verdict='pass'""", (item_id, row['run_id'])).fetchone()
                if not (valid_output and passed):
                    detail = "Bu hücre için otomatik kalite kontrolünden geçen çıktı doğrulanamadı."
                    db.execute("UPDATE pilot_items SET status='link_error',detail=? WHERE id=?", (detail, item_id))
                    return {"item_id": item_id, "status": "link_error", "detail": detail}
            elif not valid_output:
                raise ValueError("Bu ürüne ait doğrulanmış çıktı yok.")
            if not self.link_slots(db):
                db.execute("UPDATE pilot_items SET status='link_wait',link_retry_at=0 WHERE id=?", (item_id,))
                return {"item_id": item_id, "status":"link_wait"}
            db.execute("UPDATE pilot_items SET status='linking',detail='' WHERE id=?", (item_id,))
        self.spawn(self.link_result, row)
        return {"item_id": item_id, "status":"linking"}

    def link_slots(self, db):
        active, = db.execute("SELECT COUNT(*) FROM pilot_items WHERE status='linking'").fetchone()
        return max(0, MAX_CELL_LINKS - active)

    def link_approved(self):
        """Resume durable, automatically approved cell outputs without regenerating images."""
        if self.closed or self.center.engine.stopping or not self.exists():
            return
        self.setup()
        with self.store.lock:
            items = self.store.all("""SELECT i.id FROM pilot_items i JOIN pilot_batches b ON b.id=i.batch_id
                JOIN runs r ON r.id=i.run_id
                WHERE r.state='completed' AND b.status IN ('started','preparing')
                  AND ((b.cell_jobs=1 AND i.status='approved') OR (i.status='link_wait' AND i.link_retry_at<=?))
                ORDER BY i.rowid LIMIT ?""", (time.time(), self.link_slots(self.store.db),))
            for item in items:
                self.queue_link(item['id'])

    def link_result(self, row):
        def remember_upload(attempt):
            with self.store.transaction() as db:
                if self.closed or self.center.engine.stopping:
                    raise LinkDeferred('Link Merkezi adımı yeniden açıldığında sürdürülecek.')
                changed = db.execute("""UPDATE pilot_items SET uploaded_via=? WHERE id=? AND run_id=? AND status='linking'
                        AND EXISTS (SELECT 1 FROM pilot_batches b WHERE b.id=pilot_items.batch_id AND b.status!='paused')""",
                    (encode(attempt),row['id'],row['run_id'])).rowcount
                if not changed:
                    raise LinkDeferred('Bağlantı adımı duraklatıldı.')

        failures, deadline = row['link_failures'], 0
        try:
            digest, path = self.result_file(row)
            attempt = json.loads(row['uploaded_via'])
            if not attempt and (row['link'] or row['receipt']):
                attempt = {'legacy':True}
            url, receipt = upload_result({**row, "result_sha":digest, "remember_upload":remember_upload,
                                          "upload_attempt":attempt}, path)
            if row['cell_jobs']:
                from .product_workbook import validate_result_link

                validate_result_link(url)
                if not receipt:
                    raise ValueError("Bağlantının yükleme kaydı doğrulanamadı.")
            status, detail = "linked", ""
            failures = 0
        except LinkDeferred as exc:
            url, receipt, detail = "", "", str(exc)[:400]
            failures += 1
            status = "link_review" if exc.uncertain and failures >= 6 else "link_wait"
            deadline = max(exc.retry_at, time.time() + min(900, 15 * 2 ** min(failures-1,6))) if status == "link_wait" else 0
        except LinkReview as exc:
            url, receipt, status, detail = "", "", "link_review", str(exc)[:400]
        except Exception as exc:
            url, receipt, status, detail = "", "", "link_error", str(exc)[:400]
        with self.store.lock:
            if not self.closed:
                with self.store.transaction() as db:
                    db.execute("""UPDATE pilot_items SET link=?,receipt=?,status=?,detail=?,link_retry_at=?,link_failures=?,
                        uploaded_via=CASE WHEN ?='linked' THEN '{}' ELSE uploaded_via END
                        WHERE id=? AND run_id=? AND status='linking'""",
                        (url,receipt,status,detail,deadline,failures,status,row["id"],row['run_id']))

