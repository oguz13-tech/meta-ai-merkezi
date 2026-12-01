from __future__ import annotations

import secrets
import string

from .mailbox import protect, unprotect


class RegistrationCredentials:
    """Yalnız yeni kayıt parolaları. Düz metin günlüğe veya komutlara yazılmaz."""

    def __init__(self, store):
        self.store = store

    def get_or_create(self, account_id):
        with self.store.transaction() as db:
            row = db.execute('SELECT secret FROM credentials WHERE account_id=?', (account_id,)).fetchone()
            if row:
                return unprotect(row['secret'])
            if not db.execute('SELECT id FROM accounts WHERE id=?', (account_id,)).fetchone():
                raise ValueError('Kayıt hesabı bulunamadı.')
            alphabet = string.ascii_letters + string.digits + '!@#%_+-'
            password = 'Aa9!' + ''.join(secrets.choice(alphabet) for _ in range(28))
            db.execute('INSERT INTO credentials(account_id,secret) VALUES(?,?)', (account_id, protect(password)))
            return password
