"""本地模拟体适能服务端（含 RSA 密码校验），给服务端接口测试用。"""
from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from Crypto.Cipher import AES, PKCS1_v1_5
from Crypto.PublicKey import RSA

PASSWORD = "mock123456"
USERNAME = "20230001"
REFRESH = "mock-refresh-token"
RECORDS: dict = {}
STATE: dict = {"token": ""}

SETTING = {
    "identify": "mock-identify",
    "totalRange": 2.0,
    "step": 2000,
    "isStepRecursion": 1,
    "startQualifiedTime": 0,
    "endQualifiedTime": 20,
    "isStartFace": 0,
    "isEndFace": 0,
    "isMidwayFace": 0,
    "middleFaces": [],
    "limitSpeed": 8.0,
    "endStride": 1.4,
    "endLimitStepFrequency": 240,
    "userOpenDevelop": False,
    "geofence": json.dumps([{"latitude": 30.56, "longitude": 103.96, "radius": 900}]),
    "list": [
        {"id": 1, "latitude": 30.5620, "longitude": 103.9640, "content": "打卡点1", "sort": 1},
        {"id": 2, "latitude": 30.5642, "longitude": 103.9670, "content": "打卡点2", "sort": 2},
        {"id": 3, "latitude": 30.5601, "longitude": 103.9688, "content": "打卡点3", "sort": 3},
    ],
}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        return

    # ------------------------------------------------------------------
    def _send(self, body, status=200):
        data = json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json;charset=UTF-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _ts(self):
        return self.headers.get("timestamp") or str(int(time.time() * 1000))

    def _key(self, ts):
        return hashlib.md5(f"{STATE['token']}{ts}".encode()).hexdigest()[0:16].encode()

    def _decrypt_param(self, param, ts):
        # 客户端先 quote 了一次，httpx 又编码了一层；parse_qs 解掉外层后还剩一层，
        # 所以这里要再 unquote 一次才能 base64 解码。
        raw = base64.b64decode(urllib.parse.unquote(param))
        plain = AES.new(self._key(ts), AES.MODE_ECB).decrypt(raw)
        plain = plain[: -plain[-1]] if plain and plain[-1] <= 16 else plain
        return json.loads(plain.decode("utf-8", "replace"))

    def _encrypt(self, payload, ts):
        raw = json.dumps(payload, separators=(",", ":")).encode()
        pad = 16 - len(raw) % 16
        return base64.b64encode(AES.new(self._key(ts), AES.MODE_ECB).encrypt(raw + bytes([pad] * pad))).decode()

    # ------------------------------------------------------------------
    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length).decode("utf-8", "replace")

        if path.endswith("/auth/oauth/token"):
            params = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
            grant = (params.get("grant_type") or [""])[0]
            if grant == "password":
                enc = (params.get("password") or [""])[0]
                user = (params.get("username") or [""])[0]
                try:
                    plain = PKCS1_v1_5.new(self.server.private_key).decrypt(
                        base64.b64decode(enc), None).decode()
                except Exception:
                    return self._send({"code": 1, "msg": "解密失败", "data": "invalid_exception"}, 500)
                if user != USERNAME or plain != PASSWORD:
                    return self._send({"code": 1, "msg": "用户名或密码错误",
                                       "data": "invalid_exception"}, 426)
                STATE["token"] = "mock-access-" + str(int(time.time()))
                return self._send({"access_token": STATE["token"], "token_type": "bearer",
                                   "refresh_token": REFRESH, "expires_in": 86399,
                                   "scope": "server", "user_id": "1001"})
            if grant == "refresh_token":
                token = (params.get("refresh_token") or [""])[0]
                if token != REFRESH:
                    return self._send({"code": 1, "msg": f"Invalid refresh token: {token}",
                                       "data": "invalid_exception"}, 426)
                STATE["token"] = "mock-access-" + str(int(time.time()))
                return self._send({"access_token": STATE["token"], "token_type": "bearer",
                                   "refresh_token": REFRESH, "expires_in": 86399})
            return self._send({"code": 1, "msg": "unsupported"}, 400)

        if path.endswith("/addExerciseRecord"):
            form = urllib.parse.parse_qs(raw)
            param = (form.get("param") or [""])[0]
            try:
                data = self._decrypt_param(param, self._ts())
            except Exception as exc:
                return self._send({"code": 1, "msg": f"解码失败: {exc}"})
            points = json.loads(data.get("gitudeLatitude") or "[]")
            buckets = json.loads(data.get("stepNumbers") or "[]")
            distance = float(data.get("sportRange") or 0) * 1000
            elapsed = float(data.get("sportTime") or 0)
            steps = sum(buckets)
            env = data.get("environment") or {}
            ok = (elapsed <= SETTING["endQualifiedTime"] * 60
                  and distance >= SETTING["totalRange"] * 1000
                  and steps >= SETTING["step"]
                  and isinstance(env, dict) and env.get("oppo"))
            RECORDS["MOCK-REC"] = {"sportStatus": "1" if ok else "2",
                                   "remark": "模拟服务端：合格" if ok else "模拟服务端：不合格",
                                   "distance": distance, "steps": steps, "points": len(points)}
            return self._send({"code": 0, "msg": None, "data": {"ok": ok},
                               "exerciseRecordId": "MOCK-REC"})

        self._send({"code": 1, "msg": f"未实现: {path}"}, 404)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        ts = self._ts()

        if path.endswith("/getLoginUserInfo"):
            return self._send({"code": 0, "msg": None, "data": {
                "basUserId": "1001", "studentId": "20250001",
                "userName": USERNAME, "nickName": "模拟同学"}})
        if path.endswith("/sumExerciseRecord"):
            return self._send({"code": 0, "msg": None, "data": {
                "morningRun": {"isShow": "0", "succeed": 0, "sportType": "2"},
                "sunRun": {"isShow": "1", "succeed": 0, "sportType": "1", "runSportRange": "0.0"},
                "freedomRun": {"isShow": "0", "succeed": 0, "sportType": "0"}}})
        if path.endswith("/getSetting"):
            return self._send({"code": 0, "msg": None, "data": self._encrypt(SETTING, ts)})
        if path.endswith("/getExerciseStartTime"):
            return self._send({"code": 0, "msg": None,
                               "data": {"startTime": str(int(time.time() * 1000) - 700_000)}})
        if path.endswith("/getExerciseRecord"):
            rid = (urllib.parse.parse_qs(parsed.query).get("exerciseRecordId") or [""])[0]
            rec = RECORDS.get(rid)
            if not rec:
                return self._send({"code": 1, "msg": "记录不存在"})
            return self._send({"code": 0, "msg": None, "data": rec})
        if path.endswith("/listExerciseRecord"):
            return self._send({"code": 0, "msg": None,
                               "data": {"dates": [], "records": []}})
        if path.endswith("/listBasUserImageFace"):
            return self._send({"code": 0, "msg": None, "data": []})
        self._send({"code": 1, "msg": f"未实现: {path}"}, 404)


class MockTSN:
    def __init__(self):
        self.key = RSA.generate(2048)
        self.public_key_b64 = base64.b64encode(
            self.key.publickey().export_key(format="DER")).decode()
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.private_key = self.key
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}/"

    def start(self) -> "MockTSN":
        import tsn_core.crypto as crypto
        crypto.APP_RSA_PUBLIC_KEY = self.public_key_b64
        self.thread.start()
        return self

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()
