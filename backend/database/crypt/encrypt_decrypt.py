"""
Password hashing with bcrypt.

Despite the module name nothing is encrypted or decrypted: passwords are
hashed one way, and a login compares the typed password against the stored
hash. The cost factor comes from ``settings.ROUND_ENCRYPTION``; each +1 doubles
the time a hash (and a brute-force guess) takes.
"""
import bcrypt
from database.config.config import settings

_ROUNDS = settings.ROUND_ENCRYPTION

def hash_password(text:str) -> str:
    """
    Hash a plain-text password for storage.

    A fresh random salt is generated for every call and embedded in the
    result, so hashing the same password twice gives different strings.

    Args:
        text: The plain-text password.

    Returns:
        The bcrypt hash as a UTF-8 string (``$2b$<rounds>$...``), ready to
        store in the user table.
    """
    # NOTE: bcrypt silently truncates input at 72 bytes. Not a bug for normal
    # passwords, but worth knowing if you ever hash something longer.
    salt = bcrypt.gensalt(_ROUNDS)
    hashed = bcrypt.hashpw(text.encode('utf-8'), salt)
    return hashed.decode('utf-8')

def check_passwords(plain_text:str, password:str) -> bool:
    """
    Check a typed password against a stored bcrypt hash.

    Args:
        plain_text: The password the user typed.
        password:   The stored bcrypt hash.

    Returns:
        True if they match. False if they do not, and also False if the
        stored value is not a valid bcrypt hash, so a bad row produces a clean
        "wrong credentials" instead of a server error.
    """
    # FIX: bcrypt.checkpw raises ValueError when the stored value is not a
    # valid bcrypt hash -- e.g. a user row seeded with a plaintext password.
    # That propagated out of login as a 500 rather than a clean 401.
    try:
        return bcrypt.checkpw(plain_text.encode('utf-8'), password.encode('utf-8'))
    except (ValueError, TypeError):
        return False