from __future__ import annotations

import hashlib
import json
import re
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


def uid() -> str:
    return uuid.uuid4().hex


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


CORE_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS flows(
    id TEXT PRIMARY KEY,name TEXT NOT NULL,recipe TEXT NOT NULL,
    created REAL NOT NULL,updated REAL NOT NULL);
CREATE TABLE IF NOT EXISTS accounts(
    id TEXT PRIMARY KEY,label TEXT NOT NULL,email TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'session_required',token_hash TEXT UNIQUE,
    pair_hash TEXT,pair_until REAL,seen REAL,profile TEXT NOT NULL DEFAULT '',
    detail TEXT NOT NULL DEFAULT '',created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS runs(
    id TEXT PRIMARY KEY,account_id TEXT NOT NULL REFERENCES accounts(id),
    recipe TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'queued',phase TEXT NOT NULL DEFAULT 'open',
    cycle INTEGER NOT NULL DEFAULT 0,generated INTEGER NOT NULL DEFAULT 0,
    detail TEXT NOT NULL DEFAULT '',chat_url TEXT NOT NULL DEFAULT '',
    quota INTEGER NOT NULL DEFAULT 0,created REAL NOT NULL,updated REAL NOT NULL);
CREATE INDEX IF NOT EXISTS runs_state ON runs(state,created);
CREATE INDEX IF NOT EXISTS runs_chat ON runs(account_id,chat_url);
CREATE INDEX IF NOT EXISTS runs_chat_global ON runs(chat_url);
CREATE TABLE IF NOT EXISTS image_chats(
    account_id TEXT NOT NULL,chat_id TEXT NOT NULL,run_id TEXT NOT NULL,
    image_sequence INTEGER NOT NULL,PRIMARY KEY(account_id,chat_id));
CREATE INDEX IF NOT EXISTS image_chats_global ON image_chats(chat_id);
CREATE INDEX IF NOT EXISTS image_chats_run ON image_chats(run_id);
CREATE TABLE IF NOT EXISTS run_history_keys(
    run_id TEXT NOT NULL REFERENCES runs(id),kind TEXT NOT NULL,source_key TEXT NOT NULL,
    PRIMARY KEY(run_id,kind,source_key));
CREATE TABLE IF NOT EXISTS single_outputs(
    run_id TEXT NOT NULL REFERENCES runs(id),account_id TEXT NOT NULL,sequence INTEGER NOT NULL,
    cycle INTEGER NOT NULL,chat_url TEXT NOT NULL,target_message_id TEXT NOT NULL,
    output_key TEXT NOT NULL,sha256 TEXT,PRIMARY KEY(run_id,sequence),UNIQUE(account_id,output_key));
CREATE INDEX IF NOT EXISTS single_outputs_batch ON single_outputs(run_id,cycle);
CREATE TABLE IF NOT EXISTS commands(
    id TEXT PRIMARY KEY,account_id TEXT NOT NULL REFERENCES accounts(id),run_id TEXT REFERENCES runs(id),
    kind TEXT NOT NULL,payload TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'pending',
    result TEXT,created REAL NOT NULL,updated REAL NOT NULL,attempts INTEGER NOT NULL DEFAULT 0,
    available REAL NOT NULL DEFAULT 0);
CREATE INDEX IF NOT EXISTS commands_account ON commands(account_id,state,created);
CREATE TABLE IF NOT EXISTS artifacts(
    sha256 TEXT PRIMARY KEY,path TEXT NOT NULL,bytes INTEGER NOT NULL,width INTEGER NOT NULL,
    height INTEGER NOT NULL,mtime INTEGER NOT NULL,verified REAL NOT NULL);
CREATE TABLE IF NOT EXISTS media(
    account_id TEXT NOT NULL REFERENCES accounts(id),source_key TEXT NOT NULL,
    sha256 TEXT NOT NULL REFERENCES artifacts(sha256),run_id TEXT,created REAL NOT NULL,
    PRIMARY KEY(account_id,source_key));
CREATE TABLE IF NOT EXISTS events(
    seq INTEGER PRIMARY KEY AUTOINCREMENT,created REAL NOT NULL,account_id TEXT,
    run_id TEXT,kind TEXT NOT NULL,message TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS commands_run ON commands(run_id,kind,state);
CREATE INDEX IF NOT EXISTS commands_account_recent ON commands(account_id,updated DESC);
CREATE INDEX IF NOT EXISTS media_run ON media(run_id);
CREATE INDEX IF NOT EXISTS media_content ON media(sha256,run_id);
CREATE INDEX IF NOT EXISTS runs_account_queue ON runs(account_id,state,created);
CREATE INDEX IF NOT EXISTS runs_pilot_owner ON runs(account_id,json_extract(recipe,'$.batch_id'),json_extract(recipe,'$.item_id')) WHERE json_extract(recipe,'$.mode')='background_edit';
CREATE INDEX IF NOT EXISTS runs_live_owner ON runs(account_id,state,(CASE WHEN json_extract(recipe,'$.mode')='background_edit' THEN json_extract(recipe,'$.batch_id') END));
CREATE INDEX IF NOT EXISTS runs_home_recent ON runs(created DESC) WHERE COALESCE(json_extract(recipe,'$.mode'),'') != 'background_edit';
CREATE INDEX IF NOT EXISTS runs_saved_chat ON runs(account_id,chat_url) WHERE chat_url!='';
CREATE INDEX IF NOT EXISTS runs_id_status ON runs(id,state);
CREATE TABLE IF NOT EXISTS mailboxes(
    account_id TEXT PRIMARY KEY REFERENCES accounts(id),provider TEXT NOT NULL,
    address TEXT NOT NULL,secret TEXT NOT NULL,created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS credentials(
    account_id TEXT PRIMARY KEY REFERENCES accounts(id),secret TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS enrollment(
    id TEXT PRIMARY KEY,target INTEGER NOT NULL,created_count INTEGER NOT NULL DEFAULT 0,
    state TEXT NOT NULL DEFAULT 'pending',detail TEXT NOT NULL DEFAULT '',created REAL NOT NULL);
CREATE TABLE IF NOT EXISTS enrollment_receipts(
    enrollment_id TEXT NOT NULL,account_id TEXT NOT NULL,command_id TEXT NOT NULL,
    verified_at REAL NOT NULL,PRIMARY KEY(enrollment_id,account_id));
"""


class Store:
    def __init__(self, path: Path, *, existing=False):
        if not existing: path.parent.mkdir(parents=True, exist_ok=True)
        self.path = path.resolve()
        self.lock = threading.RLock()
        self.db = sqlite3.connect(path.resolve().as_uri()+'?mode=rw' if existing else path, uri=existing,
                                  check_same_thread=False, isolation_level=None)
        self.db.row_factory = sqlite3.Row
        if existing:
            self.db.execute("PRAGMA foreign_keys=ON")
            return
        try:
            if self.schema_missing(CORE_SCHEMA):
                self.backup_before_schema()
                # Execute changes together. A partial migration must never be committed.
                self.db.executescript("BEGIN IMMEDIATE;\n" + CORE_SCHEMA + "\nCOMMIT;")
            self.db.execute("PRAGMA journal_mode=WAL")
            self.db.execute("PRAGMA synchronous=FULL")
            self.db.execute("PRAGMA foreign_keys=ON")
            self.db.execute("PRAGMA busy_timeout=5000")
        except BaseException:
            self.db.close()
            raise

    def schema_missing(self, *definitions):
        required = {name.lower() for sql in definitions for name in re.findall(
            r"CREATE\s+(?:TABLE|INDEX)\s+IF\s+NOT\s+EXISTS\s+(\w+)", sql, re.I)}
        available = {row["name"].lower() for row in self.all("SELECT name FROM sqlite_master")}
        return bool(required - available)

    def backup_before_schema(self):
        if self.db.in_transaction:
            raise RuntimeError("Veritabanı yedeği değişiklikten önce alınmalıdır.")
        tables = self.all("SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*'")
        for row in tables:
            name = row["name"].replace('"', '""')
            if self.one(f'SELECT 1 FROM "{name}" LIMIT 1'):
                break
        else:
            return None
        from .maintenance_backup import create_backup
        return create_backup(self.path, reason='before-schema')

    @contextmanager
    def transaction(self):
        with self.lock:
            nested = self.db.in_transaction
            savepoint = 'sp_' + uid()
            self.db.execute('SAVEPOINT ' + savepoint if nested else "BEGIN IMMEDIATE")
            try:
                yield self.db
                self.db.execute('RELEASE SAVEPOINT ' + savepoint if nested else "COMMIT")
            except BaseException:
                if nested:
                    self.db.execute('ROLLBACK TO SAVEPOINT ' + savepoint)
                    self.db.execute('RELEASE SAVEPOINT ' + savepoint)
                else:
                    self.db.execute("ROLLBACK")
                raise

    def all(self, sql, args=()):
        with self.lock:
            return [dict(x) for x in self.db.execute(sql, args).fetchall()]

    def one(self, sql, args=()):
        rows = self.all(sql, args)
        return rows[0] if rows else None

    def setting(self, key, default=None):
        row = self.one("SELECT value FROM settings WHERE key=?", (key,))
        return json.loads(row["value"]) if row else default

    def set_setting(self, key, value):
        with self.transaction() as db:
            db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, encode(value)))

    def event(self, kind, message, account_id=None, run_id=None):
        with self.transaction() as db:
            db.execute("INSERT INTO events(created,account_id,run_id,kind,message) VALUES(?,?,?,?,?)",
                       (time.time(), account_id, run_id, kind, message[:1500]))

    def flows(self):
        return [{**row, 'recipe': json.loads(row['recipe'])}
                for row in self.all('SELECT * FROM flows ORDER BY updated DESC,id')]

    def save_flow(self, name, recipe, flow_id=None):
        name = str(name or '').strip()
        if not name or len(name) > 100:
            raise ValueError('Akış adı girin (en fazla 100 karakter).')
        prompts = recipe.get('prompts', [])
        if not isinstance(prompts, list) or len(prompts) != 4 or not all(isinstance(p, str) for p in prompts):
            raise ValueError('Akış dört prompt alanı içermeli; hazırlık için boş bırakılabilir.')
        clean = {key: recipe.get(key) for key in ('reference_id', 'prompts', 'batch_size', 'max_cycles')}
        clean['batch_size'] = int(clean['batch_size'] or 20)
        clean['max_cycles'] = int(clean['max_cycles'] or 0)
        if not 1 <= clean['batch_size'] <= 100 or not 0 <= clean['max_cycles'] <= 10000:
            raise ValueError('Seri/adet sınırı geçersiz.')
        now = time.time()
        with self.transaction() as db:
            if flow_id:
                if not db.execute('SELECT id FROM flows WHERE id=?', (flow_id,)).fetchone():
                    raise ValueError('Kayıtlı akış bulunamadı.')
                db.execute('UPDATE flows SET name=?,recipe=?,updated=? WHERE id=?', (name, encode(clean), now, flow_id))
            else:
                flow_id = uid()
                db.execute('INSERT INTO flows VALUES(?,?,?,?,?)', (flow_id, name, encode(clean), now, now))
        return flow_id

    def add_account(self, label, email="", profile=""):
        label, email = str(label).strip(), str(email).strip()
        if not label or len(label) > 100 or len(email) > 254:
            raise ValueError("Geçerli bir hesap adı girin (en fazla 100 karakter).")
        account_id = uid()
        with self.transaction() as db:
            db.execute("INSERT INTO accounts(id,label,email,profile,created) VALUES(?,?,?,?,?)",
                       (account_id, label, email, str(profile), time.time()))
        return account_id

    def pairing(self, account_id, managed=False):
        code = secrets.token_urlsafe(15)
        with self.transaction() as db:
            if not db.execute("SELECT id FROM accounts WHERE id=?", (account_id,)).fetchone():
                raise ValueError("Hesap bulunamadı.")
            # Exactly one pairing slot, so a copied code cannot bind a second profile.
            db.execute("UPDATE accounts SET pair_hash=?,pair_until=? WHERE id=?",
                       (digest(code), time.time() + 600, account_id))
            db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', ('pair_scope_' + digest(code), encode(bool(managed))))
        return code

    def pair(self, code):
        token = secrets.token_urlsafe(32)
        with self.transaction() as db:
            row = db.execute("SELECT id,label FROM accounts WHERE pair_hash=? AND pair_until>?",
                             (digest(str(code)), time.time())).fetchone()
            if not row:
                raise ValueError("Eşleştirme kodu geçersiz veya süresi dolmuş.")
            if db.execute("SELECT id FROM commands WHERE account_id=? AND state='dispatched'", (row["id"],)).fetchone():
                raise ValueError("Etkin komut varken profil yeniden eşleştirilemez.")
            db.execute("UPDATE accounts SET token_hash=?,pair_hash=NULL,pair_until=NULL,seen=? WHERE id=?",
                       (digest(token), time.time(), row["id"]))
            scope = db.execute('SELECT value FROM settings WHERE key=?', ('pair_scope_' + digest(code),)).fetchone()
            managed = bool(scope and json.loads(scope['value']))
            db.execute('DELETE FROM settings WHERE key=?', ('pair_scope_' + digest(code),))
            db.execute('INSERT OR REPLACE INTO settings VALUES(?,?)', ('profile_managed_' + row['id'], encode(managed)))
        return {"token": token, "account_id": row["id"], "label": row["label"], 'managed': managed}

    def authenticated(self, token):
        if not token:
            return None
        return self.one("SELECT id,label,email,state FROM accounts WHERE token_hash=?", (digest(token),))

    def close(self):
        with self.lock:
            self.db.close()
