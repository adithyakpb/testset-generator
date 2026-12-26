"""At-rest encryption for raw upload text (design/08 §8.1): Fernet
(AES-128-CBC + HMAC) with a key derived from SECRET_KEY (sha256 -> urlsafe
b64). §8.6: only SECRET_KEY lives in env — never the DB, never logged.

Fail-loud contract (audit: silent crypto degradation):
- decrypt() RAISES CryptoError on a value that is structurally a Fernet token
  but fails authentication under the current key (stale/rotated SECRET_KEY).
  Serving ciphertext to users as if it were plaintext is the exact failure
  mode §8.1 exists to prevent — it must never be silent.
- Values that are NOT Fernet tokens (rows written while encryption was
  unavailable, or legacy plaintext) still pass through decrypt() untouched,
  so mixed deployments keep working.
- assert_secure_config() (called at startup) REFUSES TO BOOT when
  ENVIRONMENT=production and SECRET_KEY is unset/known-weak or the
  `cryptography` stack is missing. Outside production a missing SECRET_KEY
  falls back to a fixed dev constant, with a one-time loud warning.
"""
import base64
import hashlib
import logging
import os

try:
    from cryptography.fernet import Fernet, InvalidToken
except ImportError:  # pragma: no cover — exercised via the degradation test
    Fernet = None
    InvalidToken = Exception

log = logging.getLogger("crypto")

# Secrets that must never encrypt production data: the code's own fallback and
# the docker-compose placeholder. ENVIRONMENT=production refuses to boot on
# these (assert_secure_config); anything else long/random is accepted as-is.
_WEAK_SECRETS = frozenset({"dev-secret-key", "change-me-in-production", ""})


class CryptoError(RuntimeError):
    """A stored value could not be decrypted under the current SECRET_KEY.

    Raised by decrypt() only for values that are structurally Fernet tokens —
    i.e. the SECRET_KEY changed (rotation/rollback) or the token is corrupt.
    Callers must surface this loudly (job failure), never swallow it.
    """


def _secret() -> str:
    return os.environ.get("SECRET_KEY", "dev-secret-key")


_fernet_cache: dict[str, "Fernet"] = {}


def _fernet() -> "Fernet":
    """Fernet keyed by SECRET_KEY (sha256 digest -> urlsafe-b64, 32 bytes).

    Falls back to a fixed dev constant when SECRET_KEY is unset (local/CLI
    use, like db.py's default DATABASE_URL). Production never reaches this
    state: assert_secure_config() refuses to boot on the dev constant when
    ENVIRONMENT=production.
    """
    secret = _secret()
    f = _fernet_cache.get(secret)
    if f is None:
        f = Fernet(base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest()))
        _fernet_cache[secret] = f
        if secret in _WEAK_SECRETS:
            log.warning("SECRET_KEY is unset or a known-weak placeholder — raw text "
                        "is encrypted with a PUBLIC constant. Set a real SECRET_KEY "
                        "(any long random string) before storing real data.")
    return f


def _is_fernet_token(value: str) -> bool:
    """Structural check: a real Fernet token is urlsafe-b64 whose first raw
    byte is the 0x80 version marker. Lets decrypt() distinguish 'legacy
    plaintext row' (pass through) from 'ciphertext under a stale key' (raise)."""
    if not value or not value.startswith("g"):  # b"\x80..." always b64-encodes to a "g" prefix
        return False
    try:
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except Exception:  # noqa: BLE001 — not base64 at all: plainly not a token
        return False
    return len(raw) >= 17 and raw[0] == 0x80


def encrypt(text: str) -> str:
    """Fernet-encrypt raw text (§8.1); identity when cryptography is missing.

    Missing-library degradation is a documented dev-mode convenience; production
    never runs without the library (assert_secure_config refuses to boot)."""
    if Fernet is None:
        return text
    return _fernet().encrypt(text.encode()).decode()


def decrypt(token: str) -> str:
    """Decrypt a raw_text_enc value.

    - empty / non-token values (legacy plaintext rows written while encryption
      was unavailable): returned as-is.
    - valid tokens: decrypted under the current SECRET_KEY.
    - values that are STRUCTURALLY Fernet tokens but fail authentication
      (stale/rotated key): raises CryptoError — never silently returned, so a
      key rotation surfaces as a loud failure instead of ciphertext-as-plaintext.
    """
    if Fernet is None or not token:
        return token
    try:
        return _fernet().decrypt(token.encode()).decode()
    except InvalidToken:
        if _is_fernet_token(token):
            raise CryptoError(
                "stored value is a Fernet token but failed authentication under the "
                "current SECRET_KEY — the key was rotated, rolled back, or corrupted; "
                "refusing to serve ciphertext as plaintext") from None
        return token  # legacy plaintext row: pass through


def assert_secure_config() -> None:
    """Startup gate (audit: fail-open crypto). Raises RuntimeError when
    ENVIRONMENT=production and the encryption config is not trustworthy:
    missing/weak SECRET_KEY or a missing cryptography stack. Non-production
    environments only get the one-time warning logged by _fernet()."""
    if os.environ.get("ENVIRONMENT", "").strip().lower() not in ("production", "prod"):
        return
    problems = []
    if Fernet is None:
        problems.append("the `cryptography` package is not installed — raw PII would "
                        "be stored in the clear")
    if _secret() in _WEAK_SECRETS:
        problems.append("SECRET_KEY is unset or a known-weak placeholder")
    if problems:
        raise RuntimeError("refusing to boot with ENVIRONMENT=production: "
                           + "; ".join(problems)
                           + " — set a real SECRET_KEY (any long random string) "
                             "and install the backend dependencies")