"""FastAPI 应用：管理台 + JSON API。"""
from __future__ import annotations

import asyncio
import hmac
import secrets
from contextlib import asynccontextmanager
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Optional

from fastapi import Body, Cookie, Depends, FastAPI, HTTPException, Response
from fastapi.responses import HTMLResponse, JSONResponse

from tsn_core import swun
from tsn_core.sdk import TsnClient
from tsn_core.service import RUN_TYPE_LABEL, RunError

from . import config, db, secretbox
from .scheduler import due_accounts, scheduler_loop, slots_for
from .worker import Runner, build_account, fetch_records

TEMPLATE = Path(__file__).resolve().parent / "templates" / "index.html"
runner = Runner()


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    tasks = [asyncio.create_task(runner.worker_loop()),
             asyncio.create_task(scheduler_loop())]
    if not config.ADMIN_PASSWORD:
        print(f"\n=== 管理台密码（未通过环境变量设置，本次随机生成）: {config.admin_password()} ===\n")
    try:
        yield
    finally:
        for task in tasks:
            task.cancel()


app = FastAPI(title="TSN Run Service", lifespan=lifespan)


# ------------------------------------------------------------------ 鉴权
def require_session(session: Optional[str] = Cookie(default=None, alias="tsn_session")) -> str:
    if not db.valid_session(session or ""):
        raise HTTPException(status_code=401, detail="未登录")
    return session or ""


@app.post("/api/login")
async def login(payload: Dict[str, str] = Body(...), response: Response = None):
    password = str(payload.get("password") or "")
    expected = config.admin_password()
    if not hmac.compare_digest(password, expected):
        raise HTTPException(status_code=401, detail="密码不对")
    token = db.create_session()
    response = JSONResponse({"ok": True})
    response.set_cookie("tsn_session", token, httponly=True, samesite="lax", max_age=7 * 24 * 3600)
    return response


@app.post("/api/logout")
async def logout(session: str = Depends(require_session)):
    db.drop_session(session)
    response = JSONResponse({"ok": True})
    response.delete_cookie("tsn_session")
    return response


# ------------------------------------------------------------------ 账号
@app.get("/api/accounts")
async def api_accounts(_: str = Depends(require_session)):
    settings = db.get_settings()
    items = []
    for account in db.list_accounts():
        last = db.account_last_job(account["id"])
        account.pop("secret", None)
        account["last_job"] = last
        account["next_slots"] = [s.strftime("%H:%M") for s in slots_for(account, settings, date.today())[:4]]
        items.append(account)
    return {"accounts": items}


@app.post("/api/accounts")
async def api_create_account(payload: Dict[str, Any] = Body(...), _: str = Depends(require_session)):
    username = str(payload.get("username") or "").strip()
    password = str(payload.get("password") or "")
    if not username or not password:
        raise HTTPException(status_code=400, detail="学号和密码都要填")

    settings = db.get_settings()
    client = TsnClient(school_code=swun.SCHOOL_CODE, cloud_url=swun.CLOUD_URL,
                       open_id=swun.OPEN_ID,
                       device_id=__import__("uuid").uuid4().hex,
                       timeout=float(settings.get("timeout", 25)), verify_ssl=False)
    try:
        tokens = await client.login_with_password(username, password)
        client.set_token(tokens["access_token"])
        info = await client.get_login_user_info()
    except Exception as exc:
        await client.close()
        raise HTTPException(status_code=400, detail=f"登录失败：{exc}")
    await client.close()

    student_name = str(info.get("nickName") or "")
    alias = str(payload.get("alias") or "").strip() or student_name or username
    alias = db.suffixed_alias(alias)
    account = db.create_account(
        alias=alias, username=str(info.get("userName") or username),
        secret=secretbox.encrypt(password), school_code=swun.SCHOOL_CODE,
        student_name=student_name, uid=str(info.get("basUserId") or info.get("id") or ""),
        run_type=str(payload.get("run_type") or settings.get("run_type", "sun")),
        run_km=float(payload.get("run_km") or settings.get("run_km", 2.0)),
    )
    account.pop("secret", None)
    return {"ok": True, "account": account}


@app.patch("/api/accounts/{account_id}")
async def api_update_account(account_id: str, payload: Dict[str, Any] = Body(...),
                             _: str = Depends(require_session)):
    account = db.get_account(account_id)
    if not account:
        raise HTTPException(status_code=404, detail="账号不存在")
    patch: Dict[str, Any] = {}
    for key in ("alias", "run_type", "run_km", "schedule_time", "enabled", "use_history_path"):
        if key in payload:
            patch[key] = payload[key]
    if "password" in payload and payload["password"]:
        patch["secret"] = secretbox.encrypt(str(payload["password"]))
    if "run_km" in patch:
        patch["run_km"] = float(patch["run_km"])
    if "enabled" in patch:
        patch["enabled"] = 1 if patch["enabled"] else 0
    if "use_history_path" in patch:
        patch["use_history_path"] = 1 if patch["use_history_path"] else 0
    updated = db.update_account(account_id, patch)
    if updated:
        updated.pop("secret", None)
    return {"ok": True, "account": updated}


@app.delete("/api/accounts/{account_id}")
async def api_delete_account(account_id: str, _: str = Depends(require_session)):
    db.delete_account(account_id)
    return {"ok": True}


@app.post("/api/accounts/{account_id}/run")
async def api_run_account(account_id: str, _: str = Depends(require_session)):
    account = db.get_account(account_id)
    if not account:
        raise HTTPException(status_code=404, detail="账号不存在")
    job = db.create_job(account_id, trigger="manual")
    runner.notify()
    return {"ok": True, "job": job}


@app.get("/api/accounts/{account_id}/records")
async def api_account_records(account_id: str, _: str = Depends(require_session)):
    return await fetch_records(account_id)


# ------------------------------------------------------------------ 任务
@app.get("/api/jobs")
async def api_jobs(limit: int = 50, account_id: Optional[str] = None,
                   _: str = Depends(require_session)):
    return {"jobs": db.list_jobs(limit=limit, account_id=account_id)}


@app.get("/api/jobs/{job_id}")
async def api_job(job_id: str, _: str = Depends(require_session)):
    job = db.get_job(job_id)
    if not job:
        raise HTTPException(status_code=404, detail="任务不存在")
    return job


# ------------------------------------------------------------------ 设置与状态
@app.get("/api/settings")
async def api_settings(_: str = Depends(require_session)):
    return {"settings": db.get_settings(), "school": swun.profile(),
            "run_types": RUN_TYPE_LABEL}


@app.put("/api/settings")
async def api_update_settings(payload: Dict[str, Any] = Body(...),
                              _: str = Depends(require_session)):
    return {"settings": db.update_settings(payload)}


@app.get("/api/overview")
async def api_overview(_: str = Depends(require_session)):
    accounts = db.list_accounts()
    jobs = db.list_jobs(limit=200)
    today = date.today().isoformat()
    today_jobs = [j for j in jobs if str(j.get("created_at", "")).startswith(today)]
    return {
        "accounts": len(accounts),
        "enabled": sum(1 for a in accounts if a.get("enabled")),
        "today_success": sum(1 for j in today_jobs if j["status"] == "success"),
        "today_failed": sum(1 for j in today_jobs if j["status"] == "failed"),
        "today_pending": sum(1 for j in today_jobs if j["status"] in ("pending", "running")),
        "due_now": len(due_accounts()),
        "now": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


@app.get("/api/health")
async def api_health():
    return {"ok": True}


@app.get("/", response_class=HTMLResponse)
async def index():
    return TEMPLATE.read_text(encoding="utf-8")
