"""服务端接口测试：用 TestClient + 本地模拟体适能服务端，全程不联网。

跑法：python tests/test_api.py
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "tests"))

DATA = Path(tempfile.mkdtemp())
os.environ["TSN_DATA_DIR"] = str(DATA)
os.environ["TSN_ADMIN_PASSWORD"] = "test-pass"
os.environ["TSN_CREDENTIAL_KEY"] = "unit-test-key"

from fastapi.testclient import TestClient  # noqa: E402

from app import config, db, worker  # noqa: E402
from app.main import app  # noqa: E402
from mock_tsn import MockTSN  # noqa: E402

passed = []


def check(name: str, ok: bool, detail: str = "") -> None:
    print(f"  {'✅' if ok else '❌'} {name}{('  ' + detail) if detail else ''}")
    passed.append(ok)


def main() -> None:
    mock = MockTSN().start()
    print("mock tsn:", mock.base_url)

    # 把学校入口指到本地模拟服务端
    from tsn_core import swun
    swun.CLOUD_URL = mock.base_url
    config.DEFAULT_SETTINGS["timeout"] = 10

    db.init_db()
    db.update_settings({"scheduler_enabled": False})  # 测试期间不让调度器插任务

    client = TestClient(app)
    with client:
        # 未登录
        r = client.get("/api/accounts")
        check("未登录被拦", r.status_code == 401)

        # 登录
        r = client.post("/api/login", json={"password": "wrong"})
        check("密码错被拒", r.status_code == 401)
        r = client.post("/api/login", json={"password": "test-pass"})
        check("登录成功", r.status_code == 200)

        # 添加账号（模拟服务端接受 20230001 / mock123456）
        r = client.post("/api/accounts", json={"username": "20230001", "password": "mock123456"})
        check("添加账号", r.status_code == 200 and r.json()["account"]["alias"], r.text[:80])
        account = r.json().get("account", {})
        account_id = account.get("id")

        r = client.post("/api/accounts", json={"username": "20230001", "password": "bad"})
        check("密码错不添加", r.status_code == 400)

        # 列表
        r = client.get("/api/accounts")
        accounts = r.json()["accounts"]
        check("账号列表", len(accounts) == 1)
        check("密码不回传", "secret" not in accounts[0])

        # 改设置
        r = client.patch(f"/api/accounts/{account_id}", json={"run_km": 2.5, "run_type": "sun", "enabled": False})
        check("改账号设置", r.status_code == 200 and abs(r.json()["account"]["run_km"] - 2.5) < 0.001)
        client.patch(f"/api/accounts/{account_id}", json={"enabled": True})

        # 全局设置
        r = client.put("/api/settings", json={"initial_time": "07:00", "run_km": 2.2,
                                             "simulate_wait": False})
        check("改全局设置", r.json()["settings"]["initial_time"] == "07:00")

        # 手动跑一次：走真实队列，让 worker 执行，轮询结果
        import time as _time
        r = client.post(f"/api/accounts/{account_id}/run")
        check("任务入队", r.status_code == 200 and r.json()["job"]["status"] == "pending")
        job_id = r.json()["job"]["id"]
        done = {}
        for _ in range(60):
            done = client.get(f"/api/jobs/{job_id}").json()
            if done.get("status") in ("success", "failed"):
                break
            _time.sleep(0.5)
        check("任务执行完成", done.get("status") in ("success", "failed"),
              f"status={done.get('status')} err={str(done.get('error'))[:80]}")
        check("任务成功", done.get("status") == "success", str(done.get("error"))[:120])
        if done.get("status") == "success":
            res = done["result"] or {}
            check("结果含距离/步数", bool(res.get("distance_km")) and bool(res.get("steps")),
                  f"{res.get('distance_km')}km {res.get('steps')}步")
            check("服务端判定合格", (res.get("verdict") or {}).get("sportStatus") == "1",
                  str(res.get("verdict")))

        # 任务列表
        r = client.get("/api/jobs")
        check("任务列表", len(r.json()["jobs"]) >= 1)

        # 概览
        r = client.get("/api/overview")
        check("概览统计", r.json()["accounts"] == 1)

        # 服务端记录查询
        r = client.get(f"/api/accounts/{account_id}/records")
        check("查服务端记录", r.status_code == 200)

        # 删除
        r = client.delete(f"/api/accounts/{account_id}")
        check("删除账号", r.status_code == 200 and not db.list_accounts())

        # 登出
        r = client.post("/api/logout")
        check("登出", r.status_code == 200)
        r = client.get("/api/accounts")
        check("登出后失效", r.status_code == 401)

    mock.stop()
    print()
    if all(passed):
        print(f"✅ 接口测试全部通过（{len(passed)} 项）")
    else:
        raise SystemExit(f"❌ {passed.count(False)} 项失败")


if __name__ == "__main__":
    main()
