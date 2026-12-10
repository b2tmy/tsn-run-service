"""西南民族大学（SWUN）的固定参数。

这个插件只针对这一所学校。学校入口、openId 都是写死的，
换成别的学校要自己改这个文件（并确认对方接口结构一致）。

- school_code / openId 来自体适能官方学校列表接口
- cloud_url 是这所学校的体适能服务入口
- campus_* 是航空港校区的中心点，拿不到打卡点时用来合成路线
"""
from __future__ import annotations

SCHOOL_CODE = "swun"
SCHOOL_NAME = "西南民族大学"
CLOUD_URL = "https://tyxypb.swun.edu.cn/"
OPEN_ID = "621015f4ff714441b446eccbd2796878"

# 体适能 H5 登录入口（拿 refresh_token 用）
H5_LOGIN_URL = "https://tyxypb.swun.edu.cn/?school=swun"

# 航空港校区中心点
CAMPUS_LON = 103.965939
CAMPUS_LAT = 30.562634


def profile() -> dict:
    return {
        "school_code": SCHOOL_CODE,
        "school_name": SCHOOL_NAME,
        "cloud_url": CLOUD_URL,
        "open_id": OPEN_ID,
    }
