import json
import sqlite3
import struct
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image

from meta_ai_center.archive import Archive
from meta_ai_center.native_recovery import reconcile
from meta_ai_center.store import Store
from test_background_edit_engine import advance_to_send, pilot


@pytest.fixture
def failed(pilot,tmp_path):
    store,engine,account,run,ref=pilot
    chat='https://www.meta.ai/prompt/example'
    send=advance_to_send(engine,account,ref)
    engine.acknowledge(account,send['id'],dict(outcome='ok',message_confirmed=True,response_complete=True,
                      target_message_id='abc',output_key='expected-webp',chat_url=chat))
    cmd=engine.poll(account)
    clicked=time.time()*1000
    engine.acknowledge(account,cmd['id'],{'outcome':'error','detail':'Sohbetteki İndir düğmesinin dosyası kesin olarak eşleştirilemedi.'})
    with store.transaction() as db:
        db.execute("CREATE TABLE IF NOT EXISTS pilot_batches (id TEXT, status TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS pilot_items (id TEXT,batch_id TEXT,sku TEXT,cell TEXT,run_id TEXT,reference_id TEXT,status TEXT)")
        db.execute("INSERT INTO pilot_batches VALUES('pilot','started')")
        db.execute("INSERT INTO pilot_items VALUES('A1','pilot','sku','U3',?,?,'submitted')",(run,ref))
    default=tmp_path/'profiles'/account/'Default'
    extension=default/'Local Extension Settings'/'fgmdflecjhjhcbncgcplajkoghdmelch'
    extension.mkdir(parents=True)
    value=json.dumps(dict(cmd,state='started',nativeEdit=dict(account=account,started=clicked,sha256='a'*64))).encode()
    size=len(value)
    length=bytearray()
    while size>127:
        length.append((size&127)|128);size>>=7
    length.append(size)
    raw=b'\0'*12+b'\x01\x13meta_center_command'+length+value
    (extension/'000001.log').write_bytes(struct.pack('<IHB',0,len(raw),1)+raw)
    output=tmp_path/'some-name (1).jpg'
    Image.new('RGB',(320,480),'blue').save(output)
    stamp=round(clicked*1000)+11644473600000000
    size=output.stat().st_size
    hist=sqlite3.connect(default/'History')
    with hist:
        hist.execute('CREATE TABLE downloads(id,start_time,end_time,state,danger_type,interrupt_reason,target_path,received_bytes,total_bytes,hash,referrer,tab_url,by_ext_id)')
        hist.execute('CREATE TABLE downloads_url_chains(id,url)')
        hist.execute('INSERT INTO downloads VALUES(5,?,?,1,0,0,?,?,?,?,?,?,?)',(stamp,stamp+1000,str(output),size,size,b'','',chat,''))
        hist.execute("INSERT INTO downloads_url_chains VALUES(5,'blob:https://www.meta.ai/3cfa6a03-d379-4608-b2c5-e0002c88af28')")
    yield store,engine.archive,run,cmd['id'],hist
    hist.close()


def test_native_reconcile_keeps_failed_command_and_only_once(failed,tmp_path):
    store,archive,run,original,hist=failed
    proof=reconcile(store,tmp_path,archive,'pilot',['U3'])
    assert proof[0]['sha256']!=proof[0]['preview_sha256'] and proof[0]['matched']
    initial=store.one("SELECT * FROM commands WHERE id=?",(original,))
    other=store.add_account('Eski hesap')
    with store.transaction() as db:
        db.execute("INSERT INTO commands(id,account_id,kind,payload,state,created,updated) VALUES('old-signup',?,'signup','{}','pending',1,1)",(other,))
    def apply():
        isolated=Store(tmp_path/'center.sqlite3',existing=True)
        try:
            receipt=reconcile(isolated,tmp_path,Archive(isolated,archive.root,[tmp_path]),'pilot',['U3'],apply=True)
            return bool(receipt[0]['receipt_command'])
        except ValueError:
            return False
        finally: isolated.close()
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _:apply(),range(2)))==[False,True]
    assert store.one("SELECT * FROM commands WHERE id=?",(original,))==initial
    assert store.one("SELECT state,generated FROM runs WHERE id=?",(run,))=={'state':'completed','generated':1}
    assert store.one("SELECT status FROM pilot_items WHERE id='A1'")['status']=='submitted'
    assert store.one("SELECT state FROM commands WHERE id='old-signup'")['state']=='pending'
    assert len(store.all("SELECT id FROM commands WHERE kind='send_edit'"))==1
    assert len(store.all("SELECT id FROM commands WHERE json_extract(result,'$.method')='chat_button_recovered'"))==1


@pytest.mark.parametrize('change',['other-chat','two-downloads','different-item','active','same-account-pending'])
def test_native_reconcile_rejects_moved_or_ambiguous_product(failed,tmp_path,change):
    store,archive,run,original,hist=failed
    if change=='other-chat':
        with hist: hist.execute("UPDATE downloads SET tab_url='https://www.meta.ai/chat/other'")
    if change=='two-downloads':
        with hist: hist.execute('INSERT INTO downloads SELECT * FROM downloads')
    if change=='different-item':
        with store.transaction() as db: db.execute("UPDATE runs SET recipe=json_set(recipe,'$.item_id','other') WHERE id=?",(run,))
    if change=='active':
        with store.transaction() as db:
            db.execute("INSERT INTO runs(id,account_id,recipe,state,phase,created,updated) SELECT 'active',account_id,recipe,'running',phase,created,updated FROM runs WHERE id=?",(run,))
    if change=='same-account-pending':
        with store.transaction() as db:
            db.execute("INSERT INTO commands(id,account_id,kind,payload,state,created,updated) SELECT 'active',account_id,'check_session','{}','pending',1,1 FROM runs WHERE id=?",(run,))
    with pytest.raises(ValueError): reconcile(store,tmp_path,archive,'pilot',['U3'],apply=True)
    assert store.one("SELECT state FROM runs WHERE id=?",(run,))['state']=='review'
    assert len(store.all("SELECT id FROM commands WHERE kind='save_edit'"))==1
