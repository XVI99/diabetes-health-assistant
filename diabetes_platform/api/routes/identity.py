# 路由模块：身份认证相关接口（注册/登录/当前用户/改昵称/登出）。
# 职责划分：请求校验交 Pydantic，鉴权交 identity_dependencies 依赖链，业务交 IdentityService/PersonalStore。

from fastapi import APIRouter, Depends, Request, Response  # APIRouter 路由分组；Depends 依赖注入；Request/Response 操作 Cookie

from diabetes_platform.api.dependencies import get_services  # 取全局服务容器
from diabetes_platform.api.identity_dependencies import COOKIE_NAME, current_user, same_origin, writable_user  # Cookie 名、三个鉴权依赖（身份/同源/写权限）
from diabetes_platform.schemas.personal import Credentials, ProfileUpdate  # 注册登录与改昵称的请求契约

router = APIRouter(prefix="/api/auth", tags=["身份"])  # 统一前缀 /api/auth；tags 让 /docs 文档按"身份"分组展示


@router.post("/register", status_code=201, dependencies=[Depends(same_origin)])  # 注册：201 创建成功；同源依赖防跨站注册
def register(body: Credentials, services=Depends(get_services)):  # Credentials 校验用户名白名单与密码长度
    return services.identity.register(body.username, body.password)  # 业务：密码哈希后落库（用户名重复 409）；返回 {id, username}


@router.post("/login", dependencies=[Depends(same_origin)])  # 登录：同样要求同源
def login(body: Credentials, response: Response, services=Depends(get_services)):  # response 用于设置会话 Cookie
    token, user = services.identity.login(body.username, body.password)  # 校验通过后签发令牌；失败统一 401
    response.set_cookie(  # 把原始令牌写进响应 Cookie（服务端库里只存它的哈希）
        COOKIE_NAME,  # Cookie 名：diabetes_learn_session
        token,  # 原始会话令牌
        max_age=8 * 3600,  # 有效期 8 小时，与会话表过期时间一致
        httponly=True,  # 关键：JS 读不到该 Cookie——即使页面被 XSS，攻击者也偷不走令牌
        secure=services.settings.cookie_secure,  # 生产（HTTPS）时要求仅加密连接传输；开发 HTTP 下为 False
        samesite="lax",  # 关键：跨站请求基本不带此 Cookie，天然免疫大多数 CSRF
        path="/",  # 对全站路径生效
    )
    return user  # 返回用户信息（含 csrf 明文，前端存下来供写请求用 X-CSRF-Token 头携带）


@router.get("/me")  # 查询当前登录用户（前端刷新后恢复登录态用）
def me(user=Depends(current_user)):  # current_user：Cookie 换身份，未登录 401
    return user  # 返回 {id, username, display_name, role, csrf}


@router.patch("/me")  # 修改昵称（写操作）
def profile(body: ProfileUpdate, user=Depends(writable_user), services=Depends(get_services)):  # writable_user：身份+同源+CSRF 三重校验
    services.store.profile(user["id"], body.display_name.strip() or user["username"])  # 去空白后存昵称；空串则回退用用户名兜底
    return {"updated": True}  # 返回更新成功标志


@router.post("/logout")  # 登出（写操作）
def logout(request: Request, response: Response, user=Depends(writable_user), services=Depends(get_services)):  # 三重校验防伪造登出
    services.store.logout(request.cookies[COOKIE_NAME])  # 从请求 Cookie 取原始令牌，删掉库中对应会话行
    response.delete_cookie(COOKIE_NAME, path="/")  # 同时让浏览器删掉本地 Cookie（path 须与设置时一致）
    return {"logged_out": True}  # 返回登出成功标志