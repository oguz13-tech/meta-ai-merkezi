from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from meta_ai_center import profiles


def test_owned_download_directory_preserves_other_preferences(tmp_path):
    profile = tmp_path / 'profile'
    prefs = profile / 'Default' / 'Preferences'
    prefs.parent.mkdir(parents=True)
    prefs.write_text(json.dumps({'browser': {'check_default_browser': False}, 'download': {'directory_upgrade': True}}))
    root = tmp_path / 'D-downloads'
    profiles.configure_download_directory(profile, root)
    saved = json.loads(prefs.read_text())
    assert saved['download']['default_directory'] == str(root.resolve())
    assert saved['download']['prompt_for_download'] is False
    assert saved['download']['directory_upgrade'] is True
    assert saved['browser'] == {'check_default_browser': False}


def fixture_paths(tmp_path, monkeypatch):
    data = tmp_path / 'app-data'
    extension = tmp_path / 'extension'
    extension.mkdir()
    (extension / 'manifest.json').write_text('{}', encoding='utf-8')
    monkeypatch.setattr(profiles, 'chromium_executable', lambda: tmp_path / 'chrome.exe')
    return data, extension, 'a' * 32


@pytest.mark.parametrize('identifier', ['../../outside', 'C:\\outside', '.', 'A' * 32, 'short'])
def test_only_app_account_identifiers_can_select_a_profile(tmp_path, identifier):
    with pytest.raises(ValueError, match='kimliği'):
        profiles.owned_profile(tmp_path / 'data', identifier)
    assert not (tmp_path / 'data').exists()


def test_prepare_precedes_launch_and_is_not_repeated(tmp_path, monkeypatch):
    data, extension, account = fixture_paths(tmp_path, monkeypatch)
    prepared, launched = [], []
    def prepare(profile, executable):
        prepared.append(profile)
        (profile / 'Default').mkdir(exist_ok=True)
        (profile / 'Default/Secure Preferences').write_text(json.dumps({'extensions': {'ui': {'developer_mode': True}}}), encoding='utf-8')
    def launch(args, **kwargs):
        profile = prepared[0]
        assert profiles._developer_mode(profile)
        assert json.loads((profile / 'meta-ai-profile.json').read_text())['account_id'] == account
        launched.append(args)
        return SimpleNamespace(pid=1234)
    monkeypatch.setattr(profiles, '_configure_developer_mode', prepare)
    monkeypatch.setattr(profiles.subprocess, 'Popen', launch)
    first = profiles.launch_profile(data, extension, account, 'http://127.0.0.1:8766/connect#fixture')
    second = profiles.launch_profile(data, extension, account, 'http://127.0.0.1:8766/connect#fixture')
    assert first == second == str((data / 'profiles' / account).resolve())
    assert len(prepared) == 1 and len(launched) == 2
    assert json.loads((prepared[0] / 'meta-ai-profile.json').read_text())['method'] == 'chrome_profile_configuration_api'


def test_failed_permission_preparation_never_launches_registration(tmp_path, monkeypatch):
    data, extension, account = fixture_paths(tmp_path, monkeypatch)
    monkeypatch.setattr(profiles, '_configure_developer_mode', lambda *args: None)
    monkeypatch.setattr(profiles.subprocess, 'Popen', lambda *args, **kwargs: pytest.fail('Registration launched without permission'))
    with pytest.raises(ValueError, match='kaydetmedi'):
        profiles.launch_profile(data, extension, account, 'https://www.meta.ai/')
    assert not (data / 'profiles' / account / 'meta-ai-profile.json').exists()


def test_another_owner_or_corrupt_preferences_are_preserved(tmp_path, monkeypatch):
    data, extension, account = fixture_paths(tmp_path, monkeypatch)
    profile = profiles.owned_profile(data, account)
    metadata = profile / 'meta-ai-profile.json'
    metadata.write_text(json.dumps({'account_id': 'b' * 32}), encoding='utf-8')
    monkeypatch.setattr(profiles, '_configure_developer_mode', lambda *args: pytest.fail('Foreign profile altered'))
    with pytest.raises(ValueError, match='sahiplik'):
        profiles.launch_profile(data, extension, account, 'https://www.meta.ai/')
    assert json.loads(metadata.read_text())['account_id'] == 'b' * 32
    metadata.write_text(json.dumps({'account_id': account}), encoding='utf-8')
    (profile / 'Default').mkdir()
    prefs = profile / 'Default/Secure Preferences'
    prefs.write_text('{broken', encoding='utf-8')
    with pytest.raises(ValueError, match='korunuyor'):
        profiles.launch_profile(data, extension, account, 'https://www.meta.ai/')
    assert prefs.read_text() == '{broken'
