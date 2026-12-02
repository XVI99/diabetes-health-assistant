"""Optional identity for published knowledge; management uses admin_dependencies."""

from fastapi import Depends, Request  # FastAPI 依赖注入与请求对象

from diabetes_platform.api.dependencies import get_services  # 取全局服务容器
from diabetes_platform.api.identity_dependencies import COOKIE_NAME  # Cookie 名、身份依赖、写权限依赖（复用身份模块，在其上加角色门槛）


def optional_user(request: Request, services=Depends(get_services)):  # 可选身份：有令牌就换身份，没有就匿名返回 None（不报错）
    token = request.cookies.get(COOKIE_NAME)  # 从会话 Cookie 取令牌
    return services.store.principal(token) if token else None  # 有令牌 -> 鉴权换身份（无效令牌仍会抛 401）；无令牌 -> None 允许匿名浏览公开知识内容

