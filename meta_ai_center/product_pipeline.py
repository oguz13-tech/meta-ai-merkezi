"""Bounded source work for the cell queue and latency-based concurrency limits."""
from concurrent.futures import FIRST_COMPLETED, wait
from contextlib import contextmanager
import threading
import time


PREFETCH_PER_PROFILE = 12


class AdaptiveLimit:
    def __init__(self, maximum, slow_after):
        self.maximum = maximum
        self.current = maximum
        self.slow_after = slow_after
        self.baseline = None
        self.slow = self.healthy = 0
        self.lock = threading.Condition()
        self.active = 0

    @contextmanager
    def worker(self):
        with self.lock:
            self.lock.wait_for(lambda: self.active < self.current)
            self.active += 1
        try:
            yield
        finally:
            with self.lock:
                self.active -= 1
                self.lock.notify_all()

    def limit(self, configured):
        with self.lock:
            return min(configured, self.current)

    def observe(self, seconds, *, blocked=False, configured=None):
        with self.lock:
            ceiling = self.maximum if configured is None else min(configured, self.maximum)
            if self.baseline is None and not blocked:
                self.baseline = seconds
            threshold = max(self.slow_after, 1.75 * (self.baseline or 0))
            if blocked or seconds > threshold:
                self.healthy = 0
                self.slow += 1
                if blocked or self.slow >= 2:
                    self.current = max(1, min(self.current, ceiling) - 1)
                    self.slow = 0
                return
            self.slow = 0
            self.baseline = seconds if self.baseline is None else 0.9 * self.baseline + 0.1 * seconds
            self.healthy += 1
            if self.healthy >= 8:
                self.current = min(self.maximum, self.current + 1)
                self.healthy = 0


def source_slots(db, batch_id):
    ready = db.execute("""SELECT m.account_id FROM pilot_batch_accounts m JOIN accounts a ON a.id=m.account_id
        WHERE m.batch_id=? AND a.state='ready' AND a.token_hash!='' ORDER BY m.position""", (batch_id,))
    slots = {}
    for (account,) in ready:
        count, = db.execute("""SELECT count(*) FROM (
            SELECT 1 FROM runs WHERE account_id=? AND state IN ('queued','running','quality','paused')
                AND json_extract(recipe,'$.batch_id')=?
            UNION ALL
            SELECT 1 FROM pilot_items WHERE batch_id=? AND assigned_account=? AND status IN ('approved','linking')
            LIMIT ?)""", (account, batch_id, batch_id, account, PREFETCH_PER_PROFILE)).fetchone()
        if count < PREFETCH_PER_PROFILE:
            slots[account] = PREFETCH_PER_PROFILE - count
    return slots


def source_candidates(db, batch_id, slots, in_flight):
    items = []
    now = time.time()
    exclusion = f" AND id NOT IN ({','.join('?' for _ in in_flight)})" if in_flight else ""
    for account, available in slots.items():
        if available > 0:
            items.extend(db.execute("""SELECT rowid AS position,* FROM pilot_items
                WHERE batch_id=? AND assigned_account=? AND run_id IS NULL
                  AND status IN ('pending','source_wait') AND source_retry_at<=?""" + exclusion +
                " ORDER BY rowid LIMIT ?", (batch_id, account, now, *in_flight, available)).fetchall())
    return sorted(items, key=lambda row: row["position"])


def prepare_cell_sources(pilot, batch_id, generation):
    """Commit a source to its independent jobs as soon as its own download finishes."""
    flights = {}
    keys = {}
    while (batch := pilot.current(batch_id, generation)):
        with pilot.store.lock:
            slots = source_slots(pilot.store.db, batch_id)
            for group in flights.values():
                for item in group:
                    account = item["assigned_account"]
                    if account in slots:
                        slots[account] -= 1
            in_flight = [item["id"] for group in flights.values() for item in group]
            candidates = source_candidates(pilot.store.db, batch_id, slots, in_flight)
        for item in candidates:
            key = item["reference_id"] or (item["member"], item["url"])
            future = keys.get(key)
            if future is None:
                if len(flights) >= pilot.source_limit.limit(4):
                    continue
                future = pilot.source_pool.submit(pilot.load_cell_source, item, batch)
                keys[key] = future
                flights[future] = []
            flights[future].append(item)
        if not flights:
            break
        finished, _ = wait(flights, return_when=FIRST_COMPLETED)
        with pilot.store.transaction() as db:
            if not pilot.current(batch_id, generation):
                return
            for future in finished:
                items = flights.pop(future)
                item = items[0]
                keys.pop(item["reference_id"] or (item["member"], item["url"]))
                reference, error = future.result()
                for item in items:
                    pilot.save_prepared_item(db, item, batch, reference, error)
        pilot.center.profile_wake.set()
    with pilot.store.transaction() as db:
        db.execute("""UPDATE pilot_batches SET status='started'
            WHERE id=? AND generation=? AND status='preparing'""", (batch_id, generation))
