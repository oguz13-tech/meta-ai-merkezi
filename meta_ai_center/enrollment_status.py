from __future__ import annotations

import hashlib
import json
import time

from .store import encode


class EnrollmentStatus:
    """Reconcile recorded results and report health; never dispatch a command."""

    def __init__(self, store):
        self.store = store

    def record_success(self, enrollment_id, account_id, command_id):
        with self.store.transaction() as db:
            config = self.store.setting('enrollment_' + enrollment_id, {})
            current = config.get('current') or {}
            if current.get('account_id') != account_id or current.get('command_id') != command_id:
                return False
            command = db.execute("SELECT * FROM commands WHERE id=? AND account_id=? AND kind='signup'",
                                 (command_id, account_id)).fetchone()
            if not command:
                return False
            # A later explicit session check can confirm a previously uncertain result.
            proofs = db.execute("SELECT id,result,updated FROM commands WHERE account_id=? AND kind IN ('signup','check_session') AND state='finished' AND created>=? ORDER BY updated DESC",
                                (account_id, command['created'])).fetchall()
            proof = next((p for p in proofs if self._confirmed(p['result'])), None)
            if not proof:
                return False
            inserted = db.execute('INSERT OR IGNORE INTO enrollment_receipts(enrollment_id,account_id,command_id,verified_at) VALUES(?,?,?,?)',
                                  (enrollment_id, account_id, proof['id'], proof['updated'])).rowcount
            if inserted:
                db.execute('UPDATE enrollment SET created_count=created_count+1 WHERE id=?', (enrollment_id,))
                self.store.event('enrollment_counted', 'Doğrulanmış hesap hazırlama sayacına kaydedildi.', account_id)
            return True

    @staticmethod
    def _confirmed(result):
        try:
            value = json.loads(result or '{}')
            return value.get('outcome') == 'ok' and value.get('session_confirmed') is True
        except (ValueError, AttributeError):
            return False

    def reconcile(self):
        for row in self.store.all("SELECT * FROM enrollment WHERE state!='completed'"):
            config = self.store.setting('enrollment_' + row['id'], {})
            current = config.get('current') or {}
            if current:
                self.record_success(row['id'], current.get('account_id'), current.get('command_id'))
            if not current and row['created_count'] < row['target']:
                continue
            with self.store.transaction() as db:
                db.execute("UPDATE enrollment SET state='completed',detail=created_count || ' hesap Meta oturumuyla doğrulandı.' WHERE id=? AND created_count>=target AND state!='completed'",
                           (row['id'],))

    def observe(self, account_id, command_id, diagnostic, now=None):
        now = time.time() if now is None else now
        with self.store.transaction() as db:
            command = db.execute("SELECT id FROM commands WHERE id=? AND account_id=? AND state='dispatched'",
                                 (command_id, account_id)).fetchone()
            if not command:
                return
            # Diagnostics contain field descriptions, never field values or mail codes.
            self.store.set_setting('diagnostic_' + account_id, diagnostic)
            fingerprint = hashlib.sha256(encode(diagnostic).encode()).hexdigest()
            key = 'command_progress_' + command_id
            previous = self.store.setting(key, {})
            changed_at = previous.get('changed_at', now) if previous.get('fingerprint') == fingerprint else now
            self.store.set_setting(key, {'fingerprint': fingerprint, 'changed_at': changed_at, 'observed_at': now})

    def snapshots(self, now=None):
        self.reconcile()
        now = time.time() if now is None else now
        rows = self.store.all('SELECT * FROM enrollment ORDER BY created DESC LIMIT 20')
        for row in rows:
            row.update(display_state=row['state'], activity_at=row['created'], progress_detail='')
            current = (self.store.setting('enrollment_' + row['id'], {}) or {}).get('current') or {}
            account = self.store.one('SELECT label,seen FROM accounts WHERE id=?', (current.get('account_id'),))
            command = self.store.one('SELECT id,state,created,updated FROM commands WHERE id=? AND account_id=?',
                                     (current.get('command_id'), current.get('account_id')))
            if not account or not command:
                continue
            row['account_label'] = account['label']
            progress = self.store.setting('command_progress_' + command['id'], {})
            changed_at = progress.get('changed_at', command['created'])
            row['activity_at'] = max(row['created'], command['created'], changed_at,
                                     command['updated'] if command['state'] == 'finished' else 0)
            row['last_progress_at'] = changed_at
            row['last_connection_at'] = account['seen']
            if row['state'] not in ('running', 'pending'):
                continue
            elapsed = max(0, int(now - changed_at))
            diagnostic = self.store.setting('diagnostic_' + current['account_id'], {})
            heading = str(diagnostic.get('heading') or '').strip()[:150]
            step = heading or ('Meta oturum ekranı' if diagnostic.get('page') else 'Profil bağlantısı')
            row['progress_detail'] = f"{account['label']} · Son gözlemlenen adım: {step}."
            if not account['seen'] or now - account['seen'] > 30:
                row['display_state'] = 'offline'
                row['progress_detail'] += ' Tarayıcı bağlantısı bekleniyor; ilerleme doğrulanamıyor.'
            elif elapsed >= 90:
                row['display_state'] = 'waiting'
                row['progress_detail'] += f' Tarayıcı bağlı; {elapsed} saniyedir yeni ekran değişikliği gözlenmedi.'
            else:
                row['progress_detail'] += f' Son ekran değişikliği {elapsed} saniye önce.'
        return rows
