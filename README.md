# 体适能校园跑服务

一个挂着就能跑的小服务：加一次账号，之后每天自己去跑，跑完能在网页上看次数、看提交结果、改参数。

FastAPI + SQLite，一个进程把 web、调度、执行都包了，不用装数据库也不用容器。

![概览](docs/preview-overview.png)

![账号](docs/preview-accounts.png)

## 跑起来

```bash
pip install -r requirements.txt
python run.py
```

开在 `http://127.0.0.1:18099/`。第一次启动日志里会打印一个管理密码：

```
=== 管理台密码（未通过环境变量设置，本次随机生成）: xxxxxxxx ===
```

想固定就设 `TSN_ADMIN_PASSWORD`。其它能设的：`TSN_PORT`、`TSN_HOST`、`TSN_DATA_DIR`、`TSN_CREDENTIAL_KEY`（账号密码的加密密钥，换了已存的密码要重加）。

## 部署到服务器

`deploy/` 里两个脚本，依赖 paramiko：

```bash
set TSN_DEPLOY_HOST=1.2.3.4
set TSN_DEPLOY_PWD=服务器密码

python deploy/deploy.py        # 装到 /opt/tsn-run-service，建 venv、装依赖、配 systemd、自检
python deploy/setup_nginx.py   # nginx 上加 location /tsn/ -> 127.0.0.1:18099
```

`deploy.py` 会保留远端的 `data/` 和 `.env`，重复部署不丢账号和密钥。

`setup_nginx.py` 备份到 `/etc/nginx/backups/`。别放在 `sites-enabled/` 下——nginx 会把备份也当配置加载，报 duplicate default server。`nginx -t` 不过会自动回滚。

前端请求用的是相对路径，挂子路径下不用改后端，也不用配 root_path。

## 加账号

账号页填学号和密码，点「登录并添加」。会先真登一次，成功才存，备注拿服务端返回的姓名，重名自动加 `#2`。

密码是体适能账号的密码，不是学校统一认证那个。一直点统一身份认证进去、没设过的话，去 H5 登录页点「忘记密码」设一个。

提交时密码走 RSA 加密（服务端就是这么解的，发明文会报 IllegalBlockSizeException），本地落库前再 AES-GCM 包一层，接口不回传密文。

## 每天怎么跑

默认每天 06:30 前后随机浮动几分钟触发。失败按间隔重试，另外有兜底时间点（12:30、18:30）。只跑学校开着的项目，只开了阳光跑就自动用阳光跑。

每次跑之前都会换 token：先试 refresh_token，失效就用存着的密码重新登录。所以 token 过期不影响。

跑之前按学校的合格线反推参数：时长夹进 `startQualifiedTime`~`endQualifiedTime`，步幅按「距离 ÷ 要求步数」倒算。三项算完不合格就放弃提交，不白发一条注定被毙的记录。

路线优先用账号自己的历史轨迹。没有就拿学校下发的打卡点算个中心，在附近合成环线，带 GPS 抖动和速度抖动。

## 页面上能做的事

概览看账号数、今天成功失败多少、最近任务。账号页能加号、停用、改项目和距离、点「跑一次」立刻入队、点「记录」去服务端拉跑步记录核对是否真判有效。任务页看每条任务怎么触发的、结果是什么，失败会写原因。设置页调调度时间、重试、默认距离、路线形状和校区坐标。

任务是一个跑完再跑下一个，避免多账号同时打接口。

## 接口

管理台用的就是这些：

```
POST   /api/login              {"password": "..."}
POST   /api/logout
GET    /api/overview
GET    /api/accounts
POST   /api/accounts           {"username","password","alias"?}
PATCH  /api/accounts/{id}      {"run_km","run_type","schedule_time","enabled",...}
DELETE /api/accounts/{id}
POST   /api/accounts/{id}/run  立即入队，返回 job
GET    /api/accounts/{id}/records
GET    /api/jobs?limit=50
GET    /api/jobs/{id}
GET    /api/settings
PUT    /api/settings
GET    /api/health
```

## 测试

```bash
python tests/test_api.py
```

不联网，全打本地模拟服务端。模拟端会校验 RSA 密码、解 `param` 密文、检查提交里有没有 `environment` 那些风控字段，再按三条合格线判定——它跑通了，说明登录、加密、提交、判定这条链是通的。

20 项：登录校验、加号、改设置、任务入队与执行、结果校验、服务端记录、删除、登出。

## 结构

```
run.py                入口
app/main.py           FastAPI 路由 + 页面
app/db.py             SQLite：账号/任务/设置/会话
app/worker.py         队列执行
app/scheduler.py      每日时间槽与重试
app/secretbox.py      密码落库加密
app/templates/        单页管理台，没有构建步骤
tsn_core/             协议与轨迹生成
tests/                模拟服务端 + 接口测试
```

`tsn_core` 和 AstrBot 插件那份是同一来源：签名、AES-ECB 参数加密、RSA 密码、轨迹重采样、步数分桶、风控字段。

## 换学校

改 `tsn_core/swun.py` 里四个常量：学校代码、入口域名、openId、校区坐标。改完还得确认对方是公版（sysType=2）、OAuth 客户端 id 也是学校代码、接口路径没变，不然白改。私版学校这套不适用。

## 说明

这是在绕开学校的跑步规则，用之前自己想清楚。账号被判作弊会被拉进禁跑黑名单，只能找管理员解，代码这边没绕过办法。作者不承担责任。
