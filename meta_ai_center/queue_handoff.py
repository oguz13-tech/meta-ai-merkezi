"""Resume existing production in the order of the selected accounts."""
import json
import time

from . import pilot_quota_resume as capacity, series

PREFIX = "queue_handoff/"

UNSENT = """
SELECT i.id AS item_id,r.id AS run_id,i.assigned_account AS account_id
  FROM pilot_items i JOIN accounts a ON a.id=i.assigned_account
  LEFT JOIN runs r ON r.id=i.run_id AND r.account_id=i.assigned_account
 WHERE i.batch_id=? AND a.state IN ('quota','session_required')
   AND ((i.run_id IS NULL AND i.status IN ('pending','source_wait'))
        OR (i.status='submitted' AND r.state='queued' AND r.phase='open'
            AND r.chat_url='' AND r.generated=0 AND r.quota=0
            AND NOT EXISTS(SELECT 1 FROM commands WHERE run_id=r.id)
            AND NOT EXISTS(SELECT 1 FROM media WHERE run_id=r.id)
            AND NOT EXISTS(SELECT 1 FROM image_chats WHERE run_id=r.id)))
"""


class QueueHandoff:
    def __init__(self, center):
        self.center = center
        self.store = center.store
        self.engine = center.engine

    def snapshot(self):
        rows = self.store.all("SELECT value FROM settings WHERE key GLOB 'queue_handoff/*' ORDER BY key")
        return [status for row in rows if (status := json.loads(row["value"])).get("waiting")]

    def clear(self):
        self.store.set_setting("queue_handoff_stopped_at", time.time())
        with self.store.transaction() as db:
            db.execute("DELETE FROM settings WHERE key GLOB 'queue_handoff/*' OR key GLOB 'queue_source_ready/*'")

    @staticmethod
    def blocked_groups(db, stopped_at):
        groups = {}
        stopped = db.execute("""SELECT r.recipe,r.id,r.account_id FROM runs r
            WHERE r.quota=1 AND r.updated>? AND json_extract(r.recipe,'$.mode')='same_chat'
              AND (r.state IN ('quota','review') OR (r.phase='cleanup_media' AND r.state IN ('queued','running')))
            ORDER BY r.updated DESC,r.rowid DESC""", (stopped_at,))
        for row in stopped:
            recipe = json.loads(row["recipe"])
            groups.setdefault(("series", recipe.get("flow_id") or row["id"]), (recipe, row["id"], row["account_id"]))
        if not any(row[1] == "cell_jobs" for row in db.execute("PRAGMA table_info(pilot_batches)")):
            return groups
        for batch in db.execute("""SELECT b.id,b.filename FROM pilot_batches b
            WHERE b.cell_jobs=1 AND b.status IN ('started','preparing')
              AND EXISTS (SELECT 1 FROM pilot_batch_accounts m JOIN accounts a ON a.id=m.account_id
                          WHERE m.batch_id=b.id AND a.state IN ('quota','session_required'))"""):
            if db.execute(UNSENT + " LIMIT 1", (batch["id"],)).fetchone():
                groups[("cells", batch["id"])] = ({"flow_name": batch["filename"]}, None, None)
        return groups

    def assigned_series(self, db, recipe, account):
        for run in db.execute("""SELECT id,recipe,chat_url,state,phase FROM runs WHERE account_id=?
            AND chat_url!='' AND state!='cancelled' ORDER BY created DESC,rowid DESC""", (account,)):
            stored = json.loads(run["recipe"])
            if series.chat_id(run["chat_url"]) and series.compatible(run, stored) and self.engine.same_flow(stored, recipe):
                return run
        return None

    def account_order(self, db, mode, scope_id, recipe, source_account):
        if mode == "cells":
            return self.center.pilot.members(db, scope_id)
        if recipe.get("account_order"):
            return recipe["account_order"]
        # Existing runs predate the saved selection. Only previously bound accounts qualify.
        known = [r[0] for r in db.execute("SELECT id FROM accounts ORDER BY created,id")
                 if self.assigned_series(db, recipe, r[0])]
        return list(dict.fromkeys([source_account, *known]))

    def idle_or_same_batch(self, db, account, batch_id):
        try:
            self.engine.ensure_pilot_account_available(db, account, batch_id)
        except ValueError:
            return False
        return not db.execute("""SELECT 1 FROM runs WHERE account_id=? AND state IN ('running','queued')
            AND (? IS NULL OR json_extract(recipe,'$.batch_id') IS NOT ?) LIMIT 1""",
            (account, batch_id, batch_id)).fetchone()

    def move_cells(self, db, batch_id, dest):
        work = db.execute(UNSENT + " ORDER BY i.rowid", (batch_id,)).fetchall()
        if not work:
            return None
        now = time.time()
        db.execute("""INSERT OR IGNORE INTO pilot_batch_accounts(batch_id,account_id,position)
            SELECT ?,?,COALESCE(MAX(position)+1,0) FROM pilot_batch_accounts WHERE batch_id=?""",
            (batch_id, dest, batch_id))
        db.executemany("UPDATE runs SET account_id=?,updated=? WHERE id=?",
                       ((dest, now, row["run_id"]) for row in work if row["run_id"]))
        db.executemany("UPDATE pilot_items SET assigned_account=? WHERE id=?",
                       ((dest, row["item_id"]) for row in work))
        if any(row["run_id"] is None for row in work):
            self.store.set_setting("queue_source_ready/" + batch_id, True)
        self.store.event("queue_handoff", f"{len(work)} gönderilmemiş Excel işi devredildi.", dest)
        return work[0]["run_id"] or work[0]["item_id"]

    def continue_work(self, db, mode, scope_id, recipe, account, order, request):
        if mode == "cells":
            if self.idle_or_same_batch(db, account, scope_id):
                return self.move_cells(db, scope_id, account)
            return None
        bound = self.assigned_series(db, recipe, account)
        url = request.get("chat_url") if request.get("account") == account else None
        if bound and (not url or series.chat_id(url) == series.chat_id(bound["chat_url"])):
            if bound["state"] == "review" or bound["phase"] == "cleanup_media":
                return None
            if bound["state"] in ("queued", "running"):
                return bound["id"]
            url = None
        elif not url:
            return None
        if not self.idle_or_same_batch(db, account, None):
            return None
        current = {key: recipe[key] for key in ("flow_id","flow_name","reference_id","prompts","max_cycles","batch_size")
                   if key in recipe}
        current.update(mode=series.MODE, account_order=list(dict.fromkeys([*order, account])))
        if url:
            current.update(series_chat_url=url, series_existing_step=request.get("existing_step"))
        return self.engine.start(current, [account], continue_chat=True)[0]

    def refresh(self):
        if self.engine.stopping or self.engine.panel_wait:
            return
        now = time.time()
        with self.store.transaction() as db:
            capacity.expire_checks(self.engine, db, now)
            groups = self.blocked_groups(db, self.store.setting("queue_handoff_stopped_at", 0))
            statuses = db.execute("SELECT key,value FROM settings WHERE key GLOB 'queue_handoff/*'").fetchall()
            for (mode, scope_id), group in groups.items():
                self.advance(db, mode, scope_id, group, now)
            for row in statuses:
                mode, scope_id = row[0][len(PREFIX):].split("/", 1)
                if (mode, scope_id) not in groups:
                    old = json.loads(row[1])
                    if mode == "cells" and old.get("waiting"):
                        # The original account may have recovered before any jobs were moved.
                        self.store.set_setting("queue_source_ready/" + scope_id, True)
                    if old.get("waiting"):
                        self.store.set_setting(row[0], {**old, "waiting": False, "request": {}})
        for row in self.store.all("SELECT key FROM settings WHERE key GLOB 'queue_source_ready/*'"):
            batch_id = row["key"].split("/", 1)[1]
            self.center.pilot.resume_cell_preparation(batch_id)
            with self.store.transaction() as db:
                if not db.execute("""SELECT 1 FROM pilot_items WHERE batch_id=? AND run_id IS NULL
                        AND status IN ('pending','preparing','source_wait') LIMIT 1""", (batch_id,)).fetchone():
                    db.execute("DELETE FROM settings WHERE key=?", (row["key"],))

    def advance(self, db, mode, scope_id, group, now, *, request=None):
        recipe, source_run, source_account = group
        key = PREFIX + mode + "/" + scope_id
        saved = self.store.setting(key, {})
        if source_run and saved.get("handled_source") == source_run:
            return saved
        request = request or saved.get("request") or {}
        order = self.account_order(db, mode, scope_id, recipe, source_account)
        candidates = list(dict.fromkeys([*([request["account"]] if request else []), *order]))
        reasons = {}
        checks = {}
        for account_id in candidates:
            account = db.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
            if not account:
                continue
            info = capacity.status(db, account, now)
            bound = self.assigned_series(db, recipe, account_id) if mode == "series" else None
            manual_room = request.get("account") == account_id and request.get("chat_url")
            if not account["token_hash"]:
                reasons[account_id] = "Profil eklentiye bağlı değil."
            elif mode == "series" and not bound and not manual_room:
                reasons[account_id] = "Bu akış için kayıtlı sohbet yok."
            elif mode == "series" and bound and bound["state"] == "review" and not manual_room:
                reasons[account_id] = "Kayıtlı sohbetin önceki gönderimi kontrol bekliyor."
            elif mode == "series" and bound and bound["phase"] == "cleanup_media" and not manual_room:
                reasons[account_id] = "Bu hesabın bekleyen Medya temizliği var."
            elif info["session_fresh"] and info["quota_status"] == "available" and account["state"] == "ready":
                if manual_room and (not bound or series.chat_id(bound["chat_url"]) != series.chat_id(manual_room)):
                    command_id = request.get("chat_check")
                    check = db.execute("SELECT state,result FROM commands WHERE id=?", (command_id,)).fetchone()
                    if not check:
                        command_id = capacity.queue_check(self.engine, db, account_id, now, manual=True, chat_url=manual_room)
                        if command_id:
                            request["chat_check"] = command_id
                            checks[account_id] = command_id
                        reasons[account_id] = "Hesaba bağlanacak sohbet doğrulanıyor."
                        continue
                    if check["state"] in ("pending","dispatched"):
                        checks[account_id] = command_id
                        reasons[account_id] = "Hesaba bağlanacak sohbet doğrulanıyor."
                        continue
                    result = json.loads(check["result"] or "{}")
                    if result.get("chat_confirmed") is not True or series.chat_id(result.get("chat_url")) != series.chat_id(manual_room):
                        reasons[account_id] = "Sohbet bu profilde doğrulanamadı. Sohbet adresini kontrol edin."
                        continue
                try:
                    run = self.continue_work(db, mode, scope_id, recipe, account_id, order, request)
                except ValueError as error:
                    reasons[account_id] = str(error)
                    continue
                if run:
                    result = {"waiting": False, "handled_source": source_run, "run_id": run, "account_id": account_id}
                    self.store.set_setting(key, result)
                    return result
                reasons[account_id] = "Hesapta başka bir iş sürüyor."
            else:
                if info["quota_status"] == "blocked":
                    reasons[account_id] = "Meta görsel kotasının dolduğunu bildirdi."
                elif info["session_status"] == "required":
                    reasons[account_id] = "Meta oturumu gerekli."
                else:
                    reasons[account_id] = ("Görsel kotası bilinmiyor." if info["quota_status"] == "unknown"
                                           else "Meta oturumunun güncel durumu doğrulanmalı.")
                check = capacity.queue_check(self.engine, db, account_id, now)
                if check:
                    checks[account_id] = check
                    reasons[account_id] += " Hesap kontrolü sürüyor."
        latest = {"mode": mode, "id": scope_id, "title": recipe.get("flow_name", ""),
                  "source_run": source_run, "status": "account_wait", "waiting": True, "request": request,
                  "account_reasons": [{"id": account, "reason": reason} for account, reason in reasons.items()],
                  "checking_accounts": list(checks), "check": checks.get(request.get("account")),
                  "unbound_accounts": [a[0] for a in db.execute("SELECT id FROM accounts WHERE token_hash!='' ORDER BY created,id")
                                       if mode == "series" and not self.assigned_series(db, recipe, a[0])]}
        if latest != saved:
            self.store.set_setting(key, latest)
        return latest

    def resume(self, data):
        mode, scope_id = data.get("mode"), str(data.get("id", ""))
        if mode not in ("series", "cells") or not scope_id:
            raise ValueError("Bekleyen çalışma seçin.")
        account = str(data.get("account_id", ""))
        key = PREFIX + mode + "/" + scope_id
        with self.store.transaction() as db:
            if self.engine.stopping or self.engine.panel_wait:
                raise ValueError("Merkez kapalı veya duraklatılmış.")
            groups = self.blocked_groups(db, self.store.setting("queue_handoff_stopped_at", 0))
            group = groups.get((mode, scope_id))
            saved = self.store.setting(key, {})
            if not group or saved.get("handled_source") and saved["handled_source"] == group[1]:
                if saved.get("run_id"):
                    return {"run_id": saved["run_id"], "already_resumed": True}
                raise ValueError("Bu kuyrukta hesap bekleyen iş bulunamadı.")
            if not db.execute("SELECT 1 FROM accounts WHERE id=? AND token_hash!=''", (account,)).fetchone():
                raise ValueError("Bu hesabın tarayıcı profili merkeze bağlı olmalı.")
            request = {"account": account}
            if mode == "series":
                url, step = data.get("chat_url"), data.get("existing_step")
                if url and series.chat_id(url) and step in series.BIND_STEPS:
                    request.update(chat_url=url, existing_step=step)
                    previous = saved.get("request", {})
                    if all(previous.get(k) == value for k, value in request.items()) and previous.get("chat_check"):
                        command = db.execute("SELECT state FROM commands WHERE id=?", (previous["chat_check"],)).fetchone()
                        if command and command["state"] in ("pending","dispatched"):
                            request["chat_check"] = previous["chat_check"]
                elif not self.assigned_series(db, group[0], account):
                    raise ValueError("Hesaba ait kayıtlı Meta sohbet adresini ve sıradaki adımı seçin.")
            status = self.advance(db, mode, scope_id, group, time.time(), request=request)
            if status.get("run_id"):
                return {"run_id": status["run_id"]}
            reason = next((a["reason"] for a in status["account_reasons"] if a["id"] == account), "")
            return {"waiting": True, "session_check": bool(status.get("check")), "detail": reason}
