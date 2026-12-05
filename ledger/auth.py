"""Passwords, sessions and roles."""

import hashlib
import hmac
import secrets

IDLE_MINUTES = 30   # signed out after this long without activity
MAX_FAILS = 5       # wrong passwords before a pause
LOCK_MINUTES = 15
MIN_PASSWORD = 10


def hash_password(password: str) -> str:
    """Slow, salted hash. The password itself is never stored."""
    salt = secrets.token_bytes(16)
    key = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return salt.hex() + ":" + key.hex()


def password_matches(password: str, stored: str) -> bool:
    salt, key = stored.split(":")
    again = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1)
    return hmac.compare_digest(again.hex(), key)


# used when a username doesn't exist, so both cases take the same time
DUMMY_HASH = hash_password(secrets.token_hex(16))


def token_hash(token: str) -> str:
    """Only this is stored, so a copied database can't be used to sign in."""
    return hashlib.sha256(token.encode()).hexdigest()