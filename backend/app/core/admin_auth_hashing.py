"""Password hashing for the admin panel's per-user accounts: Argon2id
(argon2-cffi) -- OWASP's current first recommendation, memory-hard, a real
fixed library, never home-rolled.
"""

from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError

_hasher = PasswordHasher()


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except VerifyMismatchError:
        return False
