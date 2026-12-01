from __future__ import annotations

import argparse
import base64
import hashlib
import json
import mimetypes
import os
import secrets
import shutil
import socket
import sqlite3
import tempfile
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

from . import startup
from .archive import Archive, file_hash, inspect
from .credentials import RegistrationCredentials
from .engine import Engine
from . import pilot_quota_resume as capacity
from .enrollment import Enrollment
from .grabmail import GrabMail
from .mailbox import MailError
from .lifecycle import Lifecycle
from .media_cleanup import MediaCleanup, gallery_identity
from .profiles import launch_profile
from .product_pilot import ProductPilot
from .queue_handoff import QueueHandoff
from .preflight import CENTER_PROTOCOL, Preflight, check_result
from .storage_layout import InstallationBusy, StorageLayout, installation_lock
from .storage_space import require_space
from .store import Store, encode, uid
from .storage_space import MAX_IMAGE_BYTES, StorageSpaceUnavailable


class Center:
    def __init__(self, base: Path, data: Path):
        self.base, self.data = base.resolve(), data.resolve()
        self.layout = StorageLayout(self.base, self.data)
        self.data.mkdir(parents=True, exist_ok=True)
        self.store = Store(self.data / 'center.sqlite3')
        draft = self.store.setting('draft', {})
        if not self.store.flows() and len(draft.get('prompts', [])) == 4 and (draft.get('reference_id') or any(draft['prompts'])):
            self.store.backup_before_schema()
            with self.store.transaction():
                flow_id = self.store.save_flow('Mevcut akış', draft)
                self.store.set_setting('draft', {**draft, 'flow_id': flow_id, 'flow_name': 'Mevcut akış'})
        self.engine = Engine(self.store)
        self.download_root = Path(self.store.setting('download_root', str(self.layout.default_download))).resolve()
        self.archive = Archive(self.store, Path(self.store.setting('archive_root', str(self.layout.default_archive))), [self.download_root])
        self.preflight = Preflight(self.base, self.data, self.store.setting,
                                   outputs=self.layout.outputs, temporary=self.layout.temporary,
                                   default_download=self.layout.default_download, default_archive=self.layout.default_archive)
        self.pilot_issue = None
        self.engine.archive = self.archive
        self.engine.media_cleanup = MediaCleanup(self.engine)
        self.mail = GrabMail(self.store)
        self.credentials = RegistrationCredentials(self.store)
        self.url = ''
        key_path = self.data / 'panel.key'
        if not key_path.exists():
            key_path.write_text(secrets.token_urlsafe(32), encoding='utf-8')
        self.ui_key = key_path.read_text(encoding='utf-8').strip()
        self.stop = threading.Event()
        self.profile_wake = threading.Event()
        self.enrollments = Enrollment(self.store, self.engine, self.mail, self.profile, self.stop)
        self.lifecycle = Lifecycle(self)
        self.pilot = ProductPilot(self)
        self.handoff = QueueHandoff(self)
        self.startup_supported = startup.supported(self.base, self.data)
        self.autostart = self.startup_supported and startup.enabled(self.base)

    def direct_profiles(self):
        """Recover and dispatch production independently of the panel."""
        last_launch = {}
        next_quota_check = 0
        next_handoff = 0

        def launch(account_id):
            try:
                self.profile(account_id)
            except Exception as exc:
                if not self.stop.is_set():
                    self.store.event('profile_error', str(exc), account_id)

        while not self.stop.is_set():
            self.profile_wake.wait(3)
            self.profile_wake.clear()
            if self.stop.is_set():
                break
            try:
                if self.engine.stopping:
                    continue
                self.enrollments.status.reconcile()
                self.engine.recover_downloads()
                self.engine.recover_offline()
                if time.monotonic() >= next_quota_check:
                    next_quota_check = time.monotonic() + 60
                    capacity.start_due(self.engine, time.time())
                if time.monotonic() >= next_handoff:
                    next_handoff = time.monotonic() + 5
                    self.handoff.refresh()
                    if self.engine.product_edits_available:
                        self.pilot.retry_sources()
                        if self.component_available('link_center'):
                            self.pilot.link_approved()
                        self.pilot.write_pending_excel()
                with self.store.lock:
                    db = self.store.db
                    checks = [r[0] for r in db.execute("SELECT account_id FROM commands WHERE " +
                                                     capacity.CHECK_COMMAND + " ORDER BY created")]
                    account_ids = self.engine.production_accounts(db)
                    cleaning = self.engine.media_cleanup.wake_accounts(db, time.time())
                    account_ids = list(dict.fromkeys(checks + account_ids + cleaning[:self.store.setting('production_profiles',1)]))
                for account_id in account_ids:
                    run = self.store.one("SELECT profile,seen FROM accounts WHERE id=?", (account_id,))
                    if not run or not run['profile'] or (run['seen'] and time.time()-run['seen'] < 15):
                        continue
                    if time.time() - last_launch.get(account_id, 0) < 120:
                        continue
                    last_launch[account_id] = time.time()
                    threading.Thread(target=launch, args=(account_id,), daemon=True, name='account-profile').start()
            except Exception as exc:
                self.store.event('profile_error', str(exc))

    def component_available(self, component):
        try:
            self.preflight.require(component)
        except ValueError:
            return False
        return True

    def check_startup(self):
        self.preflight.check()
        self.engine.product_edits_available = all(
            self.component_available(component) for component in ('excel_reader', 'quality_model'))

    def start_pilot(self):
        if not self.engine.product_edits_available:
            return
        try:
            self.pilot.resume()
        except (OSError, sqlite3.Error, ValueError, RuntimeError):
            self.engine.product_edits_available = False
            self.pilot_issue = check_result(
                'pilot_schema', 'Excel iş kayıtlarının güncellenmesi', 'mod2',
                'Excel iş kayıtlarının yedeği veya şema güncellemesi tamamlanamadı.',
                'Yedek hedefi izinlerini ve boş alanı kontrol edin, ardından başlangıç kontrollerini yineleyin.')
        else:
            self.pilot_issue = None

    def startup_report(self):
        return self.preflight.report() + ([self.pilot_issue] if self.pilot_issue else [])

    def state(self):
        accounts = self.store.all("""SELECT id,label,email,state,seen,profile,detail,created,
            NULLIF(token_hash,'') IS NOT NULL AS paired,
            (SELECT COUNT(*) FROM media m WHERE m.account_id=accounts.id) AS archived FROM accounts ORDER BY created,id""")
        now = time.time()
        with self.store.lock:
            for account in accounts:
                info = capacity.status(self.store.db, account, now)
                account.update({key: info.get(key) for key in ('session_status','session_fresh','quota_status','next_check')})
        return {'accounts': accounts,
                'runs': self.store.all("""SELECT id,account_id,state,phase,cycle,generated,detail,chat_url,created,updated,
                                          json_extract(recipe,'$.mode') AS mode,
                                          json_extract(recipe,'$.batch_size') AS requested,
                                          json_extract(recipe,'$.series_last_count') AS series_verified,
                                          json_extract(recipe,'$.series_last_observed') AS series_observed,
                                          (SELECT COUNT(*) FROM run_history_keys k WHERE k.run_id=runs.id AND k.kind='series_missing') AS series_missing,
                                          (SELECT COUNT(*) FROM media m WHERE m.run_id=runs.id) AS archived,
                                          (SELECT COUNT(*) FROM media_cleanup_jobs j WHERE j.run_id=runs.id AND j.sha256!='') AS media_downloaded,
                                          (SELECT COUNT(*) FROM media_cleanup_jobs j WHERE j.run_id=runs.id AND j.deleted_at IS NOT NULL) AS media_deleted,
                                          (SELECT COUNT(*) FROM media_cleanup_jobs j WHERE j.run_id=runs.id AND j.deleted_at IS NULL) AS media_pending,
                                          (SELECT detail FROM media_cleanup_jobs j WHERE j.run_id=runs.id AND j.deleted_at IS NULL
                                               ORDER BY j.protected DESC,j.created LIMIT 1) AS media_detail FROM runs
                                          WHERE COALESCE(json_extract(recipe,'$.mode'),'') != 'background_edit'
                                          ORDER BY created DESC LIMIT 250"""),
                'events': self.store.all('SELECT * FROM events ORDER BY seq DESC LIMIT 60'),
                'queue_handoffs': self.handoff.snapshot(),
                'enrollments': self.enrollments.status.snapshots(),
                'counts': self.store.one('SELECT (SELECT COUNT(*) FROM artifacts) AS files,(SELECT COUNT(*) FROM media) AS sources,(SELECT COUNT(*) FROM accounts WHERE state=\'ready\') AS ready'),
                'recipe': self.store.setting('draft', {}), 'flows': self.store.flows(), 'mail': self.store.setting('grabmail_usage', {}), 'lifecycle': self.lifecycle.state(),
                'preflight': self.startup_report(),
                'settings': {'production_profiles': self.store.setting('production_profiles', 1), 'archive_root': str(self.archive.root), 'download_root': str(self.download_root), 'allow_signup_password': self.store.setting('allow_signup_password', False),
                             'startup_supported': self.startup_supported, 'windows_autostart': self.autostart},
                'extension_path': self.store.setting('extension_path', str(self.base / 'MetaAI_Toplu_Indirici_v2_1')),
                'live_acceptance': 'Gerçek Meta kayıt/üretim zinciri ayrıca doğrulanmalıdır.'}

    def reference(self, value):
        raw = base64.b64decode(str(value).split(',')[-1], validate=True)
        return self.reference_bytes(raw)

    def reference_bytes(self, raw):
        if not 0 < len(raw) <= 16 * 1024 * 1024:
            raise ValueError('Referans 16 MB veya daha küçük olmalı.')
        sha = hashlib.sha256(raw).hexdigest()
        require_space((self.layout.temporary, len(raw)))
        root = self.layout.references
        root.mkdir(exist_ok=True)
        self.layout.temporary.mkdir(parents=True, exist_ok=True)
        pending = self.layout.temporary / (uid() + '.pending')
        try:
            pending.write_bytes(raw)
            width, height, ext = inspect(pending)
            destination = root / (sha + '.' + ext)
            with self.store.lock:
                if not destination.is_file() or file_hash(destination) != sha:
                    os.replace(pending, destination)
                self.store.set_setting('reference_' + sha, {'path': str(destination),
                    'mime': mimetypes.guess_type(str(destination))[0], 'name': destination.name})
        finally:
            pending.unlink(missing_ok=True)
        return {'reference_id': sha, 'width': width, 'height': height}

    def profile(self, account_id):
        if self.lifecycle.closing:
            raise ValueError('Uygulama güvenle kapanıyor.')
        account = self.store.one('SELECT token_hash FROM accounts WHERE id=?', (account_id,))
        if not account:
            raise ValueError('Hesap bulunamadı.')
        url = 'https://www.meta.ai/' if account['token_hash'] else self.url + '/connect#' + self.store.pairing(account_id, managed=True)
        starting_key = 'profile_starting_' + account_id
        extension = Path(self.store.setting('extension_path', str(self.base / 'MetaAI_Toplu_Indirici_v2_1')))
        self.store.set_setting(starting_key, time.time() + 90)
        try:
            profile = launch_profile(self.data, extension, account_id, url, download_root=self.download_root)
            launched = time.time()
            with self.store.transaction() as db:
                db.execute('UPDATE accounts SET profile=? WHERE id=?', (profile, account_id))
            deadline, relayed = time.monotonic() + 10, False
            while not self.stop.is_set() and time.monotonic() < deadline:
                current = self.store.one('SELECT token_hash,seen FROM accounts WHERE id=?', (account_id,))
                if current['token_hash'] and current['seen'] and current['seen'] >= launched:
                    self.store.event('profile_ready', 'Profil izni ve eklenti bağlantısı otomatik doğrulandı.', account_id)
                    return {'profile': profile, 'connected': True}
                if not relayed and time.time() - launched > 1:
                    # Some Chrome starts display the supplied address without
                    # loading its document. Forward the same URL to the owned
                    # instance, with command dispatch still gated above.
                    launch_profile(self.data, extension, account_id, url, download_root=self.download_root)
                    relayed = True
                self.stop.wait(0.1)
            return {'profile': profile, 'connected': False}
        finally:
            self.store.set_setting(starting_key, 0)


    def ui_action(self, path, data):
        if path == '/ui/preflight':
            was_available = self.engine.product_edits_available
            self.check_startup()
            if not self.lifecycle.closing and not was_available:
                self.start_pilot()
            return {'preflight': self.startup_report()}
        if path == '/ui/shutdown':
            return {'lifecycle': self.lifecycle.request_shutdown()}
        if path == '/ui/panel-close':
            if not self.lifecycle.closing and isinstance(data.get('draft'), dict):
                self.store.set_setting('draft', data['draft'])
            return {}
        if self.lifecycle.closing:
            raise ValueError('Uygulama güvenle kapanıyor; yeni iş başlatılamaz.')
        if path == '/ui/panel-ping':
            return {'lifecycle': self.lifecycle.state()}
        if path == '/ui/stop-all':
            with self.store.transaction() as db:
                db.execute('UPDATE media_cleanup_jobs SET paused=1 WHERE deleted_at IS NULL')
                self.handoff.clear()
                return self.lifecycle.pause_all()
        if path == '/ui/retry-media-cleanup':
            return self.engine.media_cleanup.retry(batch_id=data.get('batch_id'))
        if path == '/ui/queue-handoff':
            result = self.handoff.resume(data)
            self.profile_wake.set()
            return result
        if path == '/ui/pilot-import':
            self.preflight.require('excel_reader')
        if path == '/ui/pilot-start':
            self.preflight.require('quality_model')
        if path == '/ui/pilot-link':
            self.preflight.require('link_center')
        if path.startswith('/ui/pilot-'):
            if self.pilot_issue:
                raise ValueError(self.pilot_issue['detail'] + ' ' + self.pilot_issue['remedy'])
            return self.pilot.action(path, data)
        if path == '/ui/account':
            return {'account_id': self.store.add_account(data.get('label'), data.get('email', ''))}
        if path == '/ui/pair':
            return {'code': self.store.pairing(data['account_id'])}
        if path == '/ui/profile':
            return self.profile(data['account_id'])
        if path == '/ui/check':
            result = {'command_id': self.engine.queue_check(data['account_id'])}
            self.profile_wake.set()
            return result
        if path == '/ui/reference':
            return self.reference(data['data'])
        if path == '/ui/reference-preview':
            ref = self.store.setting('reference_' + str(data.get('reference_id', '')))
            if not ref or not Path(ref['path']).is_file():
                raise ValueError('Referans dosyası bulunamadı; tekrar seçin.')
            return {'data': 'data:' + ref['mime'] + ';base64,' + base64.b64encode(Path(ref['path']).read_bytes()).decode()}
        if path == '/ui/flow-save':
            return {'flow_id': self.store.save_flow(data.get('name'), data['recipe'], data.get('flow_id'))}
        if path == '/ui/draft':
            self.store.set_setting('draft', data)
            return {}
        if path == '/ui/start':
            if data.get('flow_id'):
                flow = self.store.one('SELECT * FROM flows WHERE id=?', (data['flow_id'],))
                if not flow:
                    raise ValueError('Kayıtlı akış bulunamadı.')
                recipe = {**json.loads(flow['recipe']), 'flow_id': flow['id'], 'flow_name': flow['name']}
            else:
                recipe = data['recipe']
            if not self.store.setting('reference_' + str(recipe.get('reference_id', ''))):
                raise ValueError('Referans dosyası bulunamadı; yeniden seçin.')
            if data.get('production_mode') == 'same_chat':
                recipe = {**recipe, 'mode': 'same_chat'}
                if data.get('chat_url'):
                    recipe.update(series_chat_url=data['chat_url'], series_existing_step=data.get('existing_step'))
            return {'runs': self.engine.start(recipe, data['account_ids'], continue_chat=bool(data.get('flow_id')) and data.get('new_chat') is not True)}
        if path == '/ui/control':
            run = self.store.one('SELECT recipe FROM runs WHERE id=?', (data['run_id'],))
            if run and json.loads(run['recipe']).get('mode') == 'background_edit':
                raise ValueError('Bu ürünü Arka plan değiştirme bölümünden yönetin.')
            return self.engine.control(data['run_id'], data['action'], data.get('observation')) or {}
        if path == '/ui/enroll':
            return {'id': self.enrollments.start(data['count'], data.get('domain', 'grabmail.io'), data.get('name', ''), data.get('birthday', ''), data.get('auto_identity') is True)}
        if path == '/ui/enroll-control':
            if data['action'] == 'resume':
                self.enrollments.resume(data['id'])
            elif data['action'] == 'pause':
                self.enrollments.pause(data['id'])
            else:
                raise ValueError('Hesap hazırlama işlemi geçersiz.')
            return {}
        if path == '/ui/settings':
            download = Path(data['download_root']).expanduser().resolve()
            archive = Path(data['archive_root']).expanduser().resolve()
            profile_count = int(data.get('production_profiles', self.store.setting('production_profiles', 1)))
            if not 1 <= profile_count <= 8:
                raise ValueError('Eşzamanlı üretim profili sayısı 1–8 arasında olmalı.')
            if not download.is_dir():
                raise ValueError('Chrome indirme klasörü mevcut bir klasör olmalı.')
            self.layout.validate_media_folders(download, archive)
            archive.mkdir(parents=True, exist_ok=True)
            autostart = data.get('windows_autostart', self.autostart)
            if not isinstance(autostart, bool):
                raise ValueError('Windows açılış seçimi geçersiz.')
            if autostart != self.autostart:
                if not self.startup_supported:
                    raise ValueError('Windows açılış ayarı yalnız kurulu Merkez için kullanılabilir.')
                startup.set_enabled(self.base, autostart)
                self.autostart = autostart
            self.store.set_setting('production_profiles', profile_count)
            self.store.set_setting('download_root', str(download))
            self.store.set_setting('archive_root', str(archive))
            self.download_root = download
            self.archive.root, self.archive.download_roots = archive, [download]
            self.store.set_setting('allow_signup_password', data.get('allow_signup_password') is True)
            return {}
        if path == '/ui/audit':
            rows = self.store.all('SELECT sha256 FROM artifacts')
            missing = [r['sha256'] for r in rows if not self.archive.valid(r['sha256'], force=True)]
            return {'total': len(rows), 'missing': len(missing)}
        if path == '/ui/export':
            import csv
            import io
            output = io.StringIO(newline='')
            writer = csv.writer(output, delimiter=';')
            writer.writerow(['Hesap', 'Kaynak', 'SHA256', 'Dosya', 'Genislik', 'Yukseklik', 'Bayt'])
            rows = self.store.all('SELECT a.label,m.source_key,f.sha256,f.path,f.width,f.height,f.bytes FROM media m JOIN artifacts f ON f.sha256=m.sha256 JOIN accounts a ON a.id=m.account_id ORDER BY m.created')
            for row in rows:
                writer.writerow([("'" + str(value)) if str(value).lstrip().startswith(('=', '+', '-', '@')) else value for value in row.values()])
            return {'csv': output.getvalue()}
        raise ValueError('Bilinmeyen panel işlemi.')

    def bridge_action(self, path, account, data):
        account_id = account['id']
        if path == '/bridge/download-space':
            size = data.get('bytes', MAX_IMAGE_BYTES)
            if type(size) is not int or not 1 <= size <= MAX_IMAGE_BYTES:
                raise ValueError('İndirme boyutu geçersiz.')
            try:
                self.archive.download_space(size)
            except StorageSpaceUnavailable as exc:
                return {'available': False, 'detail': str(exc)}
            return {'available': True}
        if path == '/bridge/cleanup-candidates':
            command = self.store.one("""SELECT c.run_id,c.payload,r.recipe FROM commands c JOIN runs r ON r.id=c.run_id
                WHERE c.id=? AND c.account_id=? AND r.account_id=c.account_id AND c.kind='cleanup_media'
                  AND c.state='dispatched' AND r.state='running' AND r.phase='cleanup_media'""",
                                     (data.get('command_id'), account_id))
            keys = data.get('keys', [])
            if (not command or (self.engine.stopping and not self.engine.draining) or not isinstance(keys, list)
                    or len(keys) > 180 or any(not isinstance(k, str) for k in keys)):
                raise ValueError('Medya temizliği için bu işe ait etkin komut gerekli.')
            recipe = json.loads(command['recipe'])
            allowed = set(json.loads(command['payload'])['source_keys']) & set(recipe['cleanup_keys'])
            matches = list(dict.fromkeys(k for k in keys if k in allowed and gallery_identity(k)))
            if recipe.get('mode') == 'background_edit':
                source = 'edit:' + command['run_id']
                output = recipe.get('output_key')
                valid = output in matches and self.archive.cleanup_copies(account_id,command['run_id'],[source])
                return {'keys': [output] if valid else []}
            verified = self.archive.cleanup_copies(account_id, command['run_id'], matches)
            return {'keys': list(verified)}
        if path == '/bridge/chat-button-file':
            from .native_download import NativeDownloadPending, native_artifact
            run = self.store.one("""SELECT c.payload,c.created,r.chat_url FROM commands c JOIN runs r ON r.id=c.run_id
                WHERE c.id=? AND c.account_id=? AND r.account_id=c.account_id AND c.run_id=?
                AND c.kind='save_edit' AND c.state='dispatched' AND r.phase IN ('edit_save','single_save')
                AND r.state IN ('running','paused')""", (data.get('command_id'),account_id,data.get('run_id')))
            if not run:
                raise ValueError('Sohbet indirmesi için doğrulanmış etkin komut yok.')
            payload = json.loads(run['payload'])
            started = data.get('started')
            if (payload.get('mode') != 'background_edit' or payload.get('chat_url') != run['chat_url'] or
                    data.get('output_key') != payload.get('output_key') or
                    not isinstance(started,(float,int)) or not run['created']-1 <= started/1000 <= time.time()+1):
                raise ValueError('İndirilen dosyanın sohbeti veya tıklama zamanı eşleşmedi.')
            reference = self.store.setting('reference_'+payload['reference_id'])
            if not reference:
                raise ValueError('Kaynak ürün bulunamadı.')
            try:
                artifact = native_artifact(self.data/'profiles'/account_id,run['chat_url'],started,
                                           self.archive.download_roots,Path(reference['path']),reference_sha=payload['reference_id'],
                                           allow_unchanged=payload.get('cell_jobs') == 1)
            except NativeDownloadPending:
                return {'pending':True}
            return {'native':artifact}
        if path == '/bridge/poll':
            self.preflight.observe_extension(account_id, data)
            waiting = data.get('journal_id')
            if data.get('recovery_protocol') == 1 and isinstance(waiting,str) and waiting and not self.engine.stopping:
                row = self.store.one('SELECT state FROM commands WHERE id=? AND account_id=?', (waiting,account_id))
                if not row or row['state'] not in ('pending','dispatched'):
                    return {'command': None, 'journal_settled': True}
            return {'command': self.engine.poll(account_id,recovery_protocol=data.get('recovery_protocol') == 1,
                scoped_cleanup=data.get('scoped_cleanup') is True)}
        if path == '/bridge/cleanup-file':
            return self.engine.media_cleanup.authorize(account_id,data.get('command_id'),data.get('source_key'))
        if path == '/bridge/cleanup-receipt':
            return self.engine.media_cleanup.receipt(account_id,data.get('command_id'),data.get('source_key'))
        if path == '/bridge/heartbeat':
            self.engine.heartbeat(account_id, data['command_id'])
            if isinstance(data.get('storage_wait'), str):
                detail = data['storage_wait'][:1500]
                with self.store.transaction() as db:
                    db.execute("""UPDATE runs SET detail=?,updated=? WHERE detail!=? AND state IN ('running','paused')
                        AND id=(SELECT run_id FROM commands WHERE id=? AND account_id=?
                            AND kind='save_edit' AND state='dispatched')""",
                               (detail, time.time(), detail, data['command_id'], account_id))
            if isinstance(data.get('diagnostic'), dict):
                self.enrollments.status.observe(account_id, data['command_id'], data['diagnostic'])
            return {}
        if path == '/bridge/result':
            return self.engine.acknowledge(account_id, data['command_id'], data['result'], queue_cell_quality=True)
        if path == '/bridge/sources':
            keys = data.get('keys', [])
            if data.get('physical') is True:
                return {'known': {}, 'physical': True}  # Older extensions cannot authorize Media deletion.
            if data.get('run_id'):
                run = self.store.one('SELECT phase,recipe FROM runs WHERE id=? AND account_id=?', (data['run_id'], account_id))
                if not run:
                    raise ValueError('Arşiv oturumu bu hesaba ait değil.')
                recipe = json.loads(run['recipe'])
                if recipe.get('mode') == 'background_edit':
                    raise ValueError('Ürün düzenlemesinde yalnız ilgili sohbet yanıtı kullanılabilir.')
                if run['phase'] == 'baseline':
                    return {'known': {}}
                if recipe.get('mode') == 'same_chat':
                    owners = self.store.all("""SELECT source_key FROM media WHERE account_id=? AND run_id=?
                        AND source_key IN (SELECT value FROM json_each(?))""",(account_id,data['run_id'],encode(keys[:180])))
                    keys = [row['source_key'] for row in owners]
                excluded = self.engine.history_keys(data['run_id'],recipe,subset=keys)
                keys = [key for key in keys if key not in excluded]
            try:
                return {'known': self.archive.sources(account_id, keys, data.get('run_id'), history=True)}
            except StorageSpaceUnavailable as exc:
                return {'storage_wait': str(exc)}
        edit_command_id = None
        scoped_series = False
        if path in ('/bridge/hash', '/bridge/commit') and data.get('run_id'):
            run = self.store.one('SELECT phase,recipe,state FROM runs WHERE id=? AND account_id=?', (data['run_id'], account_id))
            if not run:
                raise ValueError('Arşiv oturumu bu hesaba ait değil.')
            recipe = json.loads(run['recipe'])
            product = recipe.get('mode') == 'background_edit'
            if product or run['phase'] == 'single_save' or data.get('command_id'):
                saving = self.store.one("""SELECT id,payload FROM commands WHERE run_id=? AND account_id=?
                                           AND kind='save_edit' AND state='dispatched'""", (data['run_id'], account_id))
                payload = json.loads(saving['payload']) if saving else {}
                expected_key = 'edit:' + data['run_id'] if product else payload.get('output_key')
                if (path != '/bridge/commit' or run['phase'] != ('edit_save' if product else 'single_save') or not saving
                        or run['state'] not in ('running', 'paused')
                        or (('command_id' in data or payload.get('require_command_id')) and data.get('command_id') != saving['id'])
                        or not expected_key or data.get('source_key') != expected_key
                        or (recipe.get('cell_jobs') != 1 and data.get('sha256') == recipe['reference_id'])):
                    raise ValueError('Yeni görsel etkin ürün yanıtıyla eşleştirilemedi.')
                edit_command_id = saving['id']
            if recipe.get('mode') == 'same_chat':
                scoped_series = True
                archiving = self.store.one("""SELECT payload FROM commands
                    WHERE run_id=? AND account_id=? AND kind='archive' AND state='dispatched'
                      AND json_extract(payload,'$.mode')='same_chat'""", (data['run_id'], account_id))
                if (run['phase'] != 'series_archive' or not archiving or run['state'] not in ('running', 'paused')
                        or data.get('source_key') not in json.loads(archiving['payload']).get('include_keys', [])):
                    raise ValueError('Görsel etkin sohbet turunun indirme listesine ait değil.')
                if self.store.one("SELECT 1 AS found FROM media WHERE account_id=? AND source_key=? AND run_id IS NOT ?",
                                  (account_id,data.get('source_key'),data['run_id'])):
                    raise ValueError('Görsel başka bir üretim kaydına ait. Arşiv ve Medya sahipliği değişmedi.')
            if run['phase'] == 'baseline' or self.engine.history_keys(data['run_id'],recipe,subset=[data.get('source_key')]):
                raise ValueError('Başlangıçta bulunan eski görsel bu akışa kaydedilemez.')
        if path in ('/bridge/hash', '/bridge/commit') and str(data.get('source_key', '')).startswith('edit:'):
            if not data.get('run_id') or recipe.get('mode') != 'background_edit':
                raise ValueError('Ürün görseli için eşleşen bir düzenleme işi gerekli.')
        if path == '/bridge/hash':
            sha = str(data.get('sha256', ''))
            try:
                artifact = self.archive.for_run(account_id, sha, data.get('run_id')) or self.archive.receipt(sha)
            except StorageSpaceUnavailable as exc:
                return {'storage_wait': str(exc)}
            if artifact:
                self.archive.alias(account_id, str(data['source_key']), sha, data.get('run_id'), scoped_series=scoped_series)
            return {'artifact': artifact}
        if path == '/bridge/commit':
            try:
                artifact = self.archive.commit(account_id, str(data['source_key']), str(data['filename']),
                                               str(data['sha256']), data.get('run_id'), edit_command_id=edit_command_id,
                                               scoped_series=scoped_series)
            except StorageSpaceUnavailable as exc:
                return {'storage_wait': str(exc)}
            return {'artifact': artifact}
        if path == '/bridge/reference':
            command = self.store.one("SELECT payload FROM commands WHERE account_id=? AND kind='upload_reference' AND state='dispatched' AND id=?", (account_id, data['command_id']))
            if not command:
                raise ValueError('Referans için etkin yükleme komutu gerekli.')
            ref = self.store.setting('reference_' + json.loads(command['payload'])['reference_id'])
            if not ref:
                raise ValueError('Referans bulunamadı.')
            return {'name': ref['name'], 'mime': ref['mime'], 'data': base64.b64encode(Path(ref['path']).read_bytes()).decode()}
        if path == '/bridge/mail-code':
            mailbox = self.store.one("SELECT address FROM mailboxes WHERE account_id=? AND provider='grabmail'", (account_id,))
            if not mailbox:
                raise ValueError('Bu hesabın GrabMail kutusu kayıtlı değil.')
            after = float(data['after'])
            if not time.time() - 900 <= after <= time.time() + 10:
                raise ValueError('Kod istek zamanı geçersiz.')
            try:
                return {'code': self.mail.candidate_code(mailbox['address'], after), 'retry_after': 2}
            except MailError as exc:
                return {'code': None, 'retry_after': max(2, exc.retry_after), 'detail': str(exc)}
        if path == '/bridge/registration-secret':
            command = self.store.one("SELECT id FROM commands WHERE account_id=? AND id=? AND kind='signup' AND state='dispatched'", (account_id, data['command_id']))
            if not command or not self.store.setting('allow_signup_password', False):
                raise ValueError('Yeni kayıt için otomatik parola oluşturma izni yok.')
            return {'password': self.credentials.get_or_create(account_id)}
        raise ValueError('Bilinmeyen eklenti işlemi.')


def handler_for(center: Center):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def handle(self):
            try:
                super().handle()
            except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
                self.close_connection = True

        def log_message(self, *_):
            pass  # URLs, pairing codes and prompts never enter access logs.

        def local(self):
            return self.headers.get('Host') == urlsplit(center.url).netloc

        def reply(self, data, status=200, content_type='application/json; charset=utf-8'):
            body = data if isinstance(data, bytes) else encode(data).encode()
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' data:; style-src 'self'; script-src 'self'; connect-src 'self'; frame-ancestors 'none'")
            origin = self.headers.get('Origin', '')
            if origin == center.url or origin.startswith('chrome-extension://'):
                self.send_header('Access-Control-Allow-Origin', origin)
                self.send_header('Vary', 'Origin')
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self):
            if not self.local():
                return self.reply({'error': 'Yerel adres gerekli.'}, 403)
            self.send_response(204)
            origin = self.headers.get('Origin', '')
            if origin == center.url or origin.startswith('chrome-extension://'):
                self.send_header('Access-Control-Allow-Origin', origin)
            self.send_header('Access-Control-Allow-Headers', 'Authorization, Content-Type')
            self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
            self.send_header('Content-Length', '0')
            self.end_headers()

        def do_GET(self):
            if not self.local():
                return self.reply({'error': 'Yerel adres gerekli.'}, 403)
            path = urlsplit(self.path).path
            if path == '/health':
                return self.reply({'ok': True, 'application': 'meta-ai-center', 'version': '1.0', 'bridge_protocol': CENTER_PROTOCOL})
            if path == '/favicon.ico':
                return self.reply(b'', status=204, content_type='image/x-icon')
            if path == '/ui/state':
                if not secrets.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + center.ui_key):
                    return self.reply({'error': 'Panel anahtarı gerekli. Uygulamayı kısayoldan açın.'}, 401)
                return self.reply({'ok': True, **center.state()})
            if path == '/ui/pilot-export':
                if not secrets.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + center.ui_key):
                    return self.reply({'error': 'Panel anahtarı gerekli.'}, 401)
                try:
                    args = parse_qs(urlsplit(self.path).query)
                    if args['kind'][0] == 'excel':
                        center.preflight.require('excel_reader')
                    artifact, filename, content_type = center.pilot.export(args['batch_id'][0], args['kind'][0])
                except (ValueError, KeyError, TypeError, OSError) as exc:
                    return self.reply({'error': str(exc)[:700]}, 400)
                self.send_response(200)
                self.send_header('Content-Type', content_type)
                self.send_header('Content-Length', str(artifact.stat().st_size))
                self.send_header('Content-Disposition', "attachment; filename*=UTF-8''" + quote(filename, safe=''))
                self.send_header('Cache-Control', 'no-store')
                self.end_headers()
                with artifact.open('rb') as result:
                    shutil.copyfileobj(result, self.wfile)
                return
            names = {'/': 'index.html', '/app.js': 'app.js', '/style.css': 'style.css', '/connect': 'connect.html', '/profile-connect.js': 'profile-connect.js', '/product-pilot.js': 'product-pilot.js'}
            if path not in names:
                return self.reply({'error': 'Bulunamadı.'}, 404)
            file = Path(__file__).parent / 'web' / names[path]
            self.reply(file.read_bytes(), content_type=(mimetypes.guess_type(str(file))[0] or 'text/plain') + '; charset=utf-8')

        def do_POST(self):
            try:
                self.connection.settimeout(15)
                if not self.local():
                    return self.reply({'error': 'Yerel adres gerekli.'}, 403)
                length = int(self.headers.get('Content-Length', '0'))
                if urlsplit(self.path).path == '/ui/pilot-workbook':
                    return self.upload_workbook(length)
                if not 0 < length <= 24 * 1024 * 1024:
                    self.close_connection = True
                    return self.reply({'error': 'İstek boyutu geçersiz.'}, 413)
                # Consume the bounded body even for an unauthorized request. Otherwise
                # HTTP/1.1 may parse leftover JSON as a second request or reset the socket
                # before Windows clients can read the rejection response.
                raw = self.rfile.read(length)
                origin = self.headers.get('Origin', '')
                if origin and origin != center.url and not origin.startswith('chrome-extension://'):
                    return self.reply({'error': 'Kaynak izinli değil.'}, 403)
                path = urlsplit(self.path).path
                auth = self.headers.get('Authorization', '')
                if path != '/pair':
                    if path.startswith('/ui/'):
                        if not secrets.compare_digest(auth, 'Bearer ' + center.ui_key):
                            return self.reply({'error': 'Panel anahtarı geçersiz.'}, 401)
                    else:
                        account = center.store.authenticated(auth.removeprefix('Bearer '))
                        if not account or not auth.startswith('Bearer '):
                            return self.reply({'error': 'Eklenti eşleştirmesi gerekli.'}, 401)
                data = json.loads(raw)
                if not isinstance(data, dict):
                    raise ValueError('JSON nesnesi gerekli.')
                if path == '/pair':
                    result = center.store.pair(data.get('code', ''))
                elif path.startswith('/ui/'):
                    result = center.ui_action(path, data)
                else:
                    result = center.bridge_action(path, account, data)
                self.reply({'ok': True, **result})
            except (ValueError, KeyError, TypeError, OSError) as exc:
                self.reply({'ok': False, 'error': str(exc)[:700]}, 400)
            except Exception as exc:
                center.store.event('server_error', type(exc).__name__ + ': ' + str(exc)[:300])
                self.reply({'ok': False, 'error': 'İşlem kaydedilemedi. Hata günlüğünü kontrol edin.'}, 500)

        def upload_workbook(self, length):
            # Closing the connection also discards unread bytes on a rejected upload.
            self.close_connection = True
            if self.headers.get('Origin') not in (None, center.url):
                return self.reply({'error': 'Kaynak izinli değil.'}, 403)
            if not secrets.compare_digest(self.headers.get('Authorization', ''), 'Bearer ' + center.ui_key):
                return self.reply({'error': 'Panel anahtarı geçersiz.'}, 401)
            if center.lifecycle.closing:
                raise ValueError('Merkez kapanıyor.')
            filename = Path(unquote(self.headers.get('X-Workbook-Name', ''))).name
            if Path(filename).suffix.lower() != '.xlsx' or length <= 0:
                raise ValueError('Dolu bir .xlsx ürün listesi seçin.')
            center.preflight.require('excel_reader')
            center.layout.temporary.mkdir(parents=True, exist_ok=True)
            if length > min(shutil.disk_usage(folder).free for folder in (center.data, center.layout.temporary)):
                return self.reply({'error': 'Excel için yeterli boş disk alanı yok.'}, 413)
            path = None
            try:
                with tempfile.NamedTemporaryFile(dir=center.layout.temporary, suffix='.part', delete=False) as pending:
                    path = Path(pending.name)
                    remaining = length
                    while remaining:
                        block = self.rfile.read(min(1024 * 1024, remaining))
                        if not block:
                            raise ValueError('Excel aktarımı yarım kaldı. Dosyayı tekrar seçin.')
                        pending.write(block)
                        remaining -= len(block)
                options = {"limit": int(self.headers.get("X-Product-Limit", "20"))}
                if self.headers.get("X-Product-Mode") == "cells":
                    options["cell_jobs"] = True
                self.reply({'ok': True, **center.pilot.import_path(filename, path, owned=True, **options)})
            finally:
                if path is not None:
                    path.unlink(missing_ok=True)
    return Handler


class LocalHTTPServer(ThreadingHTTPServer):
    # HTTPServer enables SO_REUSEADDR by default. On Windows that can admit
    # multiple live listeners and send account requests to different processes.
    allow_reuse_address = False

    def server_bind(self):
        if os.name == 'nt':
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()


def make_server(base: Path, data: Path, port=8766):
    server = LocalHTTPServer(('127.0.0.1', port), BaseHTTPRequestHandler)
    try:
        center = Center(base, data)
        server.RequestHandlerClass = handler_for(center)
    except BaseException:
        server.server_close()
        raise
    server.daemon_threads = True
    center.url = 'http://127.0.0.1:' + str(server.server_port)
    return center, server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--data-dir', type=Path)
    parser.add_argument('--no-open', action='store_true')
    args = parser.parse_args()
    base = Path(__file__).resolve().parents[1]
    data = args.data_dir or base / 'meta_ai_center_data'
    layout = StorageLayout(base, data)
    lock = installation_lock(layout)
    locked = False
    try:
        lock.__enter__()
        locked = True
        center, server = make_server(base, data, args.port)
    except OSError as error:
        if locked:
            lock.__exit__(None, None, None)
        # A second shortcut must reuse this application's server, never kill a port owner.
        from urllib.request import urlopen
        url = 'http://127.0.0.1:' + str(args.port)
        try:
            with urlopen(url + '/health', timeout=2) as response:
                if json.load(response).get('application') != 'meta-ai-center':
                    raise ValueError('Port başka bir uygulamada.')
            key = (data / 'panel.key').read_text(encoding='utf-8').strip()
            if not args.no_open:
                webbrowser.open(url + '/#' + key)
            return
        except Exception:
            if isinstance(error, InstallationBusy):
                raise SystemExit(str(error))
            raise SystemExit('Merkez başlatılamadı. Klasör izinlerini, yedek hedefini ve bağlantı portunu kontrol edin.')
    except BaseException:
        if locked:
            lock.__exit__(None, None, None)
        raise
    try:
        run_center(center, server, args.no_open)
    finally:
        lock.__exit__(None, None, None)


def run_center(center, server, no_open=False):
    if center.download_root == center.layout.default_download.resolve():
        try:
            center.download_root.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    center.check_startup()
    with center.store.transaction() as db:
        db.execute("UPDATE enrollment SET state='review',detail='Uygulama yeniden başladı. Açık hesap durumunu kontrol edin.' WHERE state IN ('pending','running')")
    print('Meta AI Merkezi: ' + center.url + ' — kapatmak için Ctrl+C', flush=True)
    center.lifecycle.arm(server)
    center.start_pilot()
    center.engine.resume()
    threading.Thread(target=center.pilot.run_quality, daemon=True, name='product-quality').start()
    threading.Thread(target=center.direct_profiles, daemon=True, name='profil-sirasi').start()
    if not no_open:
        webbrowser.open(center.url + '/#' + center.ui_key)
    try:
        server.serve_forever(poll_interval=0.3)
    except KeyboardInterrupt:
        pass
    finally:
        if not center.lifecycle.closing:
            center.lifecycle.request_shutdown('Uygulama penceresi kapatıldı.')
        center.lifecycle.done.wait(90)
        server.server_close()
        center.pilot.close()
        center.store.close()


if __name__ == '__main__':
    main()
