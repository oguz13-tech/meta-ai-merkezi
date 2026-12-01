import time
from pathlib import Path

import pytest

from meta_ai_center import pilot_quota_resume as capacity
from meta_ai_center.server import Center
from meta_ai_center.store import encode, uid


@pytest.fixture
def center(tmp_path):
    app = Center(Path(__file__).resolve().parents[1], tmp_path)
    app.pilot.setup()
    yield app
    app.store.close()


def account(app, label, state="ready"):
    key = app.store.add_account(label)
    app.store.pair(app.store.pairing(key))
    with app.store.transaction() as db:
        db.execute("UPDATE accounts SET state=? WHERE id=?", (state,key))
    return key


def receipt(app, account_id, kind, result, run_id=None):
    with app.store.transaction() as db:
        command = app.engine._command(db,account_id,run_id,kind,{})
        db.execute("UPDATE commands SET state='finished',result=? WHERE id=?", (encode(result),command))
    return command


def catalog(app, donor):
    with app.store.transaction() as db:
        db.execute("""INSERT INTO pilot_batches(id,filename,workbook_sha,created,status,account_id,prompt,scope_limit,cell_jobs)
                      VALUES('batch','Kaynak.xlsx','source',?,'started',?,'Aynı talimat',15000,1)""",(time.time(),donor))
        db.execute("INSERT INTO pilot_batch_accounts VALUES('batch',?,0)",(donor,))
        ids = []
        for number in range(4):
            run = uid()
            phase, state = [('edit_send','review'),('open','queued'),('open','queued'),('edit_save','completed')][number]
            recipe = {'batch_id':'batch','item_id':str(number),'mode':'background_edit','cell_jobs':1}
            db.execute("INSERT INTO runs(id,account_id,recipe,phase,state,created,updated) VALUES(?,?,?,?,?,?,?)",
                       (run,donor,encode(recipe),phase,state,time.time(),time.time()))
            db.execute("""INSERT INTO pilot_items(id,batch_id,sku,barcode,sheet,excel_row,slot,cell,url,member,status,
                run_id,assigned_account,link,receipt) VALUES(?,'batch','SKU','', 'Sayfa',2,?,?,'https://example.org/image','',?,?,?,?,?)""",
                (str(number),number+1,f'B{number+2}', 'linked' if number==3 else 'submitted',run,donor,
                 'https://example.org/done' if number==3 else '', 'receipt' if number==3 else ''))
            ids.append(run)
        db.execute("INSERT INTO pilot_quality_attempts VALUES('0',1,?,'fail','renk')",(ids[0],))
    receipt(app,donor,'send_edit',{'outcome':'quota'},ids[0])
    return ids


def test_wait_then_resume_same_batch_after_read_only_capacity_confirmation(center):
    donor=account(center,'Kotası dolu','quota')
    old=catalog(center,donor)
    unknown=account(center,'Oturum açık, kota belirsiz')
    receipt(center,unknown,'check_session',{'outcome':'ok','session_confirmed':True})
    center.handoff.refresh()
    state=center.state()
    waiting=state['queue_handoffs']
    assert len(waiting)==1 and waiting[0]['id']=='batch' and waiting[0]['status']=='account_wait'
    assert any(reason['id']==donor and 'dolduğunu' in reason['reason'] for reason in waiting[0]['account_reasons'])
    unknown_account=next(a for a in state['accounts'] if a['id']==unknown)
    assert unknown_account['session_status']=='open' and unknown_account['quota_status']=='unknown'
    assert all(center.store.one("SELECT account_id FROM runs WHERE id=?",(run,))['account_id']==donor for run in old)

    new=account(center,'Yeni hesap','session_required')
    request={'mode':'cells','id':'batch','account_id':new}
    for _ in range(2):
        requested=center.ui_action('/ui/queue-handoff',request)
        assert requested['waiting'] and requested['session_check']
    session=center.engine.poll(new)
    assert session['kind']=='check_session' and session['payload']=={'quota_check':True}
    center.engine.acknowledge(new,session['id'],{'outcome':'ok','session_confirmed':True,'quota_status':'unknown'})
    center.handoff.refresh()
    waiting=center.handoff.snapshot()
    assert len(waiting)==1 and any(reason['id']==new and 'bilinmiyor' in reason['reason']
                                  for reason in waiting[0]['account_reasons'])
    assert center.store.all("SELECT kind,run_id FROM commands WHERE account_id=?",(new,))==[
        {'kind':'check_session','run_id':None}]
    assert all(center.store.one("SELECT account_id FROM runs WHERE id=?",(run,))['account_id']==donor for run in old)

    due=center.store.setting(capacity.PREFIX+new)['next_check']
    with center.store.transaction() as db:
        group=center.handoff.blocked_groups(db,0)[('cells','batch')]
        center.handoff.advance(db,'cells','batch',group,due)
    check=center.engine.poll(new)
    assert check['kind']=='check_session' and check['id']!=session['id']
    center.engine.acknowledge(new,check['id'],{'outcome':'ok','session_confirmed':True,'quota_status':'open'})
    center.handoff.refresh()
    assert not center.handoff.snapshot()
    assert center.ui_action('/ui/queue-handoff',request)=={'run_id':old[1],'already_resumed':True}
    assert center.store.all("SELECT kind,run_id FROM commands WHERE account_id=?",(new,))==[
        {'kind':'check_session','run_id':None}]*2
    for run,owner in zip(old,(donor,new,new,donor)):
        assert center.store.one("SELECT account_id FROM runs WHERE id=?",(run,))['account_id']==owner

    assert center.store.one("SELECT link,receipt,run_id FROM pilot_items WHERE id='3'")=={
        'link':'https://example.org/done','receipt':'receipt','run_id':old[3]}
    assert center.store.one("SELECT reason FROM pilot_quality_attempts WHERE item_id='0'")=={'reason':'renk'}
    assert center.store.one("SELECT state FROM runs WHERE id=?",(old[0],))['state']=='review'


def test_series_only_continues_own_saved_chat_once(center):
    donor=account(center,'Kotası dolu','quota')
    unknown=account(center,'Sohbeti var ama kotası belirsiz')
    unbound=account(center,'Kotası doğrulandı ama bu akışta sohbeti yok')
    ready=account(center,'Kotası doğrulandı')
    reference='ref'
    recipe={'reference_id':reference,'prompts':['bir','iki','üç','20 adet daha'],'max_cycles':1,'batch_size':20}
    flow=center.store.save_flow('Cam tablo',recipe)
    recipe.update(mode='same_chat',flow_id=flow,flow_name='Cam tablo',quota_phase='repeat')
    runs={}
    with center.store.transaction() as db:
        for member,state,end in ((donor,'quota','donor'),(ready,'paused','ready'),(unknown,'paused','unknown')):
            run=uid()
            runs[member]=run
            db.execute("""INSERT INTO runs(id,account_id,state,phase,chat_url,cycle,quota,recipe,created,updated)
                VALUES(?,?,?,'repeat',?,5,?,?,?,?)""",(run,member,state,'https://www.meta.ai/prompt/'+end,
                   int(state=='quota'),encode(recipe),time.time(),time.time()))
    produced={'outcome':'ok','message_confirmed':True,'response_complete':True,'generated_count':5}
    receipt(center,ready,'send_prompt',produced,runs[ready])
    receipt(center,unbound,'send_prompt',produced)
    center.handoff.refresh()
    assert not center.handoff.snapshot()
    assert center.store.one("SELECT chat_url,state,cycle FROM runs WHERE id=?",(runs[ready],))=={
        'chat_url':'https://www.meta.ai/prompt/ready','state':'queued','cycle':5}
    assert center.store.one("SELECT state FROM runs WHERE id=?",(runs[unknown],))['state']=='paused'
    assert not center.store.one("SELECT 1 FROM runs WHERE account_id=?",(unbound,))
    with center.store.transaction() as db:
        db.execute("UPDATE runs SET state='completed' WHERE id=?",(runs[ready],))
    center.handoff.refresh()
    assert center.store.one("SELECT state FROM runs WHERE id=?",(runs[ready],))['state']=='completed'
