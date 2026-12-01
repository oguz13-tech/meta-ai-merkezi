"""Persist account session and quota evidence. Rechecks only read Meta's UI."""
import json
import math
import re
import time
import unicodedata

PREFIX = 'account_check/'
SESSION_FRESHNESS = 5 * 60
CAPACITY_FRESHNESS = 15 * 60
CHECK_TIMEOUT = 120
CHECK_LIMIT = 4
RECHECK_DELAYS = (60, 5 * 60, 15 * 60, 60 * 60, 3 * 60 * 60)
CHECK_COMMAND = """kind='check_session' AND json_extract(payload,'$.quota_check')=1
    AND state IN ('pending','dispatched')"""

UNITS = {
    's': 1, 'sec': 1, 'second': 1, 'sn': 1, 'saniye': 1,
    'm': 60, 'min': 60, 'minute': 60, 'dk': 60, 'dakika': 60,
    'h': 3600, 'hr': 3600, 'hour': 3600, 'saat': 3600,
    'day': 86400, 'gun': 86400, 'week': 604800, 'hafta': 604800,
}


def retry_delay(result):
    seconds = result.get('retry_after_seconds')
    if type(seconds) in (int, float) and math.isfinite(seconds) and seconds > 0:
        return seconds
    message = unicodedata.normalize('NFKD', str(result.get('reply_text') or result.get('detail') or '').lower())
    message = ''.join(ch for ch in message if not unicodedata.combining(ch)).replace('ı', 'i')
    units = '|'.join(sorted(UNITS, key=len, reverse=True))
    duration = rf"(?:[0-9]{{1,5}}|a|an|one|bir)\s*(?:{units})s?\b"
    span = rf"({duration}(?:[ ,]+(?:(?:and|ve)\s+)?{duration})*)"
    periods = re.findall(rf"\b(?:try again in|retry (?:in|after)|come back in|wait|resets? in|available in)\s+{span}", message)
    periods += re.findall(rf"\b{span}\s+(?:sonra|bekleyin|beklemeniz|kaldi)\b", message)
    return max((sum((int(n) if n.isdigit() else 1) * UNITS[u] for n, u in
                    re.findall(rf"(\d+|a|an|one|bir)\s*({units})s?\b", period))
                for period in periods), default=0)


def produced(kind, result):
    return (kind in ('send_prompt', 'send_edit') and result.get('outcome') == 'ok'
            and result.get('message_confirmed') is True and result.get('response_complete') is True
            and (bool(result.get('output_key')) if kind == 'send_edit'
                 else type(result.get('generated_count')) is int and result['generated_count'] > 0))


def legacy_evidence(db, account, now):
    info = {'held': account['state'] == 'quota'}
    if info['held']:
        last = db.execute("""SELECT updated,result FROM commands WHERE account_id=? AND state='finished'
              AND json_extract(result,'$.outcome')='quota' ORDER BY updated DESC,rowid DESC LIMIT 1""",
                          (account['id'],)).fetchone()
        if last:
            delay = retry_delay(json.loads(last['result']))
            info.update(hold_until=last['updated'] + delay if delay else 0,
                        next_check=last['updated'] + (delay or RECHECK_DELAYS[0]),
                        quota='blocked', quota_at=last['updated'])
    rows = db.execute("""SELECT kind,updated,result FROM commands WHERE account_id=? AND state='finished'
        AND updated>=? AND kind IN ('check_session','signup','send_edit','send_prompt')
        ORDER BY updated DESC,rowid DESC""", (account['id'], now - CAPACITY_FRESHNESS))
    for row in rows:
        result = json.loads(row['result'] or '{}')
        production = produced(row['kind'], result)
        if 'session' not in info and (result.get('session_confirmed') is True or production):
            info.update(session='open', session_at=row['updated'])
        if 'quota' not in info and production and not info['held'] and account['state'] == 'ready':
            info.update(quota='available', quota_at=row['updated'])
        if 'session' in info and ('quota' in info or account['state'] != 'ready'):
            break
    return info


def status(db, account, now):
    entry = db.execute('SELECT value FROM settings WHERE key=?', (PREFIX + account['id'],)).fetchone()
    info = json.loads(entry[0]) if entry else legacy_evidence(db, account, now)
    session = info.get('session') or {'ready': 'open', 'session_required': 'required'}.get(account['state'], 'unknown')
    session_fresh = session == 'open' and info.get('session_at', 0) >= now - SESSION_FRESHNESS
    quota = info.get('quota', 'unknown')
    hold_until = info.get('hold_until', 0)
    if quota == 'available' and now - info.get('quota_at', 0) > CAPACITY_FRESHNESS:
        quota = 'unknown'
    if quota == 'blocked' and now >= (hold_until or info.get('next_check', 0)):
        quota = 'unknown'
    return {**info, 'session_status': session, 'session_fresh': session_fresh, 'quota_status': quota}


def record(store, db, account_id, kind, outcome, result, now):
    check = kind == 'check_session'
    success = produced(kind, {**result, 'outcome': outcome})
    if not (check or kind == 'signup' or outcome in ('quota','session_required','challenge') or success):
        return
    account = db.execute('SELECT * FROM accounts WHERE id=?', (account_id,)).fetchone()
    saved = store.setting(PREFIX + account_id)
    info = saved if saved is not None else legacy_evidence(db, account, now)
    if result.get('session_confirmed') is True or success or (
            result.get('message_confirmed') is True and kind in ('send_edit','send_prompt','observe_edit','observe_prompt')):
        info.update(session='open', session_at=now)
    elif outcome in ('session_required', 'challenge'):
        info.update(session='required', session_at=now)
    elif check and outcome in ('error', 'uncertain'):
        info.update(session='unknown', session_at=now)

    held_until = info.get('hold_until', 0)
    if outcome == 'quota':
        delay = retry_delay(result)
        interval = RECHECK_DELAYS[min(info.get('tries', 0), len(RECHECK_DELAYS)-1)]
        held_until = max(held_until, now + delay if delay else 0)
        next_check = max(held_until, now + interval) if not delay else held_until
        info.update(quota='blocked', quota_at=now, held=True, hold_until=held_until,
                    next_check=next_check, tries=info.get('tries', 0)+1)
    elif (check and outcome == 'ok' and result.get('session_confirmed') is True
          and result.get('quota_status') in ('available','open') and now >= held_until):
        info.update(quota='available', quota_at=now, held=False, hold_until=0, next_check=0, tries=0)
    elif success and not info.get('held') and account['state'] == 'ready':
        info.update(quota='available', quota_at=now, next_check=0, tries=0)
    elif check and now >= held_until:
        # A fresh positive observation remains usable within its own freshness window.
        if info.get('quota') != 'available' or now - info.get('quota_at', 0) > CAPACITY_FRESHNESS:
            info.update(quota='unknown')
        tries = info.get('tries', 0)
        info.update(next_check=now + RECHECK_DELAYS[min(tries, len(RECHECK_DELAYS)-1)], tries=tries+1)
    store.set_setting(PREFIX + account_id, info)
    state = account['state']
    if outcome in ('session_required', 'challenge'):
        state = 'session_required'
    elif info.get('held'):
        state = 'quota'
    elif result.get('session_confirmed') is True:
        state = 'ready'
    detail = result.get('detail', '') if check or kind == 'signup' or state != account['state'] else account['detail']
    if state == 'quota' and check and outcome != 'quota':
        detail = ('Meta’nın bildirdiği bekleme süresi devam ediyor.' if info.get('hold_until', 0) > now
                  else 'Meta güncel görsel kotasını bildirmedi. Üretim bekliyor.')
    db.execute('UPDATE accounts SET state=?,detail=? WHERE id=?', (state, detail, account_id))


def queue_check(engine, db, account_id, now, *, manual=False, chat_url=None):
    if engine.stopping or engine.panel_wait:
        return None
    account = db.execute('SELECT * FROM accounts WHERE id=? AND token_hash IS NOT NULL AND token_hash!=\'\'', (account_id,)).fetchone()
    if not account:
        return None
    busy = db.execute("""SELECT id,kind,payload FROM commands WHERE account_id=? AND
        (state='dispatched' OR (state='pending' AND (kind='check_session' OR
         (available<=? AND kind NOT IN ('open_chat','upload_reference','send_prompt','send_edit')))))
        ORDER BY created LIMIT 1""", (account_id, now)).fetchone()
    if busy:
        return busy['id'] if busy['kind'] == 'check_session' and (
            not chat_url or json.loads(busy['payload']).get('chat_url') == chat_url) else None
    info = status(db, account, now)
    if not manual and (info.get('next_check', 0) > now
            or db.execute('SELECT COUNT(*) FROM commands WHERE ' + CHECK_COMMAND).fetchone()[0] >= CHECK_LIMIT):
        return None
    payload = {'quota_check': True}
    if chat_url:
        payload['chat_url'] = chat_url
    return engine._command(db, account_id, None, 'check_session', payload)


def expire_checks(engine, db, now):
    for cmd in db.execute("SELECT id,account_id FROM commands WHERE " + CHECK_COMMAND + " AND updated<?",
                          (now-CHECK_TIMEOUT,)).fetchall():
        detail = 'Profil yanıt vermedi. Hesap yeniden kontrol edilecek.'
        result = dict(outcome='error', detail=detail)
        db.execute("UPDATE commands SET state='resolved',result=?,updated=? WHERE id=?",
                   (json.dumps(result, ensure_ascii=False), now, cmd['id']))
        record(engine.store, db, cmd['account_id'], 'check_session', 'error', result, now)


def start_due(engine, now):
    if engine.stopping or engine.panel_wait:
        return
    with engine.store.transaction() as db:
        expire_checks(engine, db, now)
        accounts = db.execute("""SELECT a.id FROM accounts a WHERE a.state='quota' AND a.token_hash!=''
            AND EXISTS (SELECT 1 FROM runs r WHERE r.account_id=a.id AND r.state IN ('quota','queued','account_wait'))
            ORDER BY a.created,a.id""").fetchall()
        for account in accounts:
            queue_check(engine, db, account['id'], now)
