"""给 nginx 加一个子路径反向代理（默认 /tsn/ -> 127.0.0.1:18099）。

幂等：已经有这段配置就跳过。改之前会备份站点文件，改完 `nginx -t` 不通过就自动回滚。

用法：
    set TSN_DEPLOY_HOST=1.2.3.4
    set TSN_DEPLOY_PWD=密码
    python deploy/setup_nginx.py
可选项：
    TSN_NGINX_SITE    要改的站点文件，默认 /etc/nginx/sites-enabled/blog
    TSN_NGINX_PATH    对外路径，默认 /tsn/
    TSN_NGINX_PORT    反代到的本地端口，默认 18099
"""
from __future__ import annotations

import os
import sys
import time

import paramiko

HOST = os.getenv("TSN_DEPLOY_HOST", "")
USER = os.getenv("TSN_DEPLOY_USER", "root")
PWD = os.getenv("TSN_DEPLOY_PWD", "")
SITE = os.getenv("TSN_NGINX_SITE", "/etc/nginx/sites-enabled/blog")
PATH = os.getenv("TSN_NGINX_PATH", "/tsn/")
PORT = os.getenv("TSN_NGINX_PORT", "18099")

BLOCK = f"""
    # tsn-run-service（体适能校园跑）
    location {PATH} {{
        proxy_pass http://127.0.0.1:{PORT}/;
        proxy_http_version 1.1;
        proxy_set_header Host $host;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Prefix {PATH.rstrip('/')};
        proxy_read_timeout 120s;
    }}
"""


def main() -> None:
    if not HOST or not PWD:
        raise SystemExit("需要 TSN_DEPLOY_HOST / TSN_DEPLOY_PWD")

    client = paramiko.SSHClient()
    client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    client.connect(HOST, username=USER, password=PWD, timeout=30,
                   banner_timeout=40, auth_timeout=60, look_for_keys=False, allow_agent=False)

    def run(cmd: str, timeout: int = 120) -> str:
        _, out, err = client.exec_command(cmd, timeout=timeout)
        text = out.read().decode(errors="replace")
        code = out.channel.recv_exit_status()
        if code != 0:
            raise RuntimeError(f"命令失败({code}): {cmd}\n{err.read().decode(errors='replace')[:400]}")
        return text

    try:
        existing = run(f"cat {SITE}")
        if f"location {PATH}" in existing:
            print(f"nginx 里已经有 location {PATH}，跳过")
        else:
            stamp = time.strftime("%Y%m%d%H%M%S")
            backup_dir = "/etc/nginx/backups"
            run(f"mkdir -p {backup_dir}")
            backup = f"{backup_dir}/{os.path.basename(SITE)}.bak-{stamp}"
            run(f"cp {SITE} {backup}")
            print(f"已备份: {backup}")
            # 插到第一个 location 前面，保持缩进
            marker = "    location "
            index = existing.find(marker)
            if index < 0:
                raise SystemExit("站点里找不到 location 块，放弃自动插入")
            patched = existing[:index] + BLOCK.lstrip("\n") + "\n" + existing[index:]
            with client.open_sftp().open(SITE, "w") as fh:
                fh.write(patched)
            print(f"已写入 location {PATH} -> 127.0.0.1:{PORT}")
            test = run("nginx -t 2>&1 || true")
            print(test.strip())
            if "successful" not in test:
                run(f"cp {backup} {SITE}")
                raise SystemExit("nginx -t 未通过，已回滚")
            run("systemctl reload nginx")
            print("nginx 已 reload")

        print("\n自检：")
        print(run(f"curl -s -m 5 http://127.0.0.1{PATH}api/health"))
        print(f"\n对外地址：http://{HOST}{PATH}")
    finally:
        client.close()


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"失败: {type(exc).__name__}: {exc}", file=sys.stderr)
        raise SystemExit(1)
