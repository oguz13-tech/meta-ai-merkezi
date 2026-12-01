from __future__ import annotations

import threading
import time

from .profiles import close_owned_profiles


class Lifecycle:
    """Explicit pause and bounded shutdown of the background worker."""

    def __init__(self, center):
        self.center = center
        self.lock = threading.RLock()
        self.closing = False
        self.closed = False
        self.reason = ''
        self.phase = 'running'
        self.done = threading.Event()
        self.clock = time.monotonic
        self.drain_timeout = 30
        self.profile_timeout = 8
        self.finish_server = lambda: None
        self.profile_closer = lambda: close_owned_profiles(center.data)

    def state(self):
        with self.lock:
            return {'closing': self.closing,
                    'closed': self.closed, 'phase': self.phase, 'reason': self.reason}

    def arm(self, server):
        self.finish_server = server.shutdown

    def pause_all(self):
        with self.center.store.transaction() as db:
            self.center.pilot.pause_preparation(db)
            jobs = db.execute("UPDATE runs SET state='paused',detail='Tüm işler durduruldu; kayıtlar korundu.',updated=? WHERE state IN ('running','queued','quality')", (time.time(),)).rowcount
            enrollments = db.execute("UPDATE enrollment SET state='paused',detail='Tüm işler durduruldu; hesap kaydı korundu.' WHERE state IN ('running','pending')").rowcount
        return {'runs_paused': jobs, 'enrollments_paused': enrollments}

    def request_shutdown(self, reason='Güvenle kapat düğmesi kullanıldı.'):
        with self.lock:
            if self.closing:
                return self.state()
            # Serialize the dispatch gate with Engine.poll's store transaction.
            with self.center.store.transaction():
                self.center.engine.stopping = True
            self.closing, self.reason, self.phase = True, reason, 'draining'
            self.center.stop.set()  # Stops profile launching and enrollment workers.
            threading.Thread(target=self._shutdown, daemon=True, name='safe-shutdown').start()
            return self.state()

    def _shutdown(self):
        store = self.center.store
        close_ids = []
        try:
            deadline = self.clock() + self.drain_timeout
            while self.clock() < deadline:
                active = store.one("SELECT COUNT(*) AS n FROM commands WHERE state='dispatched' AND kind!='close_profile' AND updated>?", (time.time()-30,))['n']
                preparing = store.one("SELECT COUNT(*) AS n FROM settings WHERE key LIKE 'profile_starting_%' AND CAST(value AS REAL)>?", (time.time(),))['n']
                if not active and not preparing and not self.center.pilot.busy():
                    break
                time.sleep(0.1)
            with store.transaction() as db:
                # Keep dispatched commands for the browser journal on the next start.
                self.center.engine.draining = False
                # Only recent, explicitly app-managed pairings may receive this command.
                accounts = db.execute("SELECT a.id FROM accounts a JOIN settings s ON s.key='profile_managed_'||a.id WHERE s.value='true' AND a.seen>?", (time.time()-120,)).fetchall()
                for account in accounts:
                    close_ids.append(self.center.engine._command(db, account['id'], None, 'close_profile', {}))
            self.phase = 'closing_profiles'
            deadline = self.clock() + self.profile_timeout
            while close_ids and self.clock() < deadline:
                remaining = store.one("SELECT COUNT(*) AS n FROM commands WHERE kind='close_profile' AND state IN ('pending','dispatched') AND updated>?", (time.time()-30,))['n']
                if not remaining:
                    break
                time.sleep(0.1)
            # Also closes an unpaired app-owned profile, without touching personal Chrome.
            self.profile_closer()
        except Exception as exc:
            store.event('shutdown_error', str(exc)[:500])
        finally:
            with store.transaction() as db:
                for identifier in close_ids:
                    db.execute("UPDATE commands SET state='cancelled' WHERE id=? AND state IN ('pending','dispatched')", (identifier,))
            store.event('shutdown', 'Uygulama güvenle kapatıldı; işler ve hesap kayıtları korundu.')
            with self.lock:
                self.closed, self.phase = True, 'closed'
            self.done.set()
            self.finish_server()
