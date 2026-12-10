"""体适能公版接口客户端：签名、加密、请求、接口封装。

协议要点（逆向自 App 2.0.26）：
  * 每次请求 aesKey = md5(token + timestamp)[:16]，全参数 JSON 用 AES-ECB 加密成 param
  * aesKey 自身用内置 RSA 公钥加密成 key
  * sign = md5( AES-CBC(appId' + '&' + appSecret' ... ) )，其中
      appId'     = md5(AES-CBC(appId + token + timestamp))
      appSecret' = md5(AES-CBC(token + timestamp))
    AES-CBC 的 key/iv 来自 md5(token) 的前后 16 位
"""
from __future__ import annotations

import json
import time
import urllib.parse
import uuid
from typing import Any, Dict, List, Optional

import httpx

from .crypto import AESCrypto, md5, rsa_encrypt_b64
from .routes import build_url

APP_SIGN_HASH = "d2tnIyqximO/L8Y4MzfRELa1hSAtSRxzmvXlcOCzRyk="
APP_VERSION_NAME = "2.0.26"
APP_VERSION_CODE = "20260"
SIGNATURE_MD5 = "7F:C0:22:E6:7C:7D:2A:CC:C3:C8:77:0A:46:13:8D:C3"

DEFAULT_DEVICE = {
    "brand": "Xiaomi",
    "model": "2211133C",
    "osver": "16",
    "a_list": "arm64-v8a",
}


class TsnError(Exception):
    """接口返回的业务错误。"""

    def __init__(self, message: str, code: int = 0):
        super().__init__(message)
        self.message = message
        self.code = code


def _auth_info(params: Dict[str, Any]) -> str:
    parts = []
    for key in sorted(params.keys()):
        value = params[key]
        if value is None:
            text = "null"
        elif isinstance(value, bool):
            text = "true" if value else "false"
        else:
            text = str(value)
        parts.append(f"{key}={text}")
    return "&".join(parts)


def build_environment(device_id: str, abis: str) -> Dict[str, Any]:
    """环境指纹（风控字段）。

    官方 App 把 OPPO 检测器的 11 项结果塞进 oppo（带 nonce/timestamp/checksum），
    再给一个 safe 摘要。这里报"干净机"：未 root、非模拟器、无 hook、无调试。
    """
    oppo: Dict[str, Any] = {"auth": "success"}
    for name in ("root", "selinux", "xposed", "proxy", "vpn", "separation", "emulator",
                 "ptrace", "frida", "hook", "breakpoint"):
        entry: Dict[str, Any] = {"result": "false"}
        if name in ("selinux", "frida", "hook", "breakpoint"):
            entry["detail"] = ["Enforcing\n"] if name == "selinux" else []
        oppo[name] = entry
    oppo["nonce"] = str(uuid.uuid4())
    oppo["timestamp"] = str(int(time.time() * 1000))
    raw = json.dumps({k: v for k, v in oppo.items()}, separators=(",", ":"), ensure_ascii=False)
    oppo["checksum"] = md5(raw)
    safe = {"sign": "true", "root": "false", "emulator": "false", "hook": "false",
            "debug": "false", "breakpoint": "false", "supported_abis": [abis]}
    return {
        "deviceId": device_id,
        "oppo": json.dumps(oppo, separators=(",", ":"), ensure_ascii=False),
        "safe": json.dumps(safe, separators=(",", ":"), ensure_ascii=False),
    }


# 兼容旧名字
_environment = build_environment


class TsnClient:
    def __init__(
        self,
        *,
        school_code: str,
        cloud_url: str,
        open_id: str,
        device_id: str,
        token: str = "",
        device: Optional[Dict[str, str]] = None,
        timeout: float = 20.0,
        verify_ssl: bool = False,
    ):
        device = {**DEFAULT_DEVICE, **(device or {})}
        self.school_code = school_code
        self.cloud_url = (cloud_url or "").rstrip("/")
        self.open_id = open_id
        self.raw_device_id = device_id or str(uuid.uuid4())
        self.device_id = md5(self.raw_device_id)
        self.brand = device["brand"]
        self.model = device["model"]
        self.osver = device["osver"]
        self.abis = device.get("a_list", "arm64-v8a")
        self.token = token
        self.timeout = timeout
        self.verify_ssl = verify_ssl
        self.http = httpx.AsyncClient(timeout=timeout, verify=verify_ssl, follow_redirects=True)
        self._reset_cipher()

    # ------------------------------------------------------------------ 基础
    def _reset_cipher(self) -> None:
        digest = md5(self.token) if self.token else "0" * 32
        self.key = digest[0:16]
        self.iv = digest[16:32]
        self.aes = AESCrypto(self.key, self.iv)

    def set_token(self, token: str) -> None:
        self.token = token
        self._reset_cipher()

    async def close(self) -> None:
        await self.http.aclose()

    @property
    def headers(self) -> Dict[str, str]:
        return {
            "model": f"{self.brand}-{self.model}",
            "uniqueCode": self.device_id,
            "school": self.school_code,
            "Cookie": f"host={self.school_code}",
            "accept-encoding": "gzip",
            "user-agent": "okhttp/4.9.0",
        }

    @property
    def v2_base(self) -> Dict[str, Any]:
        return {
            "appType": "Android",
            "versionCode": int(APP_VERSION_CODE),
            "versionName": APP_VERSION_NAME,
            "signatureMD5": SIGNATURE_MD5,
            "brand": self.brand,
            "model": self.model,
            "system": "Android",
            "version": self.osver,
            "uniqueCode": self.device_id,
        }

    # ------------------------------------------------------------------ 签名
    def _aes_text(self, text: str) -> str:
        return self.aes.encrypt(text)

    def _sign(self, params: Dict[str, Any], timestamp: str) -> str:
        app_id = md5(self._aes_text(f"{self.open_id}{self.token}{timestamp}"))
        app_secret = md5(self._aes_text(f"{self.token}{timestamp}"))
        merged = dict(params)
        merged.update({"appId": app_id, "appSecret": app_secret})
        return md5(self._aes_text(urllib.parse.unquote(_auth_info(merged))))

    def _face_sign(self, params: Dict[str, Any], timestamp: str) -> str:
        return self._sign(params, timestamp)

    def _enc_params(self, params: Dict[str, Any], timestamp: str, quote: bool = False) -> Dict[str, str]:
        session_key = md5(f"{self.token}{timestamp}")[0:16]
        session_aes = AESCrypto(session_key, None, ecb=True)
        merged = dict(params)
        merged["v"] = session_aes.encrypt(APP_SIGN_HASH)
        ordered = {k: merged[k] for k in sorted(merged.keys())}
        enc_data = session_aes.encrypt(json.dumps(ordered, separators=(",", ":")))
        enc_key = rsa_encrypt_b64(session_key.encode())
        if quote:
            return {"key": urllib.parse.quote(enc_key), "param": urllib.parse.quote(enc_data)}
        return {"key": enc_key.replace("+", " "), "param": enc_data.replace("+", " ")}

    # ------------------------------------------------------------------ 请求
    @staticmethod
    def _json_or_raise(resp: httpx.Response, name: str) -> Dict[str, Any]:
        """网关在账号被限制时会返回 HTML（403/502），这里统一转成人话。"""
        content_type = resp.headers.get("content-type", "")
        try:
            return resp.json()
        except Exception:
            pass
        if resp.status_code == 403:
            raise TsnError("接口返回 403：学校端限制了这个账号的跑步功能（多半在黑名单里）", 403)
        if resp.status_code in (502, 503, 504):
            raise TsnError(f"接口返回 {resp.status_code}：服务端网关异常，稍后重试", resp.status_code)
        snippet = "".join(ch for ch in resp.text[:80] if ch.isprintable())
        raise TsnError(f"{name} 返回非 JSON（HTTP {resp.status_code}, {content_type}）：{snippet}", resp.status_code)

    async def _post(self, name: str, data: Dict[str, Any], timestamp: str) -> Any:
        url = build_url(self.cloud_url, name)
        headers = self.headers
        headers["sign"] = self._sign(data.copy(), timestamp)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        headers["timestamp"] = timestamp
        headers["Authorization"] = f"Bearer {self.token}"
        resp = await self.http.post(url, data=data, headers=headers)
        payload = self._json_or_raise(resp, name)
        if resp.status_code == 200 and payload.get("code") == 0:
            if name == "addExerciseRecord":
                return payload.get("data"), payload.get("exerciseRecordId")
            return payload.get("data")
        message = payload.get("msg") or payload.get("data") or f"HTTP {resp.status_code}"
        raise TsnError(str(message), int(payload.get("code") or resp.status_code))

    async def _get(self, name: str, params: Dict[str, Any], timestamp: Optional[str] = None) -> Any:
        url = build_url(self.cloud_url, name)
        timestamp = timestamp or str(int(time.time() * 1000))
        headers = self.headers
        headers["sign"] = self._sign(params.copy(), timestamp)
        headers["timestamp"] = timestamp
        headers["Authorization"] = f"Bearer {self.token}"
        resp = await self.http.get(url, params=params, headers=headers)
        payload = self._json_or_raise(resp, name)
        if resp.status_code == 200 and payload.get("code") == 0:
            return payload.get("data")
        message = payload.get("msg") or payload.get("data") or f"HTTP {resp.status_code}"
        raise TsnError(str(message), int(payload.get("code") or resp.status_code))

    async def _get_encrypted(self, name: str, params: Dict[str, Any]) -> Any:
        """参数加密传输的接口（getSetting 等）。"""
        timestamp = str(int(time.time() * 1000))
        session_key = md5(f"{self.token}{timestamp}")[0:16]
        session_aes = AESCrypto(session_key, None, ecb=True)
        enc = self._enc_params(params, timestamp)
        data = await self._get(name, enc, timestamp)
        return json.loads(session_aes.decrypt(data))

    # ------------------------------------------------------------------ 认证
    async def refresh_token(self, refresh_token: str) -> Dict[str, Any]:
        url = build_url(self.cloud_url, "oauthToken")
        headers = {
            "school": self.school_code,
            "user-agent": "okhttp/4.9.0",
            "channel": "Android",
            "version": APP_VERSION_CODE,
            "type": "0",
            "Authorization": "Basic "
            + __import__("base64").b64encode(f"{self.school_code}:pig".encode()).decode(),
        }
        params = {
            "refresh_token": refresh_token,
            "scope": "server",
            "grant_type": "refresh_token",
            "type": "app",
            "appType": "stuApp",
        }
        resp = await self.http.post(url, params=params, headers=headers)
        body = resp.json()
        if "access_token" not in body:
            raise TsnError(str(body.get("msg") or body), int(body.get("code") or 0))
        return body

    async def login_with_password(self, username: str, password: str) -> Dict[str, Any]:
        """用学号 + 密码换 token。

        密码必须 RSA 加密（服务端直接做 RSA 解密）：
          * 发明文 → IllegalBlockSizeException
          * 发 AES 密文 → 解出来是乱码，报用户名或密码错误
          * 只有内置公钥 RSA 加密才走得通，而且这条路不需要图形验证码
        """
        url = build_url(self.cloud_url, "oauthToken")
        headers = {
            "school": self.school_code,
            "user-agent": "okhttp/4.9.0",
            "channel": "Android",
            "version": APP_VERSION_CODE,
            "type": "0",
            "Authorization": "Basic "
            + __import__("base64").b64encode(f"{self.school_code}:pig".encode()).decode(),
        }
        params = {
            "grant_type": "password",
            "username": str(username),
            "password": rsa_encrypt_b64(str(password).encode()),
            "scope": "server",
            "type": "app",
            "appType": "stuApp",
        }
        resp = await self.http.post(url, params=params, headers=headers)
        try:
            body = resp.json()
        except Exception:
            raise TsnError(f"登录返回非 JSON（HTTP {resp.status_code}）", resp.status_code)
        if "access_token" not in body:
            message = str(body.get("msg") or body.get("message") or body)
            if "验证码" in message:
                raise TsnError("学校要求图形验证码，这条接口走不通", 1001)
            raise TsnError(message, int(body.get("code") or 0))
        return body

    # ------------------------------------------------------------------ 接口
    async def get_login_user_info(self) -> Dict[str, Any]:
        return await self._get("getLoginUserInfo", {})

    async def sum_exercise_record(self) -> Dict[str, Any]:
        return await self._get("sumExerciseRecord", {})

    async def statistics_exercise_record(self) -> Dict[str, Any]:
        return await self._get("statisticsExerciseRecord", {})

    async def list_exercise_record(self, status: int = 1, date: str = "", page: int = 1) -> Dict[str, Any]:
        return await self._get("listExerciseRecord",
                               {"status": status, "date": date, "datePageIndex": page})

    async def get_exercise_record(self, record_id: str) -> Dict[str, Any]:
        return await self._get("getExerciseRecord", {"exerciseRecordId": record_id})

    async def get_exercise_setting(self, run_type: int, longitude: float, latitude: float) -> Dict[str, Any]:
        params = self.v2_base
        params.update({"runType": run_type, "longitude": longitude, "latitude": latitude})
        return await self._get_encrypted("getExerciseSetting", params)

    async def get_exercise_start_time(self, identify: str) -> Dict[str, Any]:
        return await self._get("getExerciseStartTime", {"identify": identify})

    async def get_exercise_explanation(self) -> Dict[str, Any]:
        return await self._get("getExerciseExplanation", {})

    async def list_face_images(self, bas_user_id: str) -> List[Dict[str, Any]]:
        return await self._get("listBasUserImageFace", {"basUserId": bas_user_id}) or []

    async def add_exercise_record(self, **kwargs: Any):
        params = self.v2_base
        params.update(kwargs)
        timestamp = str(int(time.time() * 1000))
        enc = self._enc_params(params, timestamp, quote=True)
        return await self._post("addExerciseRecord", enc, timestamp)

    async def upload_running_face(
        self,
        face_bytes: bytes,
        *,
        identify: str,
        coordinates: str,
        run_type: int,
        face_type: int,
    ) -> Any:
        url = build_url(self.cloud_url, "exerciseRunningFace")
        timestamp = str(int(time.time() * 1000))
        data = {
            "identify": identify,
            "type": str(face_type),
            "runType": str(run_type),
            "coordinates": coordinates,
            "timeStamp": timestamp,
            "exception": "0",
            "environment": build_environment(self.device_id, self.abis),
        }
        params = self.v2_base
        params.update(data)
        session_key = md5(f"{self.token}{timestamp}")[0:16]
        session_aes = AESCrypto(session_key, None, ecb=True)
        merged = dict(params)
        merged["v"] = session_aes.encrypt(APP_SIGN_HASH)
        ordered = {k: merged[k] for k in sorted(merged.keys())}
        param = session_aes.encrypt(json.dumps(ordered, separators=(",", ":")))
        key = rsa_encrypt_b64(session_key.encode())
        headers = self.headers
        headers["sign"] = self._face_sign({"key": key, "param": param}, timestamp)
        headers["timestamp"] = timestamp
        headers["Authorization"] = f"Bearer {self.token}"
        files = {
            "key": (None, key.encode(), "multipart/form-data; charset=utf-8"),
            "param": (None, param.encode(), "multipart/form-data; charset=utf-8"),
            "file": ("file.jpg", face_bytes, "image/png"),
        }
        resp = await self.http.post(url, files=files, headers=headers)
        payload = resp.json()
        if resp.status_code == 200 and payload.get("code") == 0:
            return payload.get("data")
        raise TsnError(str(payload.get("msg") or payload), int(payload.get("code") or resp.status_code))
