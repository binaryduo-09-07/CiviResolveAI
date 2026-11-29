import os, hashlib, hmac, secrets, jwt
from datetime import datetime, timedelta, timezone
SECRET_KEY = os.getenv("JWT_SECRET", "dev-only-change-this-secret-before-deployment")
if os.getenv("CIVIC_ENVIRONMENT", "development").lower() in {"production", "prod"} and (SECRET_KEY == "dev-only-change-this-secret-before-deployment" or len(SECRET_KEY) < 32):
    raise RuntimeError("Production startup requires a private JWT_SECRET of at least 32 characters")
ALGORITHM = "HS256"
def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1)
    return salt.hex() + "$" + digest.hex()
def verify_password(password: str, stored: str) -> bool:
    try:
        salt_hex, digest_hex = stored.split("$")
        digest = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2**14, r=8, p=1)
        return hmac.compare_digest(digest.hex(), digest_hex)
    except Exception: return False
def create_token(user_id: int, role: str) -> str:
    return jwt.encode({"sub": str(user_id), "role": role, "exp": datetime.now(timezone.utc)+timedelta(hours=12)}, SECRET_KEY, algorithm=ALGORITHM)
def decode_token(token: str): return jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
