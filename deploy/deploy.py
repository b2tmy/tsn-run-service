"""部署到远程 Ubuntu 服务器（SSH + SFTP）。

用法（本地执行）：

    set TSN_DEPLOY_HOST=1.2.3.4
    set TSN_DEPLOY_USER=root
    set TSN_DEPLOY_PWD=密码
    python deploy/deploy.py

可选项：
    TSN_DEPLOY_DIR   远端安装目录，默认 /opt/tsn-run-service
    TSN_DEPLOY_PORT  服务端口，默认 8099
    TSN_ADMIN_PASSWORD 管理台密码；不给则用远端 .env 里已有的，没有就随机生成
    TSN_SERVICE_NAME systemd 服务名，默认 tsn-run

脚本是幂等的：重复跑会覆盖代码、保留远端 data/ 目录和 .env 里的密钥。
"""
from __future__ import annotations

import os
import posixpath
import secrets
import sys
import tarfile
import time
from pathlib import Path

import paramiko

ROOT = Path(__file__).resolve().parent.parent
HOST = os.getenv("TSN_DEPLOY_HOST", "")
USER = os.getenv("TSN_DEPLOY_USER", "root")
PWD = os.getenv("TSN_DEPLOY_PWD", "")
REMOTE_DIR = os.getenv("TSN_DEPLOY_DIR", "/opt/tsn-run-service")
PORT = os.getenv("TSN_DEPLOY_PORT", "8099")
SERVICE = os.getenv("TSN_SERVICE_NAME", "tsn-run")
SKIP_DIRS = {".git", "data", "__pycache__", ".venv", "dist"}


def log(msg: str) -> None:
    print(msg, flush=True)


def make_tarball() -> Path:
    out = ROOT / "deploy" / "tsn-service.tar.gz"
    out.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(out, "w:gz") as tar:
        for path in ROOT.rglob("*"):
            rel = path.relative_to(ROOT)
            if any(part in SKIP_DIRS for part in rel.parts):
                continue
            if path.name.endswith(".pyc") or path.name == "tsn-service.tar.gz":
                continue
            tar.add(path, arcname=rel.as_posix())
    return out


class Remote:
    def __init__(self) -> None:
        self.client = paramiko.SSHClient()
        self.client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
        self.client.connect(HOST, username=USER, password=PWD, timeout=25,
                            banner_timeout=25, auth_timeout=25)
        self.sftp = self.client.open_sftp()

    def run(self, cmd: str, timeout: int = 600, quiet: bool = False) -> str:
        if not quiet:
            log(f"  $ {cmd}")
        stdin, stdout, stderr = self.client.exec_command(cmd, timeout=timeout, get_pty=False)
        out = stdout.read().decode(errors="replace")
        err = stderr.read().decode(errors="replace")
        code = stdout.channel.recv_exit_status()
        if code != 0:
            tail = (err or out).strip().splitlines()[-8:]
            raise RuntimeError(f"命令失败({code}): {cmd}\n" + "\n".join(tail))
        return out

    def upload(self, local: Path, remote: str) -> None:
        self.sftp.put(str(local), remote)

    def read_file(self, path: str) -> str:
        try:
            with self.sftp.open(path) as f:
                return f.read().decode(errors="replace")
        except IOError:
            return ""

    def write_file(self, path: str, content: str) -> None:
        with self.sftp.open(path, "w") as f:
            f.write(content)

    def close(self) -> None:
        try:
            self.sftp.close()
        finally:
            self.client.close()


def main() -> None:
    if not HOST or not PWD:
        raise SystemExit("需要 TSN_DEPLOY_HOST / TSN_DEPLOY_PWD")

    log(f"[1/6] 打包 {ROOT}")
    tarball = make_tarball()
    log(f"      {tarball.name}  {tarball.stat().st_size / 1024:.0f} KB")

    remote = Remote()
    try:
        log(f"[2/6] 上传到 {HOST}:{REMOTE_DIR}")
        remote.run(f"mkdir -p {REMOTE_DIR}", quiet=True)
        remote.upload(tarball, "/tmp/tsn-service.tar.gz")
        # 保留远端 data/ 和 .env：只覆盖代码
        remote.run(
            f"cd {REMOTE_DIR} && "
            f"( [ -d data ] && mv data /tmp/tsn-data-keep || true ) && "
            f"( [ -f .env ] && cp .env /tmp/tsn-env-keep || true )",
            quiet=True)
        remote.run(f"cd {REMOTE_DIR} && rm -rf app tsn_core tests deploy run.py requirements.txt README.md .gitignore docs", quiet=True)
        remote.run(f"tar xzf /tmp/tsn-service.tar.gz -C {REMOTE_DIR}")
        remote.run(
            f"cd {REMOTE_DIR} && "
            f"( [ -d /tmp/tsn-data-keep ] && mv /tmp/tsn-data-keep data || true ) && "
            f"( [ -f /tmp/tsn-env-keep ] && cp /tmp/tsn-env-keep .env || true )",
            quiet=True)

        log("[3/6] 检查 python 环境")
        remote.run("python3 -V")
        remote.run("dpkg -l | grep -q python3-venv || apt-get install -y -qq python3-venv python3-pip",
                   timeout=600)

        log("[4/6] 建虚拟环境并装依赖")
        if remote.run(f"test -d {REMOTE_DIR}/.venv && echo yes || echo no", quiet=True).strip() != "yes":
            remote.run(f"cd {REMOTE_DIR} && python3 -m venv .venv")
        remote.run(f"cd {REMOTE_DIR} && .venv/bin/pip install -q --upgrade pip", timeout=300)
        remote.run(f"cd {REMOTE_DIR} && .venv/bin/pip install -q -r requirements.txt", timeout=900)

        log("[5/6] 写配置与 systemd")
        env_text = remote.read_file(f"{REMOTE_DIR}/.env")
        existing = {}
        for line in env_text.splitlines():
            if "=" in line and not line.strip().startswith("#"):
                key, value = line.split("=", 1)
                existing[key.strip()] = value.strip()
        admin_pwd = os.getenv("TSN_ADMIN_PASSWORD") or existing.get("TSN_ADMIN_PASSWORD") or secrets.token_urlsafe(9)
        cred_key = existing.get("TSN_CREDENTIAL_KEY") or secrets.token_hex(32)
        remote.write_file(
            f"{REMOTE_DIR}/.env",
            "\n".join([
                f"TSN_ADMIN_PASSWORD={admin_pwd}",
                f"TSN_CREDENTIAL_KEY={cred_key}",
                "TSN_HOST=0.0.0.0",
                f"TSN_PORT={PORT}",
                "TSN_DATA_DIR=/opt/tsn-run-service/data",
                "",
            ]))

        unit = f"""[Unit]
Description=TSN campus-run service
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
WorkingDirectory={REMOTE_DIR}
EnvironmentFile={REMOTE_DIR}/.env
ExecStart={REMOTE_DIR}/.venv/bin/python run.py --host 0.0.0.0 --port {PORT}
Restart=always
RestartSec=5
StandardOutput=append:{REMOTE_DIR}/service.log
StandardError=append:{REMOTE_DIR}/service.log

[Install]
WantedBy=multi-user.target
"""
        remote.write_file("/etc/systemd/system/tsn-run.service", unit)
        remote.run("systemctl daemon-reload")
        remote.run(f"systemctl enable --now {SERVICE}", quiet=True)
        remote.run(f"systemctl restart {SERVICE}")

        log("[6/6] 等待启动并自检")
        for _ in range(20):
            time.sleep(1.5)
            try:
                out = remote.run(f"curl -s -m 3 http://127.0.0.1:{PORT}/api/health", quiet=True).strip()
            except RuntimeError:
                continue
            if '"ok"' in out:
                log(f"      健康检查: {out}")
                break
        else:
            out = remote.run(f"systemctl status {SERVICE} --no-pager | head -20", quiet=True)
            log("      启动失败，服务状态：\n" + out)
            log("      最近日志：\n" + remote.run(f"tail -30 {REMOTE_DIR}/service.log", quiet=True))
            raise SystemExit(1)

        log("")
        log(f"部署完成：http://{HOST}:{PORT}/")
        log(f"管理密码：{admin_pwd}")
        log(f"服务状态：systemctl status {SERVICE}")
        log(f"查看日志：journalctl -u {SERVICE} -f  或  tail -f {REMOTE_DIR}/service.log")
    finally:
        remote.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"部署失败: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1)
