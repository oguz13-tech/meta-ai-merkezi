from __future__ import annotations

import email.utils
import json
import secrets
import threading
import time
from datetime import datetime
from urllib.error import HTTPError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from .mailbox import MailError, verification_code


class GrabMail:
    """Yalnız uygulamanın oluşturduğu/kaydettiği adresleri okuyan ücretsiz adaptör."""
    base = 'https://grabmail.io/api/v1/'

    def __init__(self, store, transport=None):
        self.store = store
        self.transport = transport or self._http
        self.lock = threading.Lock()
        self.next_request = 0.0
        self.remaining = None
        self.domain_cache = None

    @staticmethod
    def _http(url):
        request = Request(url, headers={'Accept': 'application/json', 'User-Agent': 'MetaAI-Local-Center/1.0'})
        try:
            with urlopen(request, timeout=15) as response:
                return json.load(response), dict(response.headers)
        except HTTPError as exc:
            try:
                data = json.load(exc)
            except (ValueError, OSError):
                data = {}
            retry = exc.headers.get('Retry-After', '60')
            if not retry.isdigit():
                try:
                    retry = str(max(1, int(email.utils.parsedate_to_datetime(retry).timestamp() - time.time())))
                except (ValueError, TypeError):
                    retry = '60'
            raise MailError('GrabMail: ' + str(data.get('error', 'HTTP ' + str(exc.code))), int(retry)) from None

    def request(self, path, **params):
        with self.lock:
            now = time.time()
            usage = self.store.setting('grabmail_usage', {})
            today = datetime.now().astimezone().strftime('%Y-%m-%d')
            # The remote Retry-After is authoritative. A local counter also survives restart.
            if usage.get('blocked_until', 0) > now:
                raise MailError('GrabMail bekleme süresi sürüyor.', int(usage['blocked_until'] - now) + 1)
            if now < self.next_request:
                raise MailError('GrabMail sorgu aralığı bekleniyor.', 2)
            self.next_request = now + 1.1
            url = self.base + path + ('?' + urlencode(params) if params else '')
            try:
                data, headers = self.transport(url)
            except MailError as exc:
                usage['blocked_until'] = now + exc.retry_after
                self.store.set_setting('grabmail_usage', usage)
                raise
            headers = {k.lower(): v for k, v in headers.items()}
            self.remaining = headers.get('x-ratelimit-daily-remaining', self.remaining)
            self.store.set_setting('grabmail_usage', {'day': today, 'remaining': self.remaining, 'blocked_until': 0})
            return data

    def create(self, domain='grabmail.io'):
        # Addresses exist on first delivery; no account-creation API is necessary.
        if domain not in ('grabmail.io', 'mixozia.com', 'linqmail.com'):
            raise ValueError('GrabMail genel alan adı seçin.')
        return secrets.token_hex(16) + '@' + domain

    def code(self, address, after, skip_ids=()):
        cache = self.store.setting('grabmail_code_' + address, {})
        if cache.get('after') == after and cache.get('code') and time.time() - cache.get('found', 0) < 300:
            return cache['code']
        box = self.request('mailbox', address=address, limit=50)
        for summary in box.get('messages', []):
            if str(summary.get('id')) in skip_ids:
                continue
            sender = email.utils.parseaddr(str(summary.get('from', '')))[1].lower().split('@')[-1]
            if not any(sender == x or sender.endswith('.' + x) for x in ('meta.com', 'facebookmail.com', 'metamail.com')):
                continue
            # MIME headers may split words ("e-pos ta"); the decoded preview still
            # contains the confirmation wording. Sender, recipient, age and code
            # uniqueness remain mandatory before using any message.
            purpose = (str(summary.get('subject', '')) + ' ' + str(summary.get('preview', ''))).lower()
            if not any(word in purpose for word in ('code', 'confirm your email', 'verification', 'kod', 'e-posta')):
                continue
            try:
                created = datetime.fromisoformat(summary['date'].replace('Z', '+00:00')).timestamp()
            except (KeyError, ValueError):
                continue
            if created < after - 5:
                continue
            # Do not reread the whole mailbox to fetch a detail: preserve the candidate id
            # across rate-limited requests (every message read counts toward the same limit).
            self.store.set_setting('grabmail_candidate_' + address, {'id': str(summary['id']), 'after': after})
            break
        return None

    def candidate_code(self, address, after):
        candidate = self.store.setting('grabmail_candidate_' + address, {})
        if candidate.get('after') != after:
            return self.code(address, after)
        message = self.request('message/' + quote(candidate['id'], safe=''), mailbox=address)
        normalized = {'from': {'address': email.utils.parseaddr(str(message.get('from', '')))[1]},
                      'to': [{'address': x.strip()} for x in str(message.get('to', '')).split(',')],
                      'createdAt': message.get('date'), 'subject': message.get('subject'), 'text': message.get('text')}
        code = verification_code(normalized, address, after)
        if code:
            # Codes remain in memory at the caller, not in event logs or the UI.
            self.store.set_setting('grabmail_candidate_' + address, {})
        else:
            self.store.set_setting('grabmail_candidate_' + address, {})
        return code
