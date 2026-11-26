import hashlib, hmac, secrets, json
from cryptography.fernet import Fernet
from fastapi import HTTPException
from .config import settings

def hash_password(password, salt=None):
    salt = salt or secrets.token_hex(16)
    return salt + ':' + hashlib.scrypt(password.encode(), salt=salt.encode(), n=16384,r=8,p=1).hex()
def verify_password(password, stored):
    return hmac.compare_digest(hash_password(password,stored.split(':')[0]), stored)
def digest(value):
    return hashlib.sha256((value if isinstance(value,str) else json.dumps(value,sort_keys=True,ensure_ascii=False)).encode()).hexdigest()
def encrypt(value):
    if not settings().encryption_key: raise HTTPException(503,'Не настроен ключ шифрования сервера')
    return Fernet(settings().encryption_key.encode()).encrypt(json.dumps(value).encode()).decode()
def decrypt(value):
    return json.loads(Fernet(settings().encryption_key.encode()).decrypt(value.encode())) if value else {}
