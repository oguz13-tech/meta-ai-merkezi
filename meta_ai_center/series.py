from __future__ import annotations

import json
import re

from .store import encode

MODE = 'same_chat'
CHAT = re.compile(r'https://(?:www\.)?meta\.ai/(?:prompt|chat)/([A-Za-z0-9_-]+)/?')
PROMPTS = ('prompt1', 'prompt2', 'prompt3', 'repeat')
BIND_STEPS = ('reference', 'prompt2', 'prompt3', 'repeat')


def chat_id(url):
    match = CHAT.fullmatch(str(url or ''))
    return match[1] if match else None


def enabled(recipe):
    return recipe.get('mode') == MODE


def compatible(run, recipe):
    return (recipe.get('mode') in (None, MODE)
            and not run['phase'].startswith('single_')
            and not any(key in recipe for key in ('single_sequence', 'legacy_cleanup_keys', 'single_in_batch')))


def turn_keys(value):
    if (not isinstance(value, list) or len(value) > 1000
            or any(not isinstance(key, str) or not key or len(key) > 6000 for key in value)):
        raise ValueError('Sohbet turunun görsel kaynakları doğrulanamadı.')
    return sorted(set(value))


def verify_turn(run, result):
    returned = chat_id(result.get('chat_url'))
    stored = chat_id(run['chat_url'])
    if not returned or (stored and stored != returned) or not result.get('target_message_id'):
        raise ValueError('Mesajın kayıtlı sohbete ait olduğu doğrulanamadı. Yeniden gönderilmedi.')
    keys = turn_keys(result.get('image_keys'))
    if result.get('generated_count') != len(keys):
        raise ValueError('Sohbet turunun yeni görsel sayısı doğrulanamadı.')
    return keys


def members(db, run_id, kind, keys):
    return {row['source_key'] for row in db.execute(
        """SELECT h.source_key FROM run_history_keys h JOIN json_each(?) k ON h.source_key=k.value
           WHERE h.run_id=? AND h.kind=?""", (encode(keys), run_id, kind))}


def valid_files(engine, run, keys):
    found = set()
    if engine.archive:
        for pos in range(0, len(keys), 180):
            subset = keys[pos:pos + 180]
            if engine.media_cleanup:
                owned = engine.store.all("""SELECT source_key FROM media WHERE account_id=? AND run_id=?
                    AND source_key IN (SELECT value FROM json_each(?))""", (run['account_id'],run['id'],encode(subset)))
                subset = [row['source_key'] for row in owned]
            found.update(engine.archive.sources(run['account_id'], subset, run['id']))
    return found


def command(engine, db, run, recipe, base):
    phase = run['phase']
    base = {**base, 'mode': MODE, 'reference_id': recipe['reference_id']}
    if phase == 'open':
        return 'open_chat', {**base, 'chat_url': ''}
    if phase == 'reference':
        return 'upload_reference', {**base, 'first_prompt': recipe['prompts'][0]}
    if phase in PROMPTS:
        index = PROMPTS.index(phase)
        return 'send_prompt', {**base, 'text': recipe['prompts'][index],
                               'produces_images': index >= 2, 'reference_required': index == 0,
                               'expected': recipe['batch_size'] if index >= 2 else 0}
    if phase == 'series_archive':
        return 'archive', {**base, 'full_scan': True, 'include_keys': recipe['series_archive_keys']}
    if phase == 'baseline':
        return 'archive', {**base, 'full_scan': True, 'baseline': True}
    if phase == 'archive' and chat_id(run['chat_url']):
        previous = db.execute("""SELECT payload,result FROM commands WHERE run_id=?
            AND kind IN ('send_prompt','observe_prompt') AND state='finished'
            AND json_extract(result,'$.message_confirmed')=1 ORDER BY created DESC,rowid DESC LIMIT 1""",
            (run['id'],)).fetchone()
        if previous:
            result = json.loads(previous['result'])
            payload = json.loads(previous['payload'])
            target = result.get('target_message_id')
            if target and chat_id(result.get('chat_url')) == chat_id(run['chat_url']):
                return 'observe_prompt', {**payload, **base, 'target_message_id': target,
                                          'already_counted': max(0, int(result.get('generated_count', 0)))}
        db.execute("UPDATE runs SET state='review',detail=? WHERE id=?",
                   ('Önceki tur güvenle bulunamadı. Yeni prompt gönderilmedi.', run['id']))
        return None
    if phase == 'final_archive':
        db.execute("UPDATE runs SET state='review',phase=?,detail=? WHERE id=?",
                   (recipe.get('manual_archive_return_phase', 'repeat'),
                    'Önceki yanıtı aynı sohbette doğrulayın. Yeni prompt gönderilmedi.', run['id']))
        return None
    raise ValueError('Kayıtlı seri üretim adımı geçersiz.')


def wait_for_archive(recipe, keys, next_phase):
    recipe['series_archive_keys'] = keys
    recipe['series_after_archive'] = next_phase


def finish_turn(engine, db, run, recipe, attempt, outcome, detail, now):
    keys = recipe['series_archive_keys']
    verified = valid_files(engine, run, keys)
    missing = sorted(set(keys) - verified)
    if missing and attempt < 3:
        payload = {'run_id': run['id'], 'chat_url': run['chat_url'], 'cycle': run['cycle'],
                   'mode': MODE, 'full_scan': True, 'include_keys': missing}
        retry = engine._command(db, run['account_id'], run['id'], 'archive', payload)
        db.execute('UPDATE commands SET attempts=?,available=? WHERE id=?',
                   (attempt + 1, now + 3 * 2 ** attempt, retry))
        return 'series_archive', 'running', (
            f'{len(keys)} yeni görselden {len(verified)} dosya doğrulandı. İndirme yeniden denenecek.'
            + (f' {detail}' if outcome != 'ok' and detail else ''))

    for kind, sources in (('series_seen', keys), ('series_missing', missing)):
        db.executemany('INSERT OR IGNORE INTO run_history_keys VALUES(?,?,?)',
                       ((run['id'], kind, key) for key in sources))
    db.executemany("DELETE FROM run_history_keys WHERE run_id=? AND kind='series_missing' AND source_key=?",
                   ((run['id'], key) for key in verified))
    if engine.media_cleanup:
        engine.media_cleanup.register_series(db,run,recipe,keys,verified)
    next_phase = recipe.pop('series_after_archive')
    recipe.pop('series_archive_keys')
    verified_count = len(verified)
    observed = len(keys)
    recovery = recipe.pop('series_retry_only', None)
    if next_phase == 'repeat' and not recovery:
        recipe['series_last_count'] = verified_count
        recipe['series_last_observed'] = observed
    summary = f"{recipe['batch_size']} istendi, {observed} yeni görsel oluştu, {verified_count} dosya doğrulandı."
    if missing:
        summary += f' {len(missing)} dosya indirme kontrolü için kaydedildi.'
    if outcome != 'ok' and detail:
        summary += ' ' + detail
    if recovery:
        return recovery['phase'], recovery['state'], summary
    quota_state = recipe.pop('series_quota_after_archive', False)
    if quota_state:
        return next_phase, 'review' if quota_state == 'review' else 'quota', summary
    if next_phase == 'repeat':
        phase, state, batch_detail = engine._finish_batch(db, run, recipe, summary if missing else '')
        return phase, state, batch_detail if missing else ' '.join(filter(None, (summary, batch_detail)))
    if next_phase == 'review':
        return recipe.pop('series_review_phase', 'repeat'), 'review', summary
    return next_phase, 'running', summary


def advance(engine, db, run, recipe, cmd, result, outcome, detail, now):
    phase, state, quota = run['phase'], run['state'], run['quota']
    generated = run['generated']
    chat_url = run['chat_url']
    payload = json.loads(cmd['payload'])
    kind = cmd['kind']
    returned_chat = str(result.get('chat_url', ''))
    send = kind in ('send_prompt', 'observe_prompt')
    if send and (outcome == 'ok' or result.get('message_confirmed')):
        if (not chat_id(returned_chat) or (chat_id(chat_url) and chat_id(chat_url) != chat_id(returned_chat))
                or not result.get('target_message_id')):
            return phase, 'review', int(outcome == 'quota') or quota, generated, chat_url, 'Mesajın kayıtlı sohbete ait olduğu doğrulanamadı. Yeniden gönderilmedi.'
        chat_url = returned_chat
        protected = result.get('protected_keys')
        if isinstance(protected,list):
            keys = set(recipe.get('protected_media_keys', []))
            keys.update(key for key in protected[:30] if isinstance(key,str) and 0 < len(key) <= 6000)
            recipe['protected_media_keys'] = sorted(keys)
    if phase == 'series_archive' and kind == 'archive':
        phase, state, detail = finish_turn(engine, db, run, recipe, cmd['attempts'], outcome, detail, now)
        return phase, state, quota, generated, chat_url, detail
    if outcome == 'quota':
        keys = turn_keys(result.get('image_keys', [])) if send else []
        keys = sorted(set(keys) - members(db, run['id'], 'series_seen', keys))
        recipe['quota_phase'] = phase
        recovery = send and not result.get('before_send') and not result.get('quota_reply_confirmed')
        state = 'review' if recovery else 'quota'
        if keys:
            wait_for_archive(recipe, keys, phase)
            recipe['series_quota_after_archive'] = state
            return 'series_archive', 'running', 1, generated + len(keys), chat_url, detail
        return phase, state, 1, generated, chat_url, detail
    if outcome != 'ok':
        if outcome == 'error' and kind == 'send_prompt' and result.get('before_send') is True and result.get('reference_missing') is True:
            return 'reference', 'running', quota, generated, chat_url, 'İlk mesaj gönderilmedi. Referans yeniden hazırlanıyor.'
        safe_retry = kind in ('archive', 'open_chat', 'upload_reference') or kind == 'send_prompt' and result.get('before_send') is True
        if outcome == 'error' and safe_retry and cmd['attempts'] < 3:
            retry = engine._command(db, run['account_id'], run['id'], kind, payload)
            db.execute('UPDATE commands SET attempts=?,available=? WHERE id=?',
                       (cmd['attempts'] + 1, now + 5 * 2 ** cmd['attempts'], retry))
            return phase, 'running', quota, generated, chat_url, 'Yeniden deneme bekliyor. ' + detail
        if outcome in ('session_required','challenge'):
            db.execute("UPDATE accounts SET state='session_required',detail=? WHERE id=?", (detail, run['account_id']))
        return phase, 'review', quota, generated, chat_url, detail
    if phase == 'baseline' and kind == 'archive':
        phase = 'reference' if chat_id(chat_url) else 'open'
    elif phase == 'open' and kind == 'open_chat':
        if result.get('empty_chat') is not True:
            return phase, 'review', quota, generated, chat_url, 'Yeni ve boş seri sohbeti doğrulanamadı.'
        phase = 'reference'
    elif phase == 'reference' and kind == 'upload_reference':
        if result.get('attached_sha256') != recipe['reference_id']:
            return phase, 'review', quota, generated, chat_url, 'Sohbetteki referans doğrulanamadı.'
        phase = 'prompt1'
    elif phase in (*PROMPTS, 'archive') and send:
        keys = verify_turn(run, result)
        keys = sorted(set(keys) - members(db, run['id'], 'series_seen', keys))
        generated += max(0, len(keys) - int(payload.get('already_counted', 0)))
        next_phase = {'prompt1': 'prompt2', 'prompt2': 'prompt3'}.get(phase, 'repeat')
        if keys or next_phase == 'repeat':
            wait_for_archive(recipe, keys, next_phase)
            phase = 'series_archive'
        else:
            phase = next_phase
    else:
        return phase, 'review', quota, generated, chat_url, 'Komut, kayıtlı seri adımıyla eşleşmedi.'
    return phase, state, quota, generated, chat_url, detail
