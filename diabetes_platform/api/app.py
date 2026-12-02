"""Create and assemble the web application."""

from contextlib import (
    asynccontextmanager,  # 标准库：把生成器函数变成"异步上下文管理器"，用于 FastAPI 生命期管理
)

from fastapi import (  # FastAPI 应用类；Request 用于异常处理器里获取请求上下文
    FastAPI,
    Request,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import (  # FileResponse：直接回传文件（前端页面）；JSONResponse：自定义状态码的 JSON 响应
    FileResponse,
    JSONResponse,
)
from fastapi.staticfiles import (
    StaticFiles,  # 静态文件服务：把目录挂载成可访问的静态资源路径
)

from diabetes_platform.api.routes import (
    analytics,
    assistant,
    dashboard,
    evaluation,
    graph,
    health,
    identity,
    knowledge,
    ops,
    personal,  # 四组业务路由：健康测评/问答、仪表盘、【补齐】身份认证、个人记录与会话
    private_files,
    runtime,
)
from diabetes_platform.application.container import (
    Services,  # 服务容器（组合根）：组装全部领域服务与基础设施实现
)
from diabetes_platform.core.config import ROOT, Settings  # 项目根目录路径与配置类
from diabetes_platform.core.errors import (
    AppError,  # 项目自定义应用异常（携带 HTTP 状态码）
)
from diabetes_platform.core.logging import configure_logging
from diabetes_platform.infrastructure.ops.telemetry import (
    OperationsMiddleware,
    Telemetry,
)


# def create_app() -> FastAPI:
#   app = FastAPI(
#     title="Diabetes Intelligence Platform",
#     version="0.1.0"
#   )
#
#   @app.get("/health")
#   def health():
#     return {
#       "status": "ok",
#       "framework": "FastAPI",
#     }
#   return app
# （历史草稿：最初的极简应用工厂，仅一个 /health 探针，已被下方完整版替代，保留作参考）
def create_app(
    settings=None, predictor=None, gateway=None, graph_driver=None
) -> (
    FastAPI
):  # 应用工厂：组装 FastAPI 实例；settings/predictor/gateway 均可注入以便测试
    settings = (
        settings if settings is not None else Settings()
    )  # 未注入配置则读默认配置（.env 与环境变量）

    @asynccontextmanager  # 生命期管理器：yield 之前是"启动阶段"，之后是"关闭阶段"
    async def lifespan(app):  # FastAPI 启动/关闭时自动调用
        configure_logging(settings)
        app.state.services = Services(
            settings, predictor, gateway, graph_driver
        )  # 启动时组装服务容器并挂到 app.state，供路由 Depends 取用（全应用共享单例）
        try:
            await app.state.services.start()
            yield  # yield 处即为"应用运行中"；请求处理都在这个阶段发生
        finally:
            await app.state.services.close()  # 【补齐】关闭阶段先显式释放资源：调用容器 close() -> store.engine.dispose() 释放 SQLite 连接池
            del app.state.services  # 关闭时清理服务容器（释放引用，便于测试隔离）

    app = FastAPI(
        title="糖尿病测评与智慧问答·学习版", version="0.1.0", lifespan=lifespan
    )

    app.state.telemetry = Telemetry()
    app.add_middleware(OperationsMiddleware, telemetry=app.state.telemetry)
    app.include_router(
        ops.router
    )  # 创建应用：标题/版本写进 OpenAPI 文档，注册生命期钩子

    @app.exception_handler(AppError)  # 全局异常处理器：拦截所有路由抛出的 AppError
    async def handle_app_error(
        request: Request, error: AppError
    ):  # FastAPI 传入请求对象与异常实例
        data = {"error": str(error)}
        if getattr(error, "code", None):
            data["code"] = error.code
            data["details"] = error.details
        return JSONResponse(status_code=error.status, content=data)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request: Request, error: RequestValidationError):
        # Never reflect PDF passwords, uploaded bytes or private form values.
        details = [
            {key: item[key] for key in ("loc", "msg", "type") if key in item}
            for item in error.errors()
        ]
        return JSONResponse(status_code=422, content={"detail": details})

    app.include_router(
        health.router
    )  # 挂载健康路由：/health、/api/status、/api/assessment/schema、/api/assessment、/api/qa
    app.include_router(dashboard.router)  # 挂载仪表盘路由：合成数据的聚合统计接口
    app.include_router(
        identity.router
    )  # 【补齐】挂载身份路由（/api/auth）：注册/登录/me/登出，含 Cookie 会话与 CSRF
    app.include_router(personal.router)
    app.include_router(assistant.router)
    app.include_router(evaluation.router)
    app.include_router(private_files.router)
    app.include_router(knowledge.router)
    app.include_router(analytics.router)
    app.include_router(graph.router)
    app.include_router(
        runtime.router
    )  # 【补齐】挂载个人路由（/api/me）：测评历史/对比/会话/消息/数据清除/特征抽取，全部需登录
    dist = ROOT / "frontend" / "dist"  # 前端构建产物目录（npm run build 后生成）
    if (dist / "assets").is_dir():  # 只有前端确实构建过才挂载静态资源
        app.mount(
            "/assets", StaticFiles(directory=dist / "assets"), name="assets"
        )  # 把 js/css 等静态资源挂到 /assets 路径

    @app.get(
        "/console", include_in_schema=False
    )  # 控制台页面入口；include_in_schema=False：不在 API 文档中列出
    def console():
        if not (dist / "index.html").is_file():  # 前端未构建时给明确指引而非报 404
            return JSONResponse(
                status_code=503, content={"error": "请先构建前端，或打开Vite开发地址"}
            )
        return FileResponse(
            dist / "index.html"
        )  # 返回前端页面入口文件（Vue/React 等前端应用由浏览器加载）

    # 效果：访问 /console 打开整个前端界面；访问 /docs 查看 API 文档
    return app  # 返回组装完成的 FastAPI 应用实例
