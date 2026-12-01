"""Reassign only untouched runs inside one explicitly selected bulk product batch."""
import time

from .store import encode


ELIGIBLE = """
SELECT i.id AS item_id,i.cell,i.assigned_account,r.id AS run_id
FROM pilot_batches b JOIN pilot_items i ON i.batch_id=b.id CROSS JOIN runs r ON r.id=i.run_id
WHERE b.id=:batch AND i.status='submitted' AND r.account_id=i.assigned_account
  AND r.state='queued' AND r.phase='open' AND r.generated=0 AND r.cycle=0
  AND r.quota=0 AND r.chat_url='' AND i.reference_id!=''
  AND json_extract(r.recipe,'$.mode')='background_edit'
  AND json_extract(r.recipe,'$.batch_id')=b.id AND json_extract(r.recipe,'$.item_id')=i.id
  AND json_extract(r.recipe,'$.reference_id')=i.reference_id
  AND json_extract(r.recipe,'$.prompt')=CASE WHEN i.prompt_override='' THEN b.prompt ELSE i.prompt_override END
  AND json_extract(r.recipe,'$.target_message_id') IS NULL AND json_extract(r.recipe,'$.output_key') IS NULL
  AND json_extract(r.recipe,'$.result_sha256') IS NULL AND json_extract(r.recipe,'$.setup_retries') IS NULL
  AND NOT EXISTS(SELECT 1 FROM commands c WHERE c.run_id=r.id)
  AND i.id NOT IN (SELECT json_extract(other.recipe,'$.item_id') FROM pilot_batch_accounts a
      JOIN runs other ON other.account_id=a.account_id
      WHERE a.batch_id=:batch AND json_extract(other.recipe,'$.mode')='background_edit'
      AND json_extract(other.recipe,'$.batch_id')=:batch AND json_extract(other.recipe,'$.item_id') IS NOT NULL
      GROUP BY json_extract(other.recipe,'$.item_id') HAVING COUNT(*)>1)
ORDER BY i.rowid
"""


def rebalance_unsent(pilot, batch_id):
    """Explicit panel action. Nothing here dispatches commands or resumes accounts."""
    engine = pilot.center.engine
    with pilot.store.transaction() as db:
        if pilot.closed or engine.stopping or engine.panel_wait:
            raise ValueError("Merkez duraklatılmış veya kapanıyor.")
        batch = db.execute("SELECT * FROM pilot_batches WHERE id=?", (batch_id,)).fetchone()
        if not batch or batch["scope_limit"] != 15000 or batch["status"] != "started":
            raise ValueError("Yalnız açık ve hazırlığı bitmiş toplu ürün listesi dengelenebilir.")
        members = pilot.members(db, batch_id)
        if len(members) < 2 or batch["account_id"] != members[0]:
            raise ValueError("Parti için önceden seçilmiş en az iki hesap gerekli.")

        for member in members:
            account = db.execute("SELECT state,token_hash FROM accounts WHERE id=?", (member,)).fetchone()
            if not account or account["state"] != "ready" or not account["token_hash"]:
                raise ValueError("Seçilen her hesabın oturumu açık ve durumu hazır olmalı.")
            # In an established batch, an unrelated dormant run does not own this account.
            # Other preparations, active runs and unresolved browser commands still do.
            if db.execute("""SELECT 1 WHERE
                  EXISTS(SELECT 1 FROM pilot_batch_accounts a JOIN pilot_batches b ON b.id=a.batch_id
                         WHERE a.account_id=:member AND b.status='preparing' AND b.id!=:batch)
                  OR EXISTS(SELECT 1 FROM runs r WHERE r.account_id=:member AND r.state IN ('queued','running')
                         AND (json_extract(r.recipe,'$.mode') IS NOT 'background_edit'
                              OR json_extract(r.recipe,'$.batch_id') IS NOT :batch
                              OR NOT EXISTS(SELECT 1 FROM pilot_items i WHERE i.batch_id=:batch AND i.run_id=r.id)))
                  OR EXISTS(SELECT 1 FROM commands c LEFT JOIN runs r ON r.id=c.run_id
                         WHERE c.account_id=:member AND c.state IN ('pending','dispatched')
                         AND (r.account_id IS NOT :member OR json_extract(r.recipe,'$.mode') IS NOT 'background_edit'
                              OR json_extract(r.recipe,'$.batch_id') IS NOT :batch
                              OR NOT EXISTS(SELECT 1 FROM pilot_items i WHERE i.batch_id=:batch AND i.run_id=r.id)))
                  """, {"member":member,"batch":batch_id}).fetchone():
                raise ValueError("Hesapta başka bir açık iş veya sonuçlanmamış komut var.")
            if db.execute("""SELECT 1 FROM runs r JOIN pilot_items i ON i.run_id=r.id
                      WHERE i.batch_id=? AND r.account_id=? AND
                      (r.state IN ('paused','quota','session_required','stopping') OR
                      (r.quota!=0 AND r.state IN ('queued','running'))) LIMIT 1""", (batch_id,member)).fetchone():
                raise ValueError("Hesapta duraklatılmış veya kısıtlanmış iş var.")

        before = dict.fromkeys(members, 0)
        for row in db.execute("""SELECT r.account_id,COUNT(*) FROM runs r JOIN pilot_items i ON i.run_id=r.id
                WHERE i.batch_id=? AND r.account_id=i.assigned_account AND r.state IN ('queued','running')
                GROUP BY r.account_id""", (batch_id,)):
            if row[0] in before:
                before[row[0]] = row[1]
        remaining = before.copy()
        candidates = {member: [] for member in members}
        for row in db.execute(ELIGIBLE, {"batch":batch_id}):
            if row["assigned_account"] in candidates:
                candidates[row["assigned_account"]].append(row)

        transfers = []
        while True:
            destination = min(members, key=remaining.get)
            donor = max((member for member in members if candidates[member]), key=remaining.get, default=None)
            if donor is None or remaining[donor] <= remaining[destination] + 1:
                break
            row = candidates[donor].pop()
            transfers.append((row,destination))
            remaining[donor] -= 1
            remaining[destination] += 1

        if transfers:
            now = time.time()
            item_changes = db.executemany("""UPDATE pilot_items SET assigned_account=?
                WHERE id=? AND run_id=? AND assigned_account=?""",
                ((dest,row["item_id"],row["run_id"],row["assigned_account"]) for row,dest in transfers))
            run_changes = db.executemany("UPDATE runs SET account_id=? WHERE id=? AND account_id=?",
                ((dest,row["run_id"],row["assigned_account"]) for row,dest in transfers))
            if item_changes.rowcount != len(transfers) or run_changes.rowcount != len(transfers):
                raise ValueError("Sahiplik kayıtları değişti; dengeleme işlemi durdu.")
            db.executemany("""INSERT INTO events(created,account_id,run_id,kind,message)
                            VALUES(?,?,?,'pilot_balance',?)""",
                ((now,dest,row["run_id"],encode({"batch_id":batch_id,"item_id":row["item_id"],"cell":row["cell"],
                    "from":row["assigned_account"],"to":dest})) for row,dest in transfers))
        return {"batch_id": batch_id, "moved": len(transfers), "before": before, "after": remaining}

