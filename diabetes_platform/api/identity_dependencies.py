import hmac  # 标准库：hmac.compare_digest 恒定时间比较——CSRF 令牌比对防时序攻击

from fastapi import Depends, Request  # FastAPI 依赖注入与请求对象（路由函数签名中声明即自动注入）

from diabetes_platform.api.dependencies import get_services  # 依赖函数：从 app.state 取全局服务容器
from diabetes_platform.core.errors import AppError  # 项目自定义应用异常（携带 HTTP 状态码）

COOKIE_NAME = "diabetes_learn_session"  # 会话 Cookie 的名字：登录后令牌存这个 Cookie 里，随请求自动带上


def same_origin(request: Request, services=Depends(get_services)):  # 同源/来源校验：写类请求的辅助防线
    origin = request.headers.get("origin")  # 浏览器跨站请求会自动带 Origin 头（同源请求可能没有）
    allowed = services.settings.allowed_origins  # 配置允许的来源白名单（如前端开发地址）
    if origin is not None and origin not in allowed:  # 带 Origin 且不在白名单 -> 跨站请求，拒绝
        raise AppError("不允许的请求来源", 403)  # 403：来源不被信任
    # 再加一层：非只读方法（POST/PUT/DELETE 等）必须带上自定义头 X-Requested-With=diabetes-ui
    # 原理：自定义头要求 JS 主动设置，跨站的简单表单/链接根本带不了——连 CSRF 前置攻击都过不去
    if request.method not in {"GET", "HEAD", "OPTIONS"} and request.headers.get("X-Requested-With") != "diabetes-ui":
        raise AppError("缺少请求来源标识", 403)  # 403：不是自家前端发的写请求


def current_user(request: Request, services=Depends(get_services)):  # 身份依赖：从 Cookie 取令牌换出当前用户（未登录直接 401）
    token = request.cookies.get(COOKIE_NAME)  # 从会话 Cookie 中取出登录令牌
    if not token:  # 没有令牌 = 未登录
        raise AppError("请先登录", 401)  # 401 未授权
    return services.store.principal(token)  # 令牌换身份：store 内部比对哈希+过期时间，失败抛 401；成功返回用户信息字典（含 csrf）


def writable_user(request: Request, user=Depends(current_user), origin=Depends(same_origin)):  # 写操作依赖：身份 + 同源 + CSRF 三重校验
    csrf = request.headers.get("X-CSRF-Token", "")  # 从自定义头取前端携带的 CSRF 令牌（登录时下发，前端存着）
    if not hmac.compare_digest(csrf, user["csrf"]):  # 与会话中保存的 csrf 恒定时间比对——防时序侧信道，且空串/错串耗时一致
        raise AppError("会话确认标识失效，请刷新后重试", 403)  # 403：CSRF 校验不过，大概率是跨站伪造请求
    return user  # 三关全过：返回用户身份，路由可放心执行写操作
    # 注意 Depends 链：writable_user -> current_user + same_origin -> get_services，
    # FastAPI 会先执行所有子依赖（未登录/来源不对都会在各自环节抛错），都通过才进入本函数做 CSRF 比对