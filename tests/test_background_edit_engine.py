import hashlib
import json
import time

import pytest
from PIL import Image

from meta_ai_center.archive import Archive
from meta_ai_center.engine import Engine
from meta_ai_center.store import Store


@pytest.fixture
def pilot(tmp_path):
    store = Store(tmp_path / 'center.sqlite3')
    engine = Engine(store)
    engine.archive = Archive(store, tmp_path / 'archive', [tmp_path])
    account = store.add_account('Pilot')
    store.pair(store.pairing(account))
    reference = tmp_path / 'source.png'
    Image.new('RGB', (160, 240), 'red').save(reference)
    sha = hashlib.sha256(reference.read_bytes()).hexdigest()
    store.set_setting('reference_' + sha, {'path': str(reference)})
    with store.transaction() as db:
        db.execute("UPDATE accounts SET state='ready' WHERE id=?", (account,))
        job = engine.enqueue_background(db, account, sha, 'Fon değiştir', 'A1', 'pilot')
        assert engine.enqueue_background(db, account, sha, 'Fon değiştir', 'A1', 'pilot') == job
    yield store, engine, account, job, sha
    store.close()


def advance_to_send(engine, account, sha):
    for kind, result in [('open_chat', {'empty_chat': True}), ('upload_reference', {'attached_sha256': sha})]:
        command = engine.poll(account)
        assert command['kind'] == kind
        engine.acknowledge(account, command['id'], {'outcome': 'ok', **result})
    send = engine.poll(account)
    assert send['kind'] == 'send_edit'
    return send


@pytest.mark.parametrize('output,passed', [('blue', True), ('red', False), ('missing', False),('tiny',False)])
def test_product_completes_only_with_its_new_verified_file(pilot, tmp_path, output, passed):
    store, engine, account, job, sha = pilot
    send = advance_to_send(engine, account, sha)
    turn = {'outcome': 'ok', 'message_confirmed': True, 'response_complete': True,
            'chat_url': 'https://www.meta.ai/chat/pilot', 'target_message_id': 'turn-1', 'output_key': 'specific-photo'}
    engine.acknowledge(account, send['id'], turn)
    save = engine.poll(account)
    assert save['kind'] == 'save_edit' and save['payload']['target_message_id'] == 'turn-1'
    result_sha = ''
    if output != 'missing':
        path = tmp_path / 'candidate.jpg'
        Image.new('RGB', (240,240) if output=='tiny' else (320,480), 'blue' if output=='tiny' else output).save(path)
        result_sha = hashlib.sha256(path.read_bytes()).hexdigest()
        if output=='tiny':
            with pytest.raises(ValueError,match='önizleme'):
                engine.archive.commit(account,'edit:'+job,path,result_sha,job,edit_command_id=save['id'])
        engine.archive.commit(account, 'edit:' + job, path, result_sha, job)
    result = {'outcome': 'ok', 'sha256': result_sha, 'output_key': 'specific-photo'}
    engine.acknowledge(account, save['id'], result)
    assert engine.acknowledge(account, save['id'], result)['replayed']
    row = store.one('SELECT * FROM runs WHERE id=?', (job,))
    assert row['state'] == ('completed' if passed else 'review')
    assert row['generated'] == int(passed)
    assert bool(json.loads(row['recipe']).get('result_path')) == passed
    assert engine.poll(account) is None


def incomplete_turn(**changes):
    return {'outcome':'uncertain','message_confirmed':True,'chat_url':'https://www.meta.ai/prompt/late',
            'target_message_id':'late_123_user',**changes}


@pytest.mark.parametrize('second', ['ok','uncertain','different','save_failed'])
def test_single_automatic_read_of_confirmed_late_image(pilot,second):
    store,engine,account,run,sha=pilot
    send=advance_to_send(engine,account,sha)
    result=incomplete_turn()
    engine.acknowledge(account,send['id'],result)
    assert engine.acknowledge(account,send['id'],result)['replayed']
    engine=Engine(store)
    observe=engine.poll(account)
    assert observe['kind']=='observe_edit'
    assert observe['payload']['chat_url']==result['chat_url']
    assert observe['payload']['target_message_id']==result['target_message_id']
    assert observe['payload']['text']==send['payload']['text']
    if second=='uncertain':
        observed=result
    else:
        observed={**result,'outcome':'ok','response_complete':True,'output_key':'new-image'}
        if second=='different':
            observed['target_message_id']='different'
    engine.acknowledge(account,observe['id'],observed)
    if second in ('ok','save_failed'):
        save=engine.poll(account)
        assert save['kind']=='save_edit' and save['payload']['output_key']=='new-image'
        if second=='save_failed':
            engine.acknowledge(account,save['id'],{'outcome':'error','detail':'İndirme başarısız.'})
            assert engine.poll(account) is None
    else:
        assert engine.poll(account) is None
        assert store.one('SELECT state FROM runs WHERE id=?',(run,))['state']=='review'
    counts=store.one("""SELECT SUM(kind='send_edit') AS sent,SUM(kind='observe_edit') AS observed FROM commands WHERE run_id=?""",(run,))
    assert counts=={'sent':1,'observed':1}


@pytest.mark.parametrize('changes',[
    {'provider_refusal':True},{'message_confirmed':False},{'target_message_id':''},{'target_message_id':'other_123_user'},
    {'outcome':'session_required'},{'outcome':'quota'},{'outcome':'challenge'},{'outcome':'error'},
    {'chat_url':'https://www.meta.ai/chat/late'},{'chat_url':'https://www.meta.ai.evil/prompt/late'},
    {'detail':'Meta AI görsel üretme isteğini reddetti.'},{'detail':'Kullanım sınırı doldu.'},{'generated_count':2},
    {'before_send':True},{'detail':'Bu isteği yerine getiremiyorum.'},{'detail':'Bunu oluşturamam.'},{'detail':'Bu resmi düzenleyemem.'}])
def test_auto_observe_excludes_ambiguous_refused_or_untrusted_replies(pilot,changes):
    store,engine,account,run,sha=pilot
    send=advance_to_send(engine,account,sha)
    engine.acknowledge(account,send['id'],incomplete_turn(**changes))
    assert engine.poll(account) is None
    assert store.one('SELECT state FROM runs WHERE id=?',(run,))['state']=='review'


@pytest.mark.parametrize('conflict',['prior_send','room','frozen_text','stored_chat','offline'])
def test_auto_observe_refuses_ownership_or_frozen_command_conflicts(pilot,conflict):
    store,engine,account,run,sha=pilot
    send=advance_to_send(engine,account,sha)
    with store.transaction() as db:
        if conflict=='prior_send':
            dup=engine._command(db,account,run,'send_edit',send['payload'])
            db.execute("UPDATE commands SET state='finished' WHERE id=?",(dup,))
        elif conflict=='room':
            other=store.add_account('Second')
            db.execute('INSERT INTO image_chats VALUES(?,?,?,?)',(other,'late','other-job',1))
        elif conflict=='frozen_text':
            db.execute('UPDATE commands SET payload=? WHERE id=?',(json.dumps({**send['payload'],'text':'farklı'}),send['id']))
        elif conflict=='stored_chat':
            db.execute("UPDATE runs SET chat_url='https://www.meta.ai/prompt/different' WHERE id=?",(run,))
        else:
            engine.recover_offline(timeout=-1)
    engine.acknowledge(account,send['id'],incomplete_turn())
    assert engine.poll(account) is None


@pytest.fixture
def submitted_item(pilot):
    from meta_ai_center.product_pilot import SCHEMA
    store,_,account,run,sha=pilot
    with store.transaction() as db:
        for statement in SCHEMA:
            db.execute(statement)
        db.execute("""INSERT INTO pilot_batches(id,filename,workbook_sha,created,prompt)
                      VALUES('pilot','test.xlsx','sha',0,'Fon değiştir')""")
        db.execute("""INSERT INTO pilot_items
                      (id,batch_id,sku,barcode,sheet,excel_row,slot,cell,url,member,status,run_id,assigned_account,reference_id)
                      VALUES('A1','pilot','sku','','Sayfa',1,1,'A1','','','submitted',?,?,?)""",(run,account,sha))
    return pilot


@pytest.mark.parametrize('observation',[
    {'observed_text_only':True,'reply_text':'Yanıt geldi.'},
    {'detail':'Tek bir yeni sohbet görseli doğrulanamadı. Yanıt: 1, görsel adayı: 1, okunabilir kaynak: 0.'}])
def test_review_receipt_identifies_only_terminal_observe_and_revalidates_on_replay(submitted_item,observation):
    store,engine,account,run,sha=submitted_item
    send=advance_to_send(engine,account,sha)
    result=incomplete_turn(**observation)
    assert 'review_chat' not in engine.acknowledge(account,send['id'],result)
    assert 'review_chat' not in engine.acknowledge(account,send['id'],result)
    observe=engine.poll(account)
    assert observe['kind']=='observe_edit'
    receipt={'run_id':run,'command_id':observe['id'],'chat_url':result['chat_url'],'target_message_id':result['target_message_id']}
    assert engine.acknowledge(account,observe['id'],result)['review_chat']==receipt
    assert engine.acknowledge(account,observe['id'],{'outcome':'ok'})=={'accepted':True,'replayed':True,'review_chat':receipt}
    assert 'review_chat' not in engine.acknowledge(account,send['id'],result)
    with store.transaction() as db:
        db.execute("UPDATE runs SET state='queued' WHERE id=?",(run,))
    assert 'review_chat' not in engine.acknowledge(account,observe['id'],result)


@pytest.mark.parametrize('reason',['','unconfirmed','target','other_chat_owner','different_item','active_send','uncertain_send','later_command'])
def test_provider_refusal_retires_only_current_owned_idle_product_conversation(submitted_item,reason):
    store,engine,account,run,sha=submitted_item
    send=advance_to_send(engine,account,sha)
    result=incomplete_turn(outcome='error',provider_refusal=True,response_complete=True)
    with store.transaction() as db:
        if reason=='unconfirmed':
            result['message_confirmed']=False
        elif reason=='target':
            result['target_message_id']='wrong_123_user'
        elif reason=='other_chat_owner':
            db.execute('INSERT INTO image_chats VALUES(?,?,?,1)',(account,'late','wrong-run'))
        elif reason=='different_item':
            db.execute("UPDATE pilot_items SET assigned_account='other' WHERE run_id=?",(run,))
        elif reason in ('active_send','uncertain_send','later_command'):
            later=engine._command(db,account,run if reason=='later_command' else None,'send_edit',{})
            db.execute("UPDATE commands SET state=? WHERE id=?",
                       ({'active_send':'dispatched','uncertain_send':'uncertain','later_command':'finished'}[reason],later))
    ack=engine.acknowledge(account,send['id'],result)
    assert store.one('SELECT state FROM runs WHERE id=?',(run,))['state']=='review'
    assert ('review_chat' in ack)==(not reason)
    assert ('review_chat' in engine.acknowledge(account,send['id'],result))==(not reason)


@pytest.mark.parametrize('changes',[
    {'observed_text_only':True,'reply_text':' '},{'target_message_id':'wrong_123_user','observed_text_only':True,'reply_text':'x'},
    {'detail':'Tek bir yeni sohbet görseli doğrulanamadı. Yanıt: 1, görsel adayı: 2, okunabilir kaynak: 0.'},{}])
def test_review_retains_unproven_or_ambiguous_replies(submitted_item,changes):
    store,engine,account,run,sha=submitted_item
    send=advance_to_send(engine,account,sha)
    engine.acknowledge(account,send['id'],incomplete_turn())
    observe=engine.poll(account)
    assert 'review_chat' not in engine.acknowledge(account,observe['id'],incomplete_turn(**changes))
    assert store.one('SELECT state FROM runs WHERE id=?',(run,))['state']=='review'


def test_pause_before_ack_keeps_automatic_observation_paused(pilot):
    store,engine,account,run,sha=pilot
    send=advance_to_send(engine,account,sha)
    engine.control(run,'pause')
    engine.acknowledge(account,send['id'],incomplete_turn())
    assert store.one('SELECT state,phase FROM runs WHERE id=?',(run,))=={'state':'paused','phase':'edit_observe'}
    assert engine.poll(account) is None
    engine.control(run,'resume')
    assert engine.poll(account)['kind']=='observe_edit'


def test_stale_or_ambiguous_send_is_never_replayed(pilot):
    store, engine, account, job, sha = pilot
    command = advance_to_send(engine, account, sha)
    engine.recover_offline(timeout=-1)
    assert store.one('SELECT state FROM runs WHERE id=?', (job,))['state'] == 'review'
    for action in ('reobserve', 'confirm_not_sent', 'restart_setup', 'resume', 'archive_only'):
        with pytest.raises(ValueError):
            engine.control(job, action)
    assert engine.poll(account) is None
    engine.acknowledge(account, command['id'], {'outcome':'ok', 'message_confirmed':True})
    assert engine.poll(account) is None
    assert len(store.all("SELECT id FROM commands WHERE kind='send_edit'")) == 1


def test_stale_extension_stops_before_upload(pilot):
    store, engine, account, job, _ = pilot
    cmd = engine.poll(account)
    engine.acknowledge(account, cmd['id'], {'outcome':'ok','chat_url':'https://www.meta.ai/'})
    assert store.one('SELECT state FROM runs WHERE id=?', (job,))['state'] == 'review'
    assert engine.poll(account) is None


def test_active_legacy_work_cannot_mix_with_pilot(pilot):
    store, engine, account, job, sha = pilot
    legacy = {'prompts': ['a','b','c','d'], 'reference_id': 'old', 'max_cycles': 1}
    with pytest.raises(ValueError):
        engine.start(legacy, [account])
    with store.transaction() as db:
        db.execute("UPDATE runs SET state='review' WHERE id=?", (job,))
    engine.start(legacy, [account])
    with store.transaction() as db, pytest.raises(ValueError):
        engine.enqueue_background(db, account, sha, 'Fon', 'A2', 'pilot')


def test_dormant_classic_run_is_preserved_and_cannot_displace_pilot(pilot):
    store, engine, account, old_pilot, sha = pilot
    classic = {'flow_id': 'classic', 'prompts': ['a','b','c','d'], 'reference_id': 'old', 'max_cycles': 1}
    with store.transaction() as db:
        db.execute("UPDATE runs SET state='completed' WHERE id=?", (old_pilot,))
    run = engine.start(classic, [account])[0]
    engine.control(run, 'pause')
    before = store.one('SELECT * FROM runs WHERE id=?', (run,))
    with store.transaction() as db:
        new_pilot = engine.enqueue_background(db, account, sha, 'Fon', 'A2', 'pilot')
    assert store.one('SELECT * FROM runs WHERE id=?', (run,)) == before
    for action in ('resume', 'archive_only'):
        with pytest.raises(ValueError):
            engine.control(run, action)
    with pytest.raises(ValueError):
        engine.start(classic, [account], continue_chat=True)
    assert store.one('SELECT * FROM runs WHERE id=?', (run,)) == before
    assert engine.poll(account)['payload']['run_id'] == new_pilot


@pytest.mark.parametrize('command_state', ['pending', 'dispatched'])
def test_paused_job_with_outstanding_command_still_owns_account(pilot, command_state):
    store, engine, account, old_pilot, sha = pilot
    with store.transaction() as db:
        db.execute("UPDATE runs SET state='completed' WHERE id=?", (old_pilot,))
    run = engine.start({'prompts':['a','b','c','d'], 'reference_id':'old'}, [account])[0]
    with store.transaction() as db:
        engine.control(run, 'pause')
        command = engine._command(db, account, run, 'send_prompt', {'text':'old'})
        db.execute('UPDATE commands SET state=? WHERE id=?', (command_state, command))
        with pytest.raises(ValueError):
            engine.enqueue_background(db, account, sha, 'Fon', 'A2', 'pilot')
        assert db.execute('SELECT state FROM commands WHERE id=?', (command,)).fetchone()[0] == command_state


def test_preparing_pilot_reserves_account_before_first_run(pilot):
    store, engine, account, old_pilot, _ = pilot
    with store.transaction() as db:
        db.execute("UPDATE runs SET state='completed' WHERE id=?", (old_pilot,))
    classic = {'flow_id':'classic', 'prompts':['a','b','c','d'], 'reference_id':'old'}
    run = engine.start(classic, [account])[0]
    engine.control(run, 'pause')
    with store.transaction() as db:
        db.execute('CREATE TABLE pilot_batches(id TEXT, account_id TEXT, status TEXT)')
        db.execute("INSERT INTO pilot_batches VALUES ('batch',?,'preparing')", (account,))
        engine.ensure_pilot_account_available(db, account, 'batch')
    with pytest.raises(ValueError):
        engine.start(classic, [account], continue_chat=True)
    with pytest.raises(ValueError):
        engine.control(run, 'resume')



@pytest.mark.parametrize('message,limited', [
    ('Şu an görsel üretimi için kotam dolu görünüyor.', True),
    ('Görsel oluşturma kotası şu an dolduğu için işleyemedim.', True),
    ('Görsel üretim kotası dolu değil. Lütfen fotoğraf yükleyin.', False),
    ('Korumalı karakter olduğu için görseli üretemiyorum.', False),
])
def test_legacy_edit_quota_holds_next_unsent_on_same_account(pilot, message, limited):
    store, engine, account, first, sha = pilot
    with store.transaction() as db:
        second = engine.enqueue_background(db, account, sha, 'Düzenle', 'A2', 'pilot')
    send = advance_to_send(engine, account, sha)
    reply = incomplete_turn(observed_text_only=True, reply_text=message, detail=message)
    engine.acknowledge(account, send['id'], reply)
    assert (store.one('SELECT state FROM accounts WHERE id=?',(account,))['state']=='quota') == limited
    assert store.one('SELECT generated FROM runs WHERE id=?',(first,))['generated']==0
    assert store.one('SELECT state FROM runs WHERE id=?',(second,))['state']=='queued'
    if limited:
        assert engine.poll(account) is None
        assert json.loads(store.one('SELECT result FROM commands WHERE id=?',(send['id'],))['result'])['outcome']=='quota'

def test_verified_download_does_not_clear_quota_without_provider_confirmation(pilot,tmp_path):
    from meta_ai_center import pilot_quota_resume as q
    store,engine,account,job,sha=pilot
    send=advance_to_send(engine,account,sha)
    with store.transaction() as db:
        q.record(store,db,account,'send_edit','quota',{},time.time())
    turn={'outcome':'ok','message_confirmed':True,'response_complete':True,
          'chat_url':'https://www.meta.ai/chat/recovery','target_message_id':'show-1','output_key':'recovered-image'}
    engine.acknowledge(account,send['id'],turn)
    assert store.one('SELECT state FROM accounts WHERE id=?',(account,))['state']=='quota'
    save=engine.poll(account)
    assert save['kind']=='save_edit'
    path=tmp_path/'new.jpg'
    Image.new('RGB',(320,480),'blue').save(path)
    digest=hashlib.sha256(path.read_bytes()).hexdigest()
    engine.archive.commit(account,'edit:'+job,path,digest,job,edit_command_id=save['id'])
    engine.acknowledge(account,save['id'],{'outcome':'ok','output_key':turn['output_key'],'sha256':digest})
    assert engine.archive.for_run(account,digest,job)
    assert store.one('SELECT state FROM runs WHERE id=?',(job,))['state']=='completed'
    assert store.one('SELECT state FROM accounts WHERE id=?',(account,))['state']=='quota'

    check_id=engine.queue_check(account)
    assert engine.poll(account)=={'id':check_id,'kind':'check_session','payload':{'quota_check':True}}
    engine.acknowledge(account,check_id,{'outcome':'ok','session_confirmed':True,'quota_status':'unknown'})
    assert store.one('SELECT state FROM accounts WHERE id=?',(account,))['state']=='quota'
    assert store.setting(q.PREFIX+account)['held']

    check_id=engine.queue_check(account)
    assert engine.poll(account)['id']==check_id
    engine.acknowledge(account,check_id,{'outcome':'ok','session_confirmed':True,'quota_status':'open'})
    assert store.one('SELECT state FROM accounts WHERE id=?',(account,))['state']=='ready'
    assert not store.setting(q.PREFIX+account)['held']
    assert store.one("SELECT count(*) AS n FROM commands WHERE kind='send_edit'")['n']==1
    assert not engine.poll(account)


@pytest.mark.parametrize('evidence',['sent','downloaded','claimed'])
def test_stale_product_queue_does_not_repeat(evidence,pilot):
    store,engine,account,job,sha=pilot
    with store.transaction() as db:
        if evidence=='sent':
            db.execute("INSERT INTO commands(id,account_id,run_id,kind,payload,state,created,updated) VALUES('sent',?,?,'send_edit','{}','uncertain',0,0)",(account,job))
        elif evidence=='downloaded':
            db.execute("INSERT INTO artifacts VALUES(?,'saved.jpg',1234,1200,1800,0,1)",('a'*64,))
            db.execute("INSERT INTO media VALUES(?,?,?,?,0)",(account,'edit:'+job,'a'*64,job))
        else:
            db.execute("INSERT INTO image_chats VALUES(?,?,?,1)",(account,'old-room',job))
    assert engine.poll(account) is None
    assert store.one('SELECT state FROM runs WHERE id=?',(job,))['state']=='review'
    assert not store.one("SELECT 1 FROM commands WHERE kind='open_chat' AND run_id=?",(job,))
