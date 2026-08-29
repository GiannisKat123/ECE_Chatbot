import bcrypt
from database.config.config import settings

_ROUNDS = settings.ROUND_ENCRYPTION

def hash_password(text:str) -> str:
    # NOTE: bcrypt silently truncates input at 72 bytes. Not a bug for normal
    # passwords, but worth knowing if you ever hash something longer.
    salt = bcrypt.gensalt(_ROUNDS)
    hashed = bcrypt.hashpw(text.encode('utf-8'), salt)
    return hashed.decode('utf-8')

def check_passwords(plain_text:str, password:str) -> bool:
    # FIX: bcrypt.checkpw raises ValueError when the stored value is not a
    # valid bcrypt hash -- e.g. a user row seeded with a plaintext password.
    # That propagated out of login as a 500 rather than a clean 401.
    try:
        return bcrypt.checkpw(plain_text.encode('utf-8'), password.encode('utf-8'))
    except (ValueError, TypeError):
        return False