"""账号密码的落库加密（AES-GCM）。"""
from __future__ import annotations

from base64 import b64decode, b64encode

from Crypto.Cipher import AES
from Crypto.Random import get_random_bytes

from . import config


def encrypt(plain: str) -> str:
    key = config.credential_key()
    cipher = AES.new(key, AES.MODE_GCM, nonce=get_random_bytes(12))
    data, tag = cipher.encrypt_and_digest(plain.encode())
    return b64encode(cipher.nonce + tag + data).decode()


def decrypt(blob: str) -> str:
    key = config.credential_key()
    raw = b64decode(blob)
    nonce, tag, data = raw[:12], raw[12:28], raw[28:]
    cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
    return cipher.decrypt_and_verify(data, tag).decode()
