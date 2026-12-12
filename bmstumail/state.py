import base64
import hashlib
import hmac
import json
import os
import re
import sqlite3
import time
from dataclasses import dataclass
from urllib.parse import parse_qsl

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


def telegram_user(data, token):
    """Verify Telegram Mini App initData locally. Never trust initDataUnsafe."""
    try:
        pairs = parse_qsl(data, strict_parsing=True, max_num_fields=32)
        fields = dict(pairs)
        if len(fields) != len(pairs):
            return None
        signature = fields.pop("hash")
        check = "\n".join(f"{k}={v}" for k, v in sorted(fields.items()))
        key = hmac.digest(b"WebAppData", token.encode(), "sha256")
        if not hmac.compare_digest(
            signature, hmac.new(key, check.encode(), hashlib.sha256).hexdigest()
        ):
            return None
        if not -20 <= time.time() - int(fields["auth_date"]) <= 300:
            return None
        uid = json.loads(fields["user"])["id"]
        if type(uid) is int and uid > 0:
            return uid
    except KeyError, TypeError, ValueError, RecursionError:
        pass
    return None


def address_of(value):
    login = value.strip().lower().removesuffix("@student.bmstu.ru")
    if not re.fullmatch(r"[a-z0-9][a-z0-9._+-]{0,63}", login):
        raise ValueError
    return login + "@student.bmstu.ru"


@dataclass
class Progress:
    validity: int
    next_uid: int
    part: int = 0
    parent: int = 0


class Store:
    def __init__(self, path, key):
        key = base64.urlsafe_b64decode(key)
        if len(key) != 32:
            raise ValueError("MAIL_KEY must contain 32 random bytes")
        self.cipher = AESGCM(key)
        self.conn = sqlite3.connect(path, autocommit=True)
        self.conn.execute("PRAGMA secure_delete=ON")
        self.conn.execute("""CREATE TABLE IF NOT EXISTS accounts(
            uid INTEGER PRIMARY KEY, secret BLOB NOT NULL, validity INTEGER NOT NULL,
            next_uid INTEGER NOT NULL, part INTEGER DEFAULT 0, parent INTEGER DEFAULT 0,
            stopped INTEGER DEFAULT 0)""")

    def users(self):
        return dict(self.conn.execute("SELECT uid,stopped FROM accounts"))

    def has_account(self, uid):
        return (
            self.conn.execute("SELECT 1 FROM accounts WHERE uid=?", (uid,)).fetchone() is not None
        )

    def add(self, uid, address, password, validity, first_new):
        nonce = os.urandom(12)
        payload = json.dumps([address, password]).encode()
        blob = nonce + self.cipher.encrypt(nonce, payload, str(uid).encode())
        self.conn.execute(
            "INSERT INTO accounts(uid,secret,validity,next_uid) VALUES(?,?,?,?)",
            (uid, blob, validity, first_new),
        )

    def credentials(self, uid):
        blob = self.conn.execute("SELECT secret FROM accounts WHERE uid=?", (uid,)).fetchone()[0]
        return json.loads(self.cipher.decrypt(blob[:12], blob[12:], str(uid).encode()))

    def progress(self, uid):
        return Progress(
            *self.conn.execute(
                "SELECT validity,next_uid,part,parent FROM accounts WHERE uid=?", (uid,)
            ).fetchone()
        )

    def advance(self, uid, pos):
        self.conn.execute(
            "UPDATE accounts SET validity=?,next_uid=?,part=?,parent=? WHERE uid=?",
            (pos.validity, pos.next_uid, pos.part, pos.parent, uid),
        )

    def stop(self, uid):
        self.conn.execute("UPDATE accounts SET stopped=1 WHERE uid=?", (uid,))

    def delete(self, uid):
        self.conn.execute("DELETE FROM accounts WHERE uid=?", (uid,))
