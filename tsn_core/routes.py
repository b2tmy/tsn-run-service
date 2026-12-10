"""体适能接口路径表。

路径来自官方 App 的混淆路由表（App 里存的是 MD5 token，这里直接写明文路径）。
"""
from __future__ import annotations

DEFAULT_BASE_URL = "https://a.tsnkj.com/"

ROUTES = {
    "oauthToken": "auth/oauth/token",
    "sumExerciseRecord": "exercise/exerciseRecord/sumExerciseRecord",
    "getExerciseSetting": "exercise/exerciseSetting/2a36d143/getSetting",
    "getExerciseExplanation": "exercise/exerciseExplanation/getExerciseExplanationV2",
    "getExerciseStartTime": "exercise/exerciseSetting/2a36d143/getExerciseStartTime",
    "addExerciseRecord": "exercise/exerciseRecord/2a36d143/addExerciseRecord",
    "getExerciseRecord": "exercise/exerciseRecord/2a36d143/getExerciseRecord",
    "listExerciseRecord": "exercise/exerciseRecord/2a36d143/listExerciseRecord",
    "statisticsExerciseRecord": "exercise/exerciseRecord/statisticsExerciseRecord",
    "exerciseRunningFace": "exercise/exerciseRunningFace/2a36d143/face",
    "getLoginUserInfo": "upms/basUser/getLoginUserInfo",
    "listBasUserImageFace": "upms/basUserImage/listBasUserImageFace",
}


def route(name: str) -> str:
    try:
        return ROUTES[name]
    except KeyError as exc:
        raise KeyError(f"未知路由: {name}") from exc


def build_url(base: str, name: str) -> str:
    """拼接完整地址。base 结尾有无 / 都能正确处理，路径有无前导 / 也都能拼。"""
    target = route(name)
    if target.startswith(("http://", "https://")):
        return target
    root = (base or DEFAULT_BASE_URL).strip().rstrip("/")
    return f"{root}/{target.lstrip('/')}"
