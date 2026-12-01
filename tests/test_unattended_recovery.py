import hashlib
import json

import pytest
from PIL import Image

from meta_ai_center import product_links, product_sources
from meta_ai_center.engine import Engine
from test_background_edit_engine import advance_to_send
from test_cell_product_pipeline import begin_cells
from test_product_pilot import pilot
from test_product_quality import photo


def test_restart_uses_committed_download_before_doing_quality(pilot, tmp_path, monkeypatch):
    mode, account, _, _, _, _, [item] = begin_cells(pilot, tmp_path, monkeypatch, ([1],))
    engine = mode.center.engine
    send = advance_to_send(engine, account, item['reference_id'])
    run = item['run_id']
    turn = {'outcome':'ok','message_confirmed':True,'response_complete':True,
            'chat_url':'https://www.meta.ai/prompt/restart','target_message_id':'restart_1_user',
            'output_key':'scontent.example.fbcdn.net/restart.png'}
    engine.acknowledge(account,send['id'],turn)
    save = engine.poll(account)
    file = tmp_path / 'verified.png'
    sha = photo(file, 'wheat')
    engine.archive.commit(account,'edit:'+run,file,sha,run,edit_command_id=save['id'])

    restarted = Engine(mode.store)
    restarted.archive = engine.archive
    restarted.resume()
    restarted.recover_downloads()
    assert mode.store.one('SELECT state,phase FROM runs WHERE id=?',(run,)) == {
        'state':'quality','phase':'edit_quality'}
    restarted.finish_cell_quality(restarted.next_cell_quality())
    assert mode.store.one("SELECT count(*) AS n FROM commands WHERE kind='send_edit'")['n'] == 1
    assert mode.store.one('SELECT sha256 FROM media WHERE run_id=?',(run,))['sha256'] == sha
    assert mode.store.one('SELECT verdict FROM pilot_quality_attempts WHERE run_id=?',(run,))['verdict'] == 'pass'


def test_interrupted_link_checks_provider_before_a_second_write(tmp_path, monkeypatch):
    path = tmp_path / 'asset.png'
    Image.new('RGB',(320,480),'blue').save(path)
    marker, calls = {}, []
    provider = product_sources.catalog_module('link_merkezi.providers')
    binding = product_sources.catalog_module('link_merkezi.image_binding_v1')
    monkeypatch.setattr(provider,'_provider_routes',lambda _:[{'provider':'imagekit','keys':['local-fixture']}])
    stored = {}

    def remember(attempt):
        marker.clear()
        marker.update(attempt)

    def upload(_path, _key, *, identity):
        assert marker['identity_sha'] == binding.identity_sha(identity)
        calls.append('write')
        name = identity['object_name']
        url = 'https://ik.imagekit.io/fixture/'+name
        stored['proof'] = (url, {'object_id':'fixture','response_name':name,'response_url':url,
            'requested_name':name,'identity_sha':binding.identity_sha(identity),'sha256':identity['final_sha']})
        raise OSError('Yükleme alındı, bağlantı koptu.')

    def lookup(name, _key, _identity, _path, _providers):
        assert name == 'imagekit'
        calls.append('read')
        return stored['proof']

    monkeypatch.setattr(provider,'upload_to_imagekit',upload)
    monkeypatch.setattr(product_links,'provider_record',lookup)
    item = dict(barcode='27',sku='X',sheet='Katalog',excel_row=2,slot=1,workbook_sha='book',
                reference_id='source',result_sha=hashlib.sha256(path.read_bytes()).hexdigest(),
                remember_upload=remember,upload_attempt={})
    with pytest.raises(product_links.LinkDeferred):
        product_sources.upload_result(item,path)
    assert marker['provider'] == 'imagekit'
    url, receipt = product_sources.upload_result({**item,'upload_attempt':dict(marker)},path)
    assert calls == ['write','read']
    assert url == stored['proof'][0] and json.loads(receipt)['identity']['row'] == 2
