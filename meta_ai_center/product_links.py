"""Recover a provider write using the recorded, deterministic asset identity."""
from __future__ import annotations

import hashlib
from pathlib import Path
import time
from urllib.parse import quote, urlsplit

import requests

from .store import encode

LOOKUP_PROVIDERS = {'imagekit', 'cloudinary'}


class LinkDeferred(ValueError):
    def __init__(self, message, retry_at=0, *, uncertain=False):
        super().__init__(message)
        self.retry_at = retry_at
        self.uncertain = uncertain


class LinkReview(ValueError):
    pass


def provider_record(provider, key, identity, path, providers):
    name = identity['object_name']
    if provider == 'imagekit':
        folder = identity['cloud_folder']
        response = requests.get('https://api.imagekit.io/v1/files', auth=(key, ''),
                                params={'path': folder+'/', 'searchQuery': 'name='+encode(name), 'limit': 2},
                                timeout=15, allow_redirects=False)
        response.raise_for_status()
        objects = response.json()
        if not isinstance(objects, list):
            raise ValueError('ImageKit dosya listesi doğrulanamadı.')
        objects = [asset for asset in objects if asset.get('filePath') == folder+'/'+name and asset.get('name') == name]
        if not objects:
            return None
        if len(objects) != 1:
            raise ValueError('ImageKit üzerinde aynı adla birden çok sonuç bulundu.')
        asset = objects[0]
        return providers._verified_upload_response(path, asset['url'], provider, identity, asset['fileId'], name)
    cloud, username, secret = providers._parse_cloudinary_url(key)
    public_id = Path(name).stem
    endpoint = f'https://api.cloudinary.com/v1_1/{cloud}/resources/image/upload/{quote(public_id, safe="")}'
    response = requests.get(endpoint, auth=(username,secret), timeout=15, allow_redirects=False)
    if response.status_code == 404:
        return None
    response.raise_for_status()
    asset = response.json()
    url = asset['secure_url']
    if asset.get('public_id') != public_id or urlsplit(url).path.split('/')[1] != cloud:
        raise ValueError('Cloudinary dosya kimliği doğrulanamadı.')
    return providers._verified_upload_response(path, url, provider, identity, asset['asset_id'], name)


def lookup(provider, key, identity, path, providers):
    try:
        return provider_record(provider, key, identity, path, providers)
    except (requests.Timeout, requests.ConnectionError) as exc:
        raise LinkDeferred('Yükleme kaydı bağlantı kurulunca tekrar kontrol edilecek.', uncertain=True) from exc
    except requests.HTTPError as exc:
        if exc.response.status_code in (408,425,429) or exc.response.status_code >= 500:
            from .product_sources import retry_after_until
            deadline = retry_after_until(exc.response.headers.get('Retry-After'),time.time())
            raise LinkDeferred('Sağlayıcı yükleme kaydı için bekleme istedi.', deadline, uncertain=True) from exc
        raise LinkReview('Yükleme kayıtlarına erişilemedi. Bu bağlantı inceleme bekliyor.') from None
    except (KeyError, ValueError, OSError, RuntimeError):
        raise LinkReview('Sağlayıcıdaki yükleme istenen dosyayla doğrulanamadı.') from None


def tracked_upload(item, path, identity, routes, pool, providers, binding):
    def receipt(provider, result):
        url, verification = result
        binding.validate_upload(identity, url, provider, verification)
        return url, encode(dict(provider=provider, identity=identity, verification=verification))

    def route_key(lease):
        return hashlib.sha256(lease.key.encode()).hexdigest()

    previous = item['upload_attempt']
    if previous.get('legacy'):
        for route in routes:
            if route['provider'] in LOOKUP_PROVIDERS:
                for key in route['keys']:
                    found = lookup(route['provider'], key, identity, path, providers)
                    if found:
                        return receipt(route['provider'], found)
        raise LinkReview('Önceki yükleme kaydı doğrulanamadı. Bağlantı inceleme bekliyor.')

    excluded = set()
    if previous:
        provider = previous.get('provider')
        if provider not in LOOKUP_PROVIDERS or previous.get('identity_sha') != binding.identity_sha(identity):
            raise LinkReview('Yüklemenin sonucu sağlayıcıda doğrulanamadı. Bağlantı inceleme bekliyor.')
        matching = next((key for key in pool.keys if key.provider == provider and route_key(key) == previous.get('key')), None)
        if matching is None:
            raise LinkReview('Önceki yüklemenin sağlayıcı bağlantısı bulunamadı.')
        found = lookup(provider, matching.key, identity, path, providers)
        if found:
            return receipt(provider, found)
        # Only the same non-overwriting provider may retry an interrupted write.
        excluded = {key.token for key in pool.keys if key.token != matching.token}

    lease = pool.acquire(excluded)
    if lease is None:
        raise LinkDeferred('Link Merkezi sağlayıcı bekleme süresinde.')
    provider = lease.provider
    try:
        item['remember_upload']({'provider': provider, 'key': route_key(lease),
                                 'identity_sha': binding.identity_sha(identity)})
        if provider == 'imagekit':
            result = providers.upload_to_imagekit(path, lease.key, identity=identity)
        elif provider == 'cloudinary':
            result = providers.upload_to_cloudinary(path, lease.key, identity=identity)
        else:
            result = providers.upload_https(path, [lease.key] if provider == 'imgbb' else [],
                                            lease.key if provider == 'freeimage' else '', identity=identity)
        return receipt(provider, result)
    except LinkDeferred:
        raise
    except providers.RateLimited as exc:
        # The upload endpoint directly refused the request, so no asset was written.
        if not previous:
            item['remember_upload']({})
        pool.release(lease, error='HTTP_429', retry_after=exc.retry_after)
        lease = None
        raise LinkDeferred('Bağlantı sağlayıcısının kullanım sınırı bekleniyor.',
                           time.time()+max(30,exc.retry_after)) from None
    except Exception as exc:
        from .product_sources import retry_after_until
        response = getattr(exc, 'response', None)
        rate_limited = response is not None and response.status_code == 429
        if rate_limited:
            pool.release(lease, error='HTTP_429', retry_after=providers.retry_delay(exc))
            lease = None
        if provider in LOOKUP_PROVIDERS:
            deadline = retry_after_until(response.headers.get('Retry-After'),time.time()) if rate_limited else 0
            raise LinkDeferred('Yükleme sonucu sağlayıcı kaydından kontrol edilecek.', deadline, uncertain=True) from None
        raise LinkReview('Sağlayıcı sonucu doğrulanamadı. Bağlantı inceleme bekliyor.') from None
    finally:
        if lease is not None:
            pool.release(lease)
