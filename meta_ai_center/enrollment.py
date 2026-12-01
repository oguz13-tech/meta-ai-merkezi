from __future__ import annotations

import json
import random
import secrets
import threading
import time
from datetime import date, timedelta

from .store import encode, uid
from .enrollment_status import EnrollmentStatus


class Enrollment:
    """Havuz hazırlama işleri ve etkin hesap kimliği yeniden başlatmada korunur."""

    def __init__(self, store, engine, mail, open_profile, stop):
        self.store, self.engine, self.mail = store, engine, mail
        self.open_profile, self.stop = open_profile, stop
        self.lock = threading.Lock()
        self.poll_seconds = 1
        self.profile_retry_seconds = 15
        self.profile_connect_timeout = 45
        self.status = EnrollmentStatus(store)

    @staticmethod
    def identity(config):
        if not config['auto_identity']:
            return config['name'], config['birthday']
        name = random.choice(['Deniz', 'Eren', 'Arda', 'Bora', 'Can', 'Umut', 'Mert', 'Emre']) + ' ' + random.choice(['Aydın', 'Yılmaz', 'Kaya', 'Demir', 'Arslan', 'Yıldız', 'Çelik', 'Şahin'])
        birthday = (date(1980, 1, 1) + timedelta(days=secrets.randbelow(7300))).isoformat()
        return name, birthday

    def start(self, count, domain, name='', birthday='', auto_identity=False):
        count = int(count)
        if not 1 <= count <= 500:
            raise ValueError('Hesap adedi 1–500 arasında olmalı.')
        if domain not in ('grabmail.io', 'mixozia.com', 'linqmail.com'):
            raise ValueError('GrabMail genel alan adı seçin.')
        if not auto_identity:
            if not name.strip() or not birthday:
                raise ValueError('Kayıtta istenirse kullanılacak adınızı ve doğum tarihinizi girin.')
            date.fromisoformat(birthday)
        if not self.lock.acquire(blocking=False):
            raise ValueError('Hesap oluşturma işlemi zaten sürüyor.')
        enrollment_id = uid()
        try:
            with self.store.transaction() as db:
                db.execute('INSERT INTO enrollment(id,target,created) VALUES(?,?,?)', (enrollment_id, count, time.time()))
                db.execute('INSERT INTO settings VALUES(?,?)', ('enrollment_' + enrollment_id, encode({'domain': domain, 'name': name.strip(), 'birthday': birthday, 'auto_identity': auto_identity, 'current': None})))
            self._spawn(enrollment_id)
        except BaseException:
            self.lock.release()
            raise
        return enrollment_id

    def resume(self, enrollment_id):
        row = self.store.one('SELECT * FROM enrollment WHERE id=?', (enrollment_id,))
        if not row or row['state'] == 'completed':
            raise ValueError('Devam edilebilecek hesap hazırlama işi bulunamadı.')
        if not self.store.setting('enrollment_' + enrollment_id):
            raise ValueError('Bu hazırlama işinin devam bilgisi yok. Mevcut hesap profili korunuyor.')
        if not self.lock.acquire(blocking=False):
            raise ValueError('Bir hesap hazırlama işi zaten çalışıyor.')
        config = self.store.setting('enrollment_' + enrollment_id)
        config['resume_challenge_once'] = True
        try:
            with self.store.transaction() as db:
                self.store.set_setting('enrollment_' + enrollment_id, config)
                db.execute("UPDATE enrollment SET state='pending' WHERE id=? AND state!='completed'", (enrollment_id,))
            self._spawn(enrollment_id)
        except BaseException:
            self.lock.release()
            raise

    def pause(self, enrollment_id):
        with self.store.transaction() as db:
            db.execute("UPDATE enrollment SET state='paused',detail='Yeni hesap ekleme duraklatıldı; etkin profil korunuyor.' WHERE id=? AND state IN ('pending','running')", (enrollment_id,))

    def _spawn(self, enrollment_id):
        threading.Thread(target=self._work, args=(enrollment_id,), daemon=True, name='hesap-hazirlama').start()

    def _open_profile(self, enrollment_id, config, account_id):
        config['current']['profile_attempts'] = config['current'].get('profile_attempts', 0) + 1
        with self.store.transaction() as db:
            db.execute('UPDATE settings SET value=? WHERE key=?', (encode(config), 'enrollment_' + enrollment_id))
            db.execute('UPDATE enrollment SET detail=? WHERE id=?', ('Uygulama profili ve eklenti bağlantısı otomatik hazırlanıyor.', enrollment_id))
        self.open_profile(account_id)
        with self.store.transaction() as db:
            db.execute("UPDATE enrollment SET detail='Meta kaydı ve e-posta doğrulaması yürütülüyor.' WHERE id=? AND state='running'", (enrollment_id,))

    def _work(self, enrollment_id):
        state, detail = 'review', 'Hazırlama tamamlanamadı.'
        try:
            with self.store.transaction() as db:
                # A pause can arrive before the background worker has even started.
                if not db.execute("UPDATE enrollment SET state='running' WHERE id=? AND state='pending'", (enrollment_id,)).rowcount:
                    state, detail = 'paused', 'Hazırlama duraklatıldı; mevcut kayıt korundu.'
                    return
            while not self.stop.is_set():
                row = self.store.one('SELECT * FROM enrollment WHERE id=?', (enrollment_id,))
                if row['state'] == 'paused':
                    state, detail = 'paused', 'Hazırlama duraklatıldı; kayıtlar korundu.'
                    break
                if row['created_count'] >= row['target']:
                    state, detail = 'completed', f"{row['created_count']} hesap Meta oturumuyla doğrulandı."
                    break
                config = self.store.setting('enrollment_' + enrollment_id)
                current = config.get('current')
                if not current:
                    address = self.mail.create(config['domain'])
                    name, birthday = self.identity(config)
                    with self.store.transaction() as db:
                        number = db.execute('SELECT COUNT(*) FROM accounts').fetchone()[0] + 1
                        account_id = self.store.add_account(f'Hesap {number:03d}', address)
                        db.execute('INSERT INTO mailboxes VALUES(?,?,?,?,?)', (account_id, 'grabmail', address, '', time.time()))
                        command_id = self.engine._command(db, account_id, None, 'signup', {'email': address, 'name': name, 'birthday': birthday, 'allow_password_creation': self.store.setting('allow_signup_password', False)})
                        current = {'account_id': account_id, 'command_id': command_id}
                        config['current'] = current
                        db.execute('UPDATE settings SET value=? WHERE key=?', (encode(config), 'enrollment_' + enrollment_id))
                account_id, command_id = current['account_id'], current['command_id']
                account = self.store.one('SELECT * FROM accounts WHERE id=?', (account_id,))
                with self.store.transaction() as db:
                    db.execute('UPDATE enrollment SET detail=? WHERE id=?', (f"{row['created_count'] + 1}/{row['target']}: Meta kaydı doğrulanıyor.", enrollment_id))
                command = self.store.one('SELECT * FROM commands WHERE id=?', (command_id,))
                if command['state'] in ('uncertain','cancelled','resolved') and account['state'] != 'ready':
                    raise ValueError('Önce bu hesabın profilinde oturumu kontrol edin. Önceki kayıt komutunun sonucu doğrulanamadı.')
                if command['state'] == 'finished' and account['state'] != 'ready':
                    previous = json.loads(command['result'] or '{}')
                    if (previous.get('before_send') is True and previous.get('outcome') == 'error') or (previous.get('outcome') in ('challenge', 'error') and config.pop('resume_challenge_once', False)):
                        payload = {**json.loads(command['payload']), 'resume_from': command_id, 'allow_password_creation': self.store.setting('allow_signup_password', False)}
                        with self.store.transaction() as db:
                            command_id = self.engine._command(db, account_id, None, 'signup', payload)
                            config['current']['command_id'] = command_id
                            db.execute('UPDATE settings SET value=? WHERE key=?', (encode(config), 'enrollment_' + enrollment_id))
                    else:
                        raise ValueError('Bu hesabın açık profilindeki adımı tamamlayıp oturumu kontrol edin. ' + str(previous.get('detail', '')))
                if account['state'] != 'ready' and (not account['seen'] or time.time() - account['seen'] > 15):
                    self._open_profile(enrollment_id, config, account_id)
                connection_started = time.time()
                last_profile_open = connection_started
                deadline = time.time() + 900
                while not self.stop.is_set() and time.time() < deadline:
                    status = self.store.one('SELECT state FROM enrollment WHERE id=?', (enrollment_id,))
                    if status['state'] == 'paused':
                        state, detail = 'paused', 'Hazırlama duraklatıldı; etkin hesap korunuyor.'
                        break
                    account = self.store.one('SELECT state,seen,token_hash FROM accounts WHERE id=?', (account_id,))
                    cmd = self.store.one('SELECT state,result FROM commands WHERE id=?', (command_id,))
                    if account['state'] == 'ready':
                        config['current'] = None
                        with self.store.transaction() as db:
                            if not self.status.record_success(enrollment_id, account_id, command_id):
                                raise ValueError('Hesabın oturum doğrulama sonucu bulunamadı; başarı sayılmadı.')
                            db.execute('UPDATE settings SET value=? WHERE key=?', (encode(config), 'enrollment_' + enrollment_id))
                            if self.store.setting('profile_managed_' + account_id, False) and not db.execute("SELECT id FROM runs WHERE account_id=? AND state IN ('queued','running','paused')", (account_id,)).fetchone():
                                self.engine._command(db, account_id, None, 'close_profile', {})
                        # Wait for the closure request to be acknowledged before opening
                        # the next app profile; user-paired existing Chrome is never closed.
                        close_deadline = time.time() + 15
                        while not self.stop.is_set() and time.time() < close_deadline:
                            pending = self.store.one("SELECT id FROM commands WHERE account_id=? AND kind='close_profile' AND state IN ('pending','dispatched')", (account_id,))
                            if not pending:
                                break
                            self.stop.wait(self.poll_seconds)
                        break
                    if cmd['state'] in ('uncertain','cancelled','resolved'):
                        raise ValueError('Kayıt komutunun sonucu doğrulanamadı. Aynı hesabın profilinde oturumu kontrol edin.')
                    if cmd['state'] == 'finished':
                        result = json.loads(cmd['result'] or '{}')
                        raise ValueError('Hesap hazır sayılmadı. ' + str(result.get('detail', '')))
                    # Reopen only an unpaired profile whose signup has NEVER been
                    # dispatched. A submitted registration/form is not navigated away.
                    if not account['token_hash'] and cmd['state'] == 'pending':
                        now = time.time()
                        if now - connection_started > self.profile_connect_timeout:
                            raise ValueError('Profil merkezle otomatik bağlanamadı; aynı hesap ve e-posta korundu.')
                        if now - last_profile_open > self.profile_retry_seconds and config['current'].get('profile_attempts', 0) < 2:
                            self.store.event('profile_reconnect', 'Gönderilmemiş hesap kaydı aynı profilde otomatik yeniden bağlanıyor.', account_id)
                            self._open_profile(enrollment_id, config, account_id)
                            last_profile_open = time.time()
                    self.stop.wait(self.poll_seconds)
                else:
                    if self.stop.is_set():
                        state, detail = 'paused', 'Uygulama kapatıldı; aynı hesaptan devam edilebilir.'
                    else:
                        raise ValueError('Hesap 15 dakika içinde doğrulanamadı; profil ve komut kaydı korundu.')
                    break
                if state == 'paused':
                    break
            else:
                state, detail = 'paused', 'Uygulama kapatıldı; kayıtlar korundu.'
        except Exception as exc:
            state, detail = 'review', str(exc)[:1000]
            self.store.event('enrollment_error', detail)
        finally:
            try:
                self.status.reconcile()
                with self.store.transaction() as db:
                    row = db.execute('SELECT created_count,target FROM enrollment WHERE id=?', (enrollment_id,)).fetchone()
                    if row['created_count'] >= row['target']:
                        state, detail = 'completed', f"{row['created_count']} hesap Meta oturumuyla doğrulandı."
                    db.execute('UPDATE enrollment SET state=?,detail=? WHERE id=?', (state, detail, enrollment_id))
            finally:
                self.lock.release()
