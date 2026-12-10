"""SQLite 存储：账号、任务、设置、会话。

只依赖标准库 sqlite3，一条连接一个事务，够用且好部署。
"""
from __future__ import annotations

import json
import sqlite3
import time
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
    id           TEXT PRIMARY KEY,
    alias        TEXT NOT NULL UNIQUE,
    username     TEXT NOT NULL,
    secret       TEXT NOT NULL,          -- 加密后的密码
    school_code  TEXT NOT NULL,
    student_name TEXT DEFAULT '',
    uid          TEXT DEFAULT '',
    enabled      INTEGER DEFAULT 1,
    run_type     TEXT DEFAULT 'sun',
    run_km       REAL DEFAULT 2.0,
    schedule_time TEXT DEFAULT '',       -- 空则用全局
    use_history_path INTEGER DEFAULT 1,
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS jobs (
    id         TEXT PRIMARY KEY,
    account_id TEXT NOT NULL,
    trigger    TEXT DEFAULT 'manual',    -- manual / schedule
    status     TEXT DEFAULT 'pending',   -- pending / running / success / failed
    created_at TEXT NOT NULL,
    started_at TEXT DEFAULT '',
    ended_at   TEXT DEFAULT '',
    result     TEXT DEFAULT '',          -- JSON
    error      TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token      TEXT PRIMARY KEY,
    created_at TEXT NOT NULL
);
"""


def now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(config.DB_PATH, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


def init_db() -> None:
    with _connect() as conn:
        conn.executescript(SCHEMA)
        for key, value in config.DEFAULT_SETTINGS.items():
            conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)",
                         (key, json.dumps(value)))


# ------------------------------------------------------------------ 设置
def get_settings() -> Dict[str, Any]:
    with _connect() as conn:
        rows = conn.execute("SELECT key, value FROM settings").fetchall()
    data = dict(config.DEFAULT_SETTINGS)
    for row in rows:
        try:
            data[row["key"]] = json.loads(row["value"])
        except Exception:
            data[row["key"]] = row["value"]
    return data


def update_settings(patch: Dict[str, Any]) -> Dict[str, Any]:
    with _connect() as conn:
        for key, value in patch.items():
            if key not in config.DEFAULT_SETTINGS:
                continue
            conn.execute("INSERT INTO settings(key, value) VALUES(?, ?) "
                         "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (key, json.dumps(value)))
    return get_settings()


# ------------------------------------------------------------------ 账号
def _row_to_account(row: sqlite3.Row) -> Dict[str, Any]:
    return {
        "id": row["id"],
        "alias": row["alias"],
        "username": row["username"],
        "school_code": row["school_code"],
        "student_name": row["student_name"],
        "uid": row["uid"],
        "enabled": bool(row["enabled"]),
        "run_type": row["run_type"],
        "run_km": row["run_km"],
        "schedule_time": row["schedule_time"],
        "use_history_path": bool(row["use_history_path"]),
        "created_at": row["created_at"],
        "updated_at": row["updated_at"],
        "secret": row["secret"],
    }


def list_accounts() -> List[Dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM accounts ORDER BY created_at").fetchall()
    return [_row_to_account(r) for r in rows]


def get_account(account_id: str) -> Optional[Dict[str, Any]]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
    return _row_to_account(row) if row else None


def get_account_by_alias(alias: str) -> Optional[Dict[str, Any]]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM accounts WHERE alias=?", (alias.strip(),)).fetchone()
    return _row_to_account(row) if row else None


def create_account(*, alias: str, username: str, secret: str, school_code: str,
                   student_name: str = "", uid: str = "", run_type: str = "sun",
                   run_km: float = 2.0) -> Dict[str, Any]:
    account_id = uuid.uuid4().hex[:12]
    ts = now_iso()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO accounts(id, alias, username, secret, school_code, student_name, uid,"
            " run_type, run_km, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (account_id, alias, username, secret, school_code, student_name, uid,
             run_type, run_km, ts, ts))
    return get_account(account_id)


def update_account(account_id: str, patch: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    allowed = {"alias", "secret", "student_name", "uid", "enabled", "run_type",
               "run_km", "schedule_time", "use_history_path"}
    fields = {k: v for k, v in patch.items() if k in allowed}
    if fields:
        sets = ", ".join(f"{k}=?" for k in fields)
        with _connect() as conn:
            conn.execute(f"UPDATE accounts SET {sets}, updated_at=? WHERE id=?",
                         (*fields.values(), now_iso(), account_id))
    return get_account(account_id)


def delete_account(account_id: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM jobs WHERE account_id=?", (account_id,))
        conn.execute("DELETE FROM accounts WHERE id=?", (account_id,))


# ------------------------------------------------------------------ 任务
def create_job(account_id: str, trigger: str = "manual") -> Dict[str, Any]:
    job_id = uuid.uuid4().hex[:12]
    with _connect() as conn:
        conn.execute("INSERT INTO jobs(id, account_id, trigger, status, created_at)"
                     " VALUES(?,?,?,?,?)", (job_id, account_id, trigger, "pending", now_iso()))
    return get_job(job_id)


def _row_to_job(row: sqlite3.Row) -> Dict[str, Any]:
    result = None
    if row["result"]:
        try:
            result = json.loads(row["result"])
        except Exception:
            result = None
    return {
        "id": row["id"], "account_id": row["account_id"], "trigger": row["trigger"],
        "status": row["status"], "created_at": row["created_at"],
        "started_at": row["started_at"], "ended_at": row["ended_at"],
        "result": result, "error": row["error"],
    }


def get_job(job_id: str) -> Optional[Dict[str, Any]]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
    return _row_to_job(row) if row else None


def list_jobs(limit: int = 50, account_id: Optional[str] = None) -> List[Dict[str, Any]]:
    sql = "SELECT * FROM jobs"
    args: tuple = ()
    if account_id:
        sql += " WHERE account_id=?"
        args = (account_id,)
    sql += " ORDER BY created_at DESC LIMIT ?"
    args += (limit,)
    with _connect() as conn:
        rows = conn.execute(sql, args).fetchall()
    return [_row_to_job(r) for r in rows]


def claim_next_job() -> Optional[Dict[str, Any]]:
    """原子取一个待执行任务，避免并发重复消费。"""
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM jobs WHERE status='pending'"
                           " ORDER BY created_at LIMIT 1").fetchone()
        if not row:
            conn.execute("COMMIT")
            return None
        conn.execute("UPDATE jobs SET status='running', started_at=? WHERE id=?",
                     (now_iso(), row["id"]))
        conn.execute("COMMIT")
    return get_job(row["id"])


def finish_job(job_id: str, *, ok: bool, result: Optional[Dict[str, Any]] = None,
               error: str = "") -> None:
    with _connect() as conn:
        conn.execute("UPDATE jobs SET status=?, ended_at=?, result=?, error=? WHERE id=?",
                     ("success" if ok else "failed", now_iso(),
                      json.dumps(result or {}, ensure_ascii=False), error, job_id))


def account_last_job(account_id: str) -> Optional[Dict[str, Any]]:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM jobs WHERE account_id=?"
                           " ORDER BY created_at DESC LIMIT 1", (account_id,)).fetchone()
    return _row_to_job(row) if row else None


def suffixed_alias(base: str) -> str:
    """重名时自动加 #2、#3。"""
    base = (base or "账号").strip() or "账号"
    if not get_account_by_alias(base):
        return base
    index = 2
    while get_account_by_alias(f"{base}#{index}"):
        index += 1
    return f"{base}#{index}"


# ------------------------------------------------------------------ 会话
def create_session() -> str:
    token = uuid.uuid4().hex + uuid.uuid4().hex
    with _connect() as conn:
        conn.execute("INSERT INTO sessions(token, created_at) VALUES(?,?)", (token, now_iso()))
    return token


def valid_session(token: str) -> bool:
    if not token:
        return False
    with _connect() as conn:
        row = conn.execute("SELECT token FROM sessions WHERE token=?", (token,)).fetchone()
    return row is not None


def drop_session(token: str) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM sessions WHERE token=?", (token,))
