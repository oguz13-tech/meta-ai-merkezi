import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

from meta_ai_center import preflight


ROOT = Path(__file__).resolve().parents[1]


def test_detects_stale_worker_against_the_compatible_package(tmp_path, monkeypatch):
    monkeypatch.setattr(preflight, 'quality_model', lambda: preflight.check_result('quality_model', 'Model', 'mod2', 'Hazır.'))
    monkeypatch.setattr(preflight, 'link_config', lambda: preflight.check_result('link_center', 'Link Merkezi', 'mod2', 'Hazır.'))
    check = preflight.Preflight(ROOT, tmp_path / 'data', {}.get, outputs=tmp_path / 'out', temporary=tmp_path / 'temp')
    results = {result['component']: result for result in check.check()}
    assert results['extension_package']['status'] == 'hazır'
    assert results['extension_runtime']['status'] == 'bekliyor'
    check.observe_extension('old', {})
    assert check.report()[-1]['status'] == 'eksik'
    check.observe_extension('old', {'bridge_protocol': preflight.CENTER_PROTOCOL,
                                    'manifest_version': check.package, 'worker_version': check.package})
    assert check.report()[-1]['status'] == 'hazır'
    bad_package = tmp_path / 'missing'
    assert preflight.extension_package(bad_package)[0]['status'] == 'eksik'
    check.setting = {'extension_path': str(bad_package)}.get
    results = {result['component']: result for result in check.check()}
    assert results['extension_package']['status'] == 'eksik'
    assert results['extension_runtime']['status'] == 'hazır'


def test_disk_and_folder_checks_have_remedies(tmp_path, monkeypatch):
    monkeypatch.setattr(preflight.shutil, 'disk_usage', lambda _: SimpleNamespace(free=1))
    check = preflight.disk_check([('archive_folder', 'Yerel arşiv klasörü', 'ortak', tmp_path / 'archive')])
    assert check['status'] == 'eksik' and check['remedy'] and 'Yerel arşiv klasörü' in check['detail']
    file_path = tmp_path / 'file'
    file_path.touch()
    check = preflight.folder_check('data_folder', 'Veri klasörü', 'ortak', file_path)
    assert check['status'] == 'eksik' and check['remedy'] and not file_path.is_dir()


def test_cloud_settings_error_does_not_disclose_credentials(monkeypatch):
    from meta_ai_center import product_sources

    def unavailable(_):
        raise RuntimeError('fixture-secret-that-must-never-be-shown')

    monkeypatch.setattr(product_sources, 'catalog_module', unavailable)
    check = preflight.link_config()
    assert check['status'] == 'eksik' and check['remedy']
    assert 'fixture-secret' not in str(check)


def test_mode_one_queues_a_normal_run_without_mode_two_dependencies(tmp_path):
    code = """
import importlib.abc
import sys
from pathlib import Path

class MissingModeTwo(importlib.abc.MetaPathFinder):
    def find_spec(self, fullname, path=None, target=None):
        if fullname.split('.')[0] in ('cv2', 'numpy', 'openpyxl'):
            raise ModuleNotFoundError(fullname)

sys.meta_path.insert(0, MissingModeTwo())
from meta_ai_center.server import make_server
from meta_ai_center.engine import check_files

center, server = make_server(Path.cwd(), Path(sys.argv[1]), port=0)
try:
    checks = {item['component']: item for item in center.preflight.check()}
    for dependency in ('excel_reader', 'quality_model'):
        assert checks[dependency]['status'] == 'eksik'
        assert checks[dependency]['scope'] == 'mod2'
        assert checks[dependency]['remedy']
    try:
        check_files('input.png', 'hash', 'output.png')
    except ValueError as error:
        assert 'Mod 2' in str(error)
    else:
        raise AssertionError('Missing quality runtime did not stop the quality check')
    account = center.store.add_account('Fixture')
    center.store.db.execute("UPDATE accounts SET state='ready',token_hash='fixture' WHERE id=?", (account,))
    center.store.set_setting('reference_fixture', {'path': 'fixture.png'})
    result = center.ui_action('/ui/start', {'account_ids': [account], 'production_mode': 'same_chat',
                              'recipe': {'prompts': ['a', 'b', 'c', 'd'], 'reference_id': 'fixture',
                                         'batch_size': 1, 'max_cycles': 1}})
    assert len(result['runs']) == 1
    assert center.store.one('SELECT COUNT(*) AS n FROM runs')['n'] == 1
finally:
    server.server_close()
    center.pilot.close()
    center.store.close()
"""
    check = subprocess.run([sys.executable, '-X', 'utf8', '-c', code, str(tmp_path)], cwd=ROOT,
                           timeout=30, capture_output=True, text=True, encoding='utf-8')
    assert check.returncode == 0, check.stderr
