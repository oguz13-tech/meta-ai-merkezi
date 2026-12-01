import json
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from meta_ai_center.engine import Engine
from meta_ai_center.pilot_balance import rebalance_unsent
from meta_ai_center.product_pilot import ProductPilot
from meta_ai_center.store import Store, encode


@pytest.fixture
def pilot(tmp_path):
    store = Store(tmp_path / "center.sqlite3")
    obj = ProductPilot(SimpleNamespace(store=store, data=tmp_path, engine=Engine(store)))
    obj.setup()
    with store.transaction() as db:
        for name in ("A", "B", "other"):
            db.execute("INSERT INTO accounts(id,label,state,token_hash,created) VALUES(?,?,'ready',?,0)",
                       (name, name, "token-" + name))
        db.execute("""INSERT INTO pilot_batches(id,filename,workbook_sha,created,status,account_id,prompt,scope_limit)
                      VALUES('batch','source.xlsx','source',0,'started','A','ortak',15000)""")
        db.executemany("INSERT INTO pilot_batch_accounts VALUES('batch',?,?)", [("A", 0), ("B", 1)])
    yield obj
    store.close()


def add_items(pilot, size):
    with pilot.store.transaction() as db:
        for n in range(size):
            item, run, ref = f"i{n}", f"r{n}", f"{n+1:064x}"
            override = f"Özel talimat {n}" if n % 2 else ""
            recipe = dict(mode="background_edit", reference_id=ref, item_id=item, batch_id="batch",
                          prompt=override or "ortak", flow_name="Ürün Arka Planı_batch")
            db.execute("INSERT INTO runs(id,account_id,recipe,created,updated) VALUES(?,'A',?,?,?)",
                       (run, encode(recipe), n, n))
            db.execute("""INSERT INTO pilot_items(id,batch_id,sku,barcode,sheet,excel_row,slot,cell,url,member,
                    status,reference_id,run_id,prompt_override,assigned_account)
                    VALUES(?,'batch',?,'','Ürünler',?,1,?,'','image.jpg','submitted',?,?,?,'A')""",
                       (item, f"sku{n}", n+2, f"U{n+2}", ref, run, override))


def test_bulk_15000_identity_audit_and_idempotency(pilot):
    add_items(pilot, 15000)
    get = lambda: pilot.store.all("""SELECT r.id,r.recipe,r.created,r.updated,i.id AS item_id,i.sku,i.cell,
                         i.prompt_override,i.reference_id,i.run_id FROM pilot_items i JOIN runs r ON r.id=i.run_id
                         ORDER BY i.id""")
    identity = get()
    report = rebalance_unsent(pilot, "batch")
    assert report == {"batch_id":"batch","moved":7500,"before":{"A":15000,"B":0},"after":{"A":7500,"B":7500}}
    assert get() == identity
    assert not pilot.store.one("SELECT 1 FROM pilot_items i JOIN runs r ON r.id=i.run_id WHERE i.assigned_account!=r.account_id")
    logs = pilot.store.all("SELECT account_id,run_id,message FROM events WHERE kind='pilot_balance'")
    assert len(logs) == 7500 and len({r["run_id"] for r in logs}) == 7500
    assert all(json.loads(r["message"])["from"] == "A" and json.loads(r["message"])["to"] == r["account_id"] == "B" for r in logs)
    assert rebalance_unsent(pilot,"batch")["moved"] == 0
    assert not pilot.store.one("SELECT 1 FROM commands")


def test_excludes_existing_commands_any_state_wrong_sku_and_incomplete_runs(pilot):
    add_items(pilot, 15)
    with pilot.store.transaction() as db:
        for n, state in enumerate(("pending","dispatched","finished","cancelled")):
            db.execute("""INSERT INTO commands(id,account_id,run_id,kind,payload,state,created,updated)
                          VALUES(?,'A',?,'open_chat','{}',?,0,0)""", (f"c{n}",f"r{n}",state))
        db.execute("UPDATE runs SET generated=1 WHERE id='r4'")
        db.execute("UPDATE runs SET phase='reference' WHERE id='r5'")
        db.execute("UPDATE runs SET chat_url='https://www.meta.ai/prompt/old' WHERE id='r6'")
        db.execute("UPDATE runs SET recipe=json_set(recipe,'$.item_id','other-item') WHERE id='r7'")
        db.execute("UPDATE runs SET recipe=json_set(recipe,'$.reference_id','other-source') WHERE id='r8'")
        db.execute("UPDATE runs SET recipe=json_set(recipe,'$.prompt','different') WHERE id='r9'")
        db.execute("UPDATE runs SET state='running' WHERE id='r10'")
        db.execute("UPDATE pilot_items SET assigned_account='other' WHERE id='i11'")
        db.execute("""INSERT INTO runs(id,account_id,recipe,state,created,updated)
                      SELECT 'duplicate','B',recipe,'review',0,0 FROM runs WHERE id='r12'""")
    assert rebalance_unsent(pilot,"batch")["moved"] == 2
    assert {r["id"] for r in pilot.store.all("SELECT id FROM runs WHERE account_id='B' AND state='queued'")} == {"r13","r14"}


@pytest.mark.parametrize("change", [
    "UPDATE accounts SET state='quota' WHERE id='A'",
    "UPDATE accounts SET state='session_required' WHERE id='B'",
    "UPDATE accounts SET token_hash=NULL WHERE id='B'",
    "UPDATE runs SET state='paused' WHERE id='r0'",
    "UPDATE runs SET quota=1 WHERE id='r0'",
    "UPDATE pilot_batches SET scope_limit=20",
    "UPDATE pilot_batches SET status='preparing'",
    "UPDATE pilot_batches SET status='paused'",
    "UPDATE runs SET recipe=json_set(recipe,'$.batch_id','another-batch') WHERE id='r0'",
    "INSERT INTO runs(id,account_id,recipe,state,created,updated) VALUES ('classic','B','{}','running',0,0)",
    "INSERT INTO commands(id,account_id,kind,payload,state,created,updated) VALUES('other-cmd','B','signup','{}','pending',0,0)",
    "DELETE FROM pilot_batch_accounts WHERE account_id='B'",
])
def test_blocked_accounts_closed_batches_and_other_work(pilot, change):
    add_items(pilot, 4)
    with pilot.store.transaction() as db:
        db.execute(change)
    with pytest.raises(ValueError):
        rebalance_unsent(pilot, "batch")
    assert not pilot.store.one("SELECT 1 FROM events WHERE kind='pilot_balance'")
    assert all(r["assigned_account"] == "A" for r in pilot.store.all("SELECT assigned_account FROM pilot_items"))


def test_shutdown_and_atomic_rollback(pilot):
    add_items(pilot, 4)
    pilot.center.engine.stopping = True
    with pytest.raises(ValueError):
        rebalance_unsent(pilot,"batch")
    pilot.center.engine.stopping = False
    with pilot.store.transaction() as db:
        db.execute("""CREATE TRIGGER fail_audit BEFORE INSERT ON events BEGIN SELECT RAISE(ABORT,'test'); END""")
    with pytest.raises(sqlite3.IntegrityError):
        rebalance_unsent(pilot,"batch")
    assert not pilot.store.one("SELECT 1 FROM pilot_items WHERE assigned_account!='A'")
    assert not pilot.store.one("SELECT 1 FROM runs WHERE account_id!='A'")


def test_unrelated_paused_work_keeps_its_owner_and_reservations(pilot):
    add_items(pilot, 4)
    with pilot.store.transaction() as db:
        db.execute("""INSERT INTO runs(id,account_id,recipe,state,created,updated)
               VALUES('dormant','B','{"mode":"background_edit","batch_id":"old"}','paused',0,0)""")
    assert rebalance_unsent(pilot,"batch")["moved"] == 2
    assert pilot.store.one("SELECT state,account_id FROM runs WHERE id='dormant'") == {"state":"paused","account_id":"B"}
    with pilot.store.transaction() as db:
        db.execute("""INSERT INTO commands(id,account_id,run_id,kind,payload,created,updated)
                      VALUES('uncertain-old','B','dormant','send_edit','{}',0,0)""")
    with pytest.raises(ValueError):
        rebalance_unsent(pilot,"batch")


def test_concurrent_clicks_only_move_once(pilot,tmp_path):
    add_items(pilot, 10)
    other = Store(tmp_path / "center.sqlite3", existing=True)
    other_pilot = ProductPilot(SimpleNamespace(store=other,data=tmp_path,engine=Engine(other)))
    gate = threading.Barrier(2)
    def click(instance):
        gate.wait(timeout=4)
        return rebalance_unsent(instance,"batch")["moved"]
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            assert sorted(pool.map(click,[other_pilot,pilot])) == [0,5]
    finally:
        other.close()



def test_held_account_only_checks_capacity_after_provider_wait(pilot):
    from meta_ai_center import pilot_quota_resume as q
    add_items(pilot, 5)
    store, engine = pilot.store, pilot.center.engine
    due = time.time()
    with store.transaction() as db:
        db.execute("UPDATE runs SET state='completed' WHERE id='r0'")
        db.execute("UPDATE runs SET state='review' WHERE id='r1'")
        q.record(store,db,'A','send_edit','quota',{'detail':'2 gün sonra tekrar deneyin'},due-2*86400)
    assert store.setting(q.PREFIX+'A')['hold_until'] == due
    q.start_due(engine,due-1)
    assert engine.poll('A') is None
    q.start_due(engine,due)
    q.start_due(engine,due+1)
    check=engine.poll('A')
    assert check['kind']=='check_session' and check['payload']=={'quota_check':True}
    engine.acknowledge('A',check['id'],{'outcome':'ok','session_confirmed':True,'quota_status':'unknown'})
    info=store.setting(q.PREFIX+'A')
    assert info['held'] and info['quota']=='unknown' and info['session']=='open'
    assert info['next_check']>due+1
    q.start_due(engine,due+1)
    assert engine.poll('A') is None
    assert store.all("SELECT kind,run_id FROM commands")==[{'kind':'check_session','run_id':None}]
    assert [r['state'] for r in store.all("SELECT state FROM runs ORDER BY created")]==[
        'completed','review','queued','queued','queued']
    assert not engine.poll('B')


@pytest.mark.parametrize('prior', ['chat','archive'])
def test_prior_row_remains_protected_after_passive_quota_recheck(pilot,prior):
    from meta_ai_center import pilot_quota_resume as q
    add_items(pilot, 3)
    store,engine = pilot.store,pilot.center.engine
    now=time.time()
    with store.transaction() as db:
        if prior=='chat':
            db.execute("INSERT INTO image_chats VALUES('A','old-room','r0',1)")
        else:
            db.execute("INSERT INTO artifacts VALUES('saved','saved.png',1,320,480,0,0)")
            db.execute("INSERT INTO media VALUES('A','source','saved','r0',0)")
        q.record(store,db,'A','send_edit','quota',{},now-q.RECHECK_DELAYS[0])
    assert engine.poll('A') is None
    q.start_due(engine,now)
    check=engine.poll('A')
    assert check['kind']=='check_session' and check['payload']=={'quota_check':True}
    assert not store.one("SELECT 1 FROM runs WHERE state='running'")
    engine.acknowledge('A',check['id'],{'outcome':'ok','session_confirmed':True,'quota_status':'open'})
    assert engine.poll('A') is None
    assert store.one("SELECT state FROM runs WHERE id='r0'")['state']=='review'
    assert not store.one("SELECT 1 FROM commands WHERE run_id='r0'")
    next_job=engine.poll('A')
    assert next_job['kind']=='open_chat' and next_job['payload']['run_id']=='r1'
