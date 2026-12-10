"""体适能校园跑服务 —— 配置。"""
from __future__ import annotations

import os
import secrets
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.getenv("TSN_DATA_DIR") or (BASE_DIR / "data"))
DATA_DIR.mkdir(parents=True, exist_ok=True)

DB_PATH = DATA_DIR / "service.db"

# 管理台登录密码；不设则首次启动生成并打印
ADMIN_PASSWORD = os.getenv("TSN_ADMIN_PASSWORD") or ""

# 账号密码落库时的加密密钥（32 字节 hex 或任意字符串，内部再派生）
CREDENTIAL_KEY = os.getenv("TSN_CREDENTIAL_KEY") or ""

HOST = os.getenv("TSN_HOST", "127.0.0.1")
PORT = int(os.getenv("TSN_PORT", "18099"))

DEFAULT_SETTINGS = {
    "scheduler_enabled": True,
    "initial_time": "06:30",
    "random_offset_minutes": 10,
    "retry_interval_minutes": 10,
    "retry_count": 3,
    "fallback_times_csv": "12:30,18:30",
    "run_type": "sun",
    "run_km": 2.0,
    "simulate_wait": True,
    "max_wait_seconds": 1200,
    "path_shape": "oval",
    "path_radius_m": 130,
    "campus_lon": 103.965939,
    "campus_lat": 30.562634,
}

_runtime_password: str = ""


def admin_password() -> str:
    """返回管理台密码；没配就生成一次并提示。"""
    global _runtime_password
    if ADMIN_PASSWORD:
        return ADMIN_PASSWORD
    if not _runtime_password:
        _runtime_password = secrets.token_urlsafe(9)
    return _runtime_password


def credential_key() -> bytes:
    """凭证加密密钥。没配则用固定默认值（并在启动时警告）。"""
    raw = CREDENTIAL_KEY or "tsn-service-default-key-change-me"
    import hashlib

    return hashlib.sha256(raw.encode()).digest()
