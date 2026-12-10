"""AES / RSA / MD5 工具，和官方 App 的行为一致。"""
from __future__ import annotations

import base64
import hashlib

from Crypto.Cipher import AES, PKCS1_v1_5
from Crypto.PublicKey import RSA

BLOCK_SIZE = AES.block_size

# App 内置的 2048 位公钥，用来加密每次请求的会话 AES key
APP_RSA_PUBLIC_KEY = (
    "MIIBIjANBgkqhkiG9w0BAQEFAAOCAQ8AMIIBCgKCAQEAgzQ7BYqBZ5LTjoOb9aHO8fI0hbww9YRW2lnqIdDyIjBwmhthTR+"
    "EmiKNm4yFKg6Vz2GW5ix3IdUQdaAq3ZZ7se/dCOTpu3dk15ZgkO6ZImUE7gqzSXXJ0NaACudk4yJwk3Q69kB4m3xIKxiOlG2Ht"
    "bEed01LrUmLag9VOP96BuSao2sP4Als5hA/8C6KqdihTOcZF1RT+lqrT3Qvja7q+qI5QZw9d7NrFFycQs8jk8O49f9mkvLZRZCC"
    "WEbwzuCPTlMy/ZNAsMeU/gNSRKUnquOiPboc2KUhsvY4cK0GeuS9vuIrMGE01L/BCc+rUrautq3n3WiIVJwnwWiJtgk33QIDAQAB"
)


def md5(text: str) -> str:
    return hashlib.md5(str(text).encode("utf-8")).hexdigest()


def _pad(text: str) -> bytes:
    raw = text.encode()
    pad_len = BLOCK_SIZE - len(raw) % BLOCK_SIZE
    return raw + bytes([pad_len] * pad_len)


def _zero_pad(text: str) -> bytes:
    raw = text.encode()
    pad_len = BLOCK_SIZE - len(raw) % BLOCK_SIZE
    return raw + bytes([0] * pad_len)


def _unpad(data: bytes) -> bytes:
    if not data:
        return data
    pad_len = data[-1]
    if 0 < pad_len <= BLOCK_SIZE:
        return data[:-pad_len]
    return data


class AESCrypto:
    """CBC 或 ECB 模式，返回值统一 base64 字符串。"""

    def __init__(self, key: str | bytes, iv: str | bytes | None = None, ecb: bool = False):
        self.key = key.encode() if isinstance(key, str) else key
        self.iv = iv.encode() if isinstance(iv, str) else iv
        self.ecb = ecb

    def _cipher(self):
        if self.ecb:
            return AES.new(key=self.key, mode=AES.MODE_ECB)
        return AES.new(key=self.key, mode=AES.MODE_CBC, IV=self.iv)

    def encrypt(self, text: str, zero_padding: bool = False) -> str:
        data = _zero_pad(text) if zero_padding else _pad(text)
        return base64.b64encode(self._cipher().encrypt(data)).decode()

    def decrypt(self, text: str) -> str:
        raw = self._cipher().decrypt(base64.b64decode(text))
        return _unpad(raw).decode("utf-8", "replace")


def rsa_encrypt_b64(plain: bytes) -> str:
    key = RSA.import_key(base64.b64decode(APP_RSA_PUBLIC_KEY))
    return base64.b64encode(PKCS1_v1_5.new(key).encrypt(plain)).decode()
