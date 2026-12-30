"""AI非遗文化创作工坊 后端入口。

启动生命周期（S11.1 / S12.1 更新）：
- 网站启动时调用 init_db() 创建缺失的表与索引（不会重建或清空已有数据库）；
  全新数据库会直接创建 10 张表（含 S12.1 的 upload_record）；
  已有旧数据库不会自动变更结构，需按 S12.1 迁移方案先备份再执行
  backend/db/migrate_s12.py 升级（未升级时上传接口返回 50310，/api/ready 为 degraded）；
- 随后调用 seed_heritage.ensure_heritage_ready() 补齐缺失的已审核非遗资料
  （只插入缺失 id，不覆盖已有记录；冲突时只提示、不静默覆盖）；
- 数据表结构定义在 backend/db/init_db.py，连接工具在 backend/db/database.py。

当前能力：
- 由 FastAPI 直接托管 frontend/ 目录，访问 http://127.0.0.1:8000 即显示首页；
- GET /api/health 健康检查与 /docs 接口文档；
- GET /api/heritage 非遗列表/精选/详情（数据源由 HERITAGE_DATA_SOURCE 控制）；
- 认证、每日额度、DeepSeek AI 问答（S10 已真实联调）、豆包 Seedream 图片创作（S11）；
- S12.1 图片上传：POST /api/upload、GET /api/uploads/{file_id}、DELETE /api/uploads/{file_id}，
  未发布图片保存在不公开的 uploads/temporary/ 目录，只能经接口校验登录与归属后读取；
- S12.5 起 uploads/heritage 不再公开挂载 /static/heritage，非遗封面统一经
  GET /api/heritage/{id}/image 每次校验授权后读取；uploads/works 同样不直接挂载，
  作品展示副本统一经 GET /api/artworks/{id}/image 按作品状态与归属校验读取；
  uploads/generated 与 uploads/temporary 保持私有，分别经 /api/images/{id}、
  /api/uploads/{file_id} 校验登录与归属后读取；
- S12.2 作品发布：POST /api/artworks（普通上传图片或 AI 生成图片发布为公开作品）；
- S12.3 作品广场：GET /api/artworks、GET /api/artworks/mine、GET /api/artworks/{id}、
  DELETE /api/artworks/{id}（仅删作品行，展示副本物理文件继续保留）；
- 未配置 API Key 不会导致启动报错，AI 接口会返回友好的不可用提示。

启动方式（必须在项目根目录执行）：
    uvicorn backend.main:app --reload
"""
from contextlib import asynccontextmanager

import sqlite3

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException

# 统一使用包内绝对导入（backend.xxx），因此必须从项目根目录启动，
# 这样 backend 才能作为一个包被找到。
from backend import config
from backend.api.admin import router as admin_router
from backend.api.admin_ai_usage import router as admin_ai_usage_router
from backend.api.admin_artworks import router as admin_artworks_router
from backend.api.admin_auth import router as admin_auth_router
from backend.api.admin_heritage import router as admin_heritage_router
from backend.api.admin_submissions import router as admin_submissions_router
from backend.api.admin_system import router as admin_system_router
from backend.api.heritage_submissions import router as heritage_submissions_router
from backend.api.artwork import router as artwork_router
from backend.api.auth import router as auth_router
from backend.api.chat import router as chat_router
from backend.api.health import router as health_router
from backend.api.heritage import router as heritage_router
from backend.api.image import router as image_router
from backend.api.papercut import router as papercut_router
from backend.api.quota import router as quota_router
from backend.api.upload import router as upload_router
from backend.db.init_db import init_db
from backend.db.seed_heritage import HeritageSeedError, ensure_heritage_ready
from backend.middlewares.admin_auth import (
    AdminAuthError,
    AdminNoCacheMiddleware,
    apply_admin_response_headers,
    clear_admin_csrf_cookie,
    clear_admin_session_cookie,
)
from backend.middlewares.auth import AuthError, clear_session_cookie
from backend.middlewares.error_guard import SanitizedExceptionMiddleware
from backend.middlewares.request_body import DrainJSONBodyMiddleware
from backend.models.schemas import safe_error_messages
from backend.utils.response import apply_private_cache_headers, fail


@asynccontextmanager
async def lifespan(app: FastAPI):
    """网站启动时执行一次，关闭时执行 yield 之后的代码。

    1. init_db()：只创建“缺失的”表和索引，不重建、不清空已有数据；
    2. ensure_heritage_ready()：首次安装或升级后自动补齐缺失的已审核非遗资料，
       只插入缺失 id，不覆盖已有记录、不删除库中独有记录。
       如果遇到同名 id 冲突或资料源异常，只打印明确提示并保留数据库原值，
       不静默覆盖，也不阻止已有站点启动。
    """
    try:
        init_db()
        from backend.services import personal
        personal.install()
        from backend.services import contest
        contest.install()
        print("[数据库] 初始化完成：" + str(config.DB_PATH))
    except Exception as exc:
        # 数据库有问题时给出明确提示，而不是让网站“看似启动成功但功能全坏”。
        print("[数据库] 初始化失败：" + repr(exc))
        print("[数据库] 请检查 data 目录是否可写、磁盘空间是否充足、数据库文件是否损坏。")
        raise

    # 非遗资料自动补齐（S11.1）：数据源缺失会让 AI 问答/图片创作找不到项目
    try:
        result = ensure_heritage_ready()
        if result["action"] == "unchanged":
            print("[非遗资料] 检查完成：数据库已有 %d 条资料，无需新增。" % result["db_total"])
        else:
            print("[非遗资料] 已自动补齐 %d 条已审核资料，当前共 %d 条；写入前备份：%s"
                  % (result["inserted"], result["db_total"], result.get("backup_path") or "无"))
        if result.get("content_diffs"):
            print("[非遗资料] 提示：有 %d 条记录与资料源内容不同，已保留数据库原值未覆盖。"
                  % result["content_diffs"])
    except HeritageSeedError as exc:
        print("[非遗资料] 自动初始化未完成：%s" % exc)
        print("[非遗资料] 数据库原值已保留，网站可继续启动；请按上面提示处理后重启。")
    except Exception as exc:
        print("[非遗资料] 自动初始化异常：%s" % exc)
        print("[非遗资料] 数据库原值已保留，网站可继续启动；请检查数据目录与资料文件。")
    yield  # 网站运行期间停在这里
    print("[数据库] 网站已停止，数据库连接均已在各自请求结束后关闭。")


app = FastAPI(
    title=config.APP_NAME,
    version=config.APP_VERSION,
    lifespan=lifespan,
)

# 连接稳定性修复（S8.2）：先读取小型 JSON 请求体再交给应用，
# 避免“接口不读请求体 + 认证直接返回 401”时 uvicorn 带着未读数据关连接，
# 导致客户端偶发 WinError 10053 / 10054。详见 backend/middlewares/request_body.py。
from backend.services.ai_gateway import Scope
app.add_middleware(Scope)
app.add_middleware(DrainJSONBodyMiddleware)
# S12.4：所有 /api/admin 响应（成功与失败）统一禁缓存并加 nosniff
app.add_middleware(AdminNoCacheMiddleware)
# 最外层用户中间件：未处理异常只记录异常类型并返回统一 50001，避免异常正文进入运行日志
app.add_middleware(SanitizedExceptionMiddleware)

# 1. 先注册接口路由（/api/health、/api/heritage、/api/auth/*，以及 /docs、/openapi.json）。
#    Starlette 按注册顺序匹配，先注册的优先，保证接口不会被下面根路径的静态挂载抢走。
app.include_router(health_router)
app.include_router(heritage_router)
# 认证接口必须在根路径静态挂载之前注册，否则 /api/auth/* 会被静态文件匹配走
from backend.api.account import router as account_router
app.include_router(account_router)
app.include_router(auth_router)
# 额度查询接口（需要登录），同样必须在静态挂载之前注册
app.include_router(quota_router)
# S10：AI 问答。必须在根路径静态挂载之前注册，否则会被静态文件吞掉。
app.include_router(chat_router)
# S11：AI 图片创作与受保护图片读取，同样必须在静态挂载之前注册。
app.include_router(image_router)
app.include_router(papercut_router)
# S12.1：用户图片上传与私有临时图片读取/移除，同样必须在静态挂载之前注册。
app.include_router(upload_router)
# S12.2：作品发布与作品展示图片权限读取，同样必须在静态挂载之前注册。
app.include_router(artwork_router)
# S12.4：管理员后台认证（登录/身份查询/退出），必须在静态挂载之前注册。
app.include_router(admin_auth_router)
# S12.4 第四阶段：管理员后台业务接口（概览/用户管理/审计日志查询）。
app.include_router(admin_router)
# S12.5：非遗资料管理后台接口（草稿/来源/授权/审核/备份/发布与恢复）。
app.include_router(admin_heritage_router)
app.include_router(admin_artworks_router)
app.include_router(admin_ai_usage_router)
app.include_router(admin_system_router)


# —— 统一异常处理（S6）——
@app.exception_handler(AuthError)
async def auth_error_handler(request: Request, exc: AuthError):
    """认证失败：返回统一错误结构，并清除浏览器里已无效的 Cookie。"""
    response = fail(exc.code, message=exc.message)
    if exc.clear_cookie:
        clear_session_cookie(response)
    # 我的作品接口可能涉及私人数据，401 也禁止缓存并声明随 Cookie 变化
    if request.url.path == "/api/artworks/mine":
        apply_private_cache_headers(response, vary_cookie=True)
    return response


@app.exception_handler(AdminAuthError)
async def admin_auth_error_handler(request: Request, exc: AdminAuthError):
    """管理员认证/权限/安全校验失败：统一错误结构，并按标记清除后台 Cookie。"""
    response = fail(exc.code, message=exc.message)
    if exc.clear_admin_session:
        clear_admin_session_cookie(response)
    if exc.clear_admin_csrf:
        clear_admin_csrf_cookie(response)
    return response


@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    """参数校验失败。

    - /api/auth/register：40104（注册参数不合法）
    - /api/auth/login   ：40001（参数缺失或类型错误）
    - 其它接口保持 FastAPI 默认的 422 结构，避免影响非遗接口的前端判断
    """
    if request.url.path in ("/api/auth/key","/api/auth/phone","/api/auth/sms"):
        return fail(40001, message="请检查手机号、验证码或密钥格式。")
    message = safe_error_messages(exc)[0]
    if request.url.path == "/api/auth/register":
        return fail(40104, message=message)
    if request.url.path == "/api/auth/login":
        return fail(40001, message=message)
    if request.url.path == "/api/upload":
        return fail(40001, message="请选择要上传的图片文件")
    if request.url.path in ("/api/artworks", "/api/artworks/mine"):
        response = fail(40001, message=message)
        if request.url.path == "/api/artworks/mine":
            apply_private_cache_headers(response, vary_cookie=True)
        return response
    if request.url.path.startswith("/api/admin"):
        return fail(40001, message=message)
    return JSONResponse(status_code=422, content={"detail": jsonable_encoder(exc.errors())})


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    """后台未注册路径统一返回 404/40401；其他路径保持 FastAPI 默认结构。"""
    if request.url.path.startswith("/api/admin") and exc.status_code == 404:
        return fail(40401, message="资源不存在")
    return JSONResponse(
        status_code=exc.status_code,
        content={"detail": exc.detail},
        headers=getattr(exc, "headers", None),
    )


@app.exception_handler(sqlite3.Error)
async def database_error_handler(request: Request, exc: sqlite3.Error):
    """数据库异常：一律 50001，不把 SQL、路径、堆栈返回给客户端。"""
    print("[数据库] 请求处理失败：" + type(exc).__name__)
    response = fail(50001)
    if request.url.path.startswith("/api/admin"):
        apply_admin_response_headers(response)
    return response


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    """兜底异常：同样只返回固定的中文提示。

    注意：Exception 处理器挂在最外层 ServerErrorMiddleware 上，
    不经过 AdminNoCacheMiddleware，因此后台路径必须在这里显式补保护头。
    """
    print("[服务器] 未处理异常：" + type(exc).__name__)
    response = fail(50001)
    if request.url.path.startswith("/api/admin"):
        apply_admin_response_headers(response)
    return response

# 2. 上传目录挂载（S12.5 调整）：
#    - uploads/heritage → 不再公开挂载 /static/heritage，非遗封面统一经
#                         GET /api/heritage/{id}/image 每次校验授权后读取，
#                         撤销授权后旧 URL 立即 404。
#    - uploads/works    → 不再直接挂载 /static/works，作品展示副本统一经
#                         GET /api/artworks/{id}/image 按作品状态与归属校验读取，
#                         避免作品隐藏/下架/删除后仍能通过旧静态地址访问。
#    - uploads/generated 故意不挂载：AI 生成图片属于私人内容，
#      必须通过 /api/images/{id} 校验登录与归属后才能读取。
#    - uploads/temporary → 用户未发布上传图片（S12.1），故意不挂载到 /static，
#      只能经 /api/uploads/{file_id} 校验登录与归属后读取。
config.UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
for _sub in ("heritage", "works", "generated", "temporary"):
    (config.UPLOADS_DIR / _sub).mkdir(parents=True, exist_ok=True)

# S15：用户投稿非遗项目与管理员两轮审核发布接口（必须在静态挂载之前注册）。
app.include_router(heritage_submissions_router)
app.include_router(admin_submissions_router)


# S12.4 第五阶段：独立管理后台静态页面挂载（API 路由已在上方注册，不受影响）
# 入口固定 /admin/，不加入普通用户公共导航；后台脚本不加载 frontend/js/auth.js。
app.mount("/admin",
          StaticFiles(directory=str(config.FRONTEND_DIR / "admin"), html=True),
          name="admin")

# 3. 最后把前端目录挂载到根路径：
#    /               → frontend/index.html
#    /css/style.css  → frontend/css/style.css
#    /pages/about.html → frontend/pages/about.html
app.mount("/", StaticFiles(directory=str(config.FRONTEND_DIR), html=True), name="frontend")
