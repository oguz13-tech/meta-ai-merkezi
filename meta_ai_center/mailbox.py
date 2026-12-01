from __future__ import annotations

import base64
import ctypes
import json
import re
import secrets
import time
from urllib.error import HTTPError
from urllib.request import Request, urlopen


class MailError(RuntimeError):
    def __init__(self, message, retry_after=0):
        super().__init__(message)
        self.retry_after = retry_after


def protect(value: str) -> str:
    """Windows kullanıcısına bağlı DPAPI; posta parolası düz metin tutulmaz."""
    class Blob(ctypes.Structure):
        _fields_ = [('size', ctypes.c_ulong), ('data', ctypes.POINTER(ctypes.c_ubyte))]
    raw = value.encode('utf-8')
    buffer = ctypes.create_string_buffer(raw)
    source = Blob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise OSError('Posta erişim bilgisi Windows tarafından şifrelenemedi.')
    try:
        return base64.b64encode(ctypes.string_at(target.data, target.size)).decode()
    finally:
        ctypes.windll.kernel32.LocalFree(target.data)


def unprotect(value: str) -> str:
    class Blob(ctypes.Structure):
        _fields_ = [('size', ctypes.c_ulong), ('data', ctypes.POINTER(ctypes.c_ubyte))]
    raw = base64.b64decode(value)
    buffer = ctypes.create_string_buffer(raw)
    source = Blob(len(raw), ctypes.cast(buffer, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise OSError('Posta erişim bilgisi bu Windows kullanıcısında açılamadı.')
    try:
        return ctypes.string_at(target.data, target.size).decode('utf-8')
    finally:
        ctypes.windll.kernel32.LocalFree(target.data)


def verification_code(message: dict, address: str, after: float) -> str | None:
    from datetime import datetime
    sender = str(message.get('from', {}).get('address', '')).lower().split('@')[-1]
    if not any(sender == domain or sender.endswith('.' + domain) for domain in ('meta.com', 'facebookmail.com', 'metamail.com')):
        return None
    recipients = [str(x.get('address', '')).lower() for x in message.get('to', [])]
    if address.lower() not in recipients:
        return None
    try:
        created = datetime.fromisoformat(message['createdAt'].replace('Z', '+00:00')).timestamp()
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    if created < after - 5:
        return None
    text = str(message.get('subject', '')) + '\n' + str(message.get('text', ''))
    # Random mailbox names and tracking URLs may themselves contain six-digit
    # runs. They are identifiers, not competing confirmation codes.
    text = re.sub(r'\b(?:https?://|mailto:)[^\s<>]+', ' ', text, flags=re.IGNORECASE)
    text = re.sub(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+", ' ', text)
    codes = set(re.findall(r'(?<!\d)(\d{6})(?!\d)', text))
    return next(iter(codes)) if len(codes) == 1 else None


class MailTm:
    base = 'https://api.mail.tm'

    def request(self, method, path, body=None, token=None):
        if not re.fullmatch(r'/(domains|accounts|token|messages(?:/[A-Za-z0-9_-]+)?)(?:\?page=\d+)?', path):
            raise ValueError('Posta API yolu geçersiz.')
        headers = {'Accept': 'application/ld+json', 'User-Agent': 'MetaAI-Local-Center/1.0'}
        if token:
            headers['Authorization'] = 'Bearer ' + token
        data = json.dumps(body).encode() if body is not None else None
        if data is not None:
            headers['Content-Type'] = 'application/json'
        try:
            with urlopen(Request(self.base + path, data=data, headers=headers, method=method), timeout=20) as response:
                return json.load(response)
        except HTTPError as exc:
            delay = exc.headers.get('Retry-After', '60')
            raise MailError(f'Mail.tm HTTP {exc.code}; işlem hazır hesap sayılmadı.', int(delay) if delay.isdigit() else 60) from None

    def create(self):
        domains = self.request('GET', '/domains').get('hydra:member', [])
        domain = next((x['domain'] for x in domains if x.get('isActive') and not x.get('isPrivate')), None)
        if not domain:
            raise MailError('Mail.tm etkin posta alan adı sunmadı.')
        address, password = secrets.token_hex(10) + '@' + domain, secrets.token_urlsafe(28)
        self.request('POST', '/accounts', {'address': address, 'password': password})
        return address, password

    def code(self, address, password, after):
        token = self.request('POST', '/token', {'address': address, 'password': password})['token']
        for summary in self.request('GET', '/messages', token=token).get('hydra:member', []):
            message = self.request('GET', '/messages/' + str(summary['id']), token=token)
            code = verification_code(message, address, after)
            if code:
                return code
        return None
