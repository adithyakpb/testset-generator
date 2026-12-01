"""At-rest encryption for raw upload text (design/08 §8.1): Fernet
(AES-128-CBC + HMAC) with a key derived from SECRET_KEY (sha256 -> urlsafe
b64). §8.6: only SECRET_KEY lives in env — never the DB, never logged.

Degradation: if the `cryptography` package is importable, encrypt/decrypt are
plain Fernet. If it is MISSING, encryption is skipped entirely and raw text is
stored plainly (encrypt() is the identity function — no fake marker pretending
to be a token). decrypt() likewise never raises: stored-plain values (rows
written while cryptography was unavailable), stale-key tokens and corrupt
tokens are returned as-is, so mixed deployments keep working.
"""
"""why do we need this again?"""
import base64
import hashlib
import os

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:  # pragma: no cover — exercised via the degradation test
    Fernet = None
    InvalidToken = Exception


def _fernet():
    """Fernet keyed by SECRET_KEY (sha256 digest -> urlsafe-b64, 32 bytes).

    Falls back to a fixed dev constant when SECRET_KEY is unset (local/CLI
    use, like db.py's default DATABASE_URL) — production always sets it (§8.6).
    """
    secret = os.environ.get("SECRET_KEY", "dev-secret-key")
    key = hashlib.sha256(secret.encode()).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def encrypt(text: str) -> str:
    """Fernet-encrypt raw text (§8.1); identity when cryptography is missing."""
    if Fernet is None:
        return text
    return _fernet().encrypt(text.encode()).decode()


def decrypt(token: str) -> str:
    """Decrypt a raw_text_enc value; passthrough (never raises) for anything
    that is not a valid token under the current key."""
    if Fernet is None or not token:
        return token
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        return token
