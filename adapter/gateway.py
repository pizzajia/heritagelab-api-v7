#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""秒哒跨站适配网关（B3-10-R1 安全修正版）。

修正点（相对 B3-10）：
1. **彻底移除 `?token=` 支持**：令牌只认 `Authorization: Bearer`，不再出现在任何 URL / 访问日志里；
2. **流式转发**：除登录/注册（需注入 data.token）外，一律逐块转发（SSE / 长响应不被缓冲）；
3. **默认拒绝**：CORS 白名单为空时拒绝一切跨域请求（403），不做任何默认放行；
4. 管理接口走独立同源入口，普通 Bearer 网关拒绝管理请求。

安全边界：原版普通 API 不校验 Origin，管理面校验由原版自身完成且被网关整体隔离。
"""
import http.client
import json
import os
from urllib.parse import urlsplit

from fastapi import FastAPI, Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.responses import StreamingResponse

UPSTREAM = os.getenv("UPSTREAM", "http://127.0.0.1:8000").rstrip("/")
_u = urlsplit(UPSTREAM)
UP_HOST, UP_PORT = _u.hostname or "127.0.0.1", _u.port or 80
ORIGINS = [o.strip().rstrip("/") for o in os.getenv("CORS_ALLOW_ORIGINS", "").split(",") if o.strip()]
SESSION_COOKIE = os.getenv("SESSION_COOKIE_NAME", "session")
BLOCK_ADMIN = os.getenv("BLOCK_ADMIN", "1") == "1"
CONNECT_TIMEOUT = float(os.getenv("GW_CONNECT_TIMEOUT", "10"))
READ_TIMEOUT = float(os.getenv("GW_READ_TIMEOUT", "180"))   # 长请求 / SSE 上限
MAX_BODY = int(os.getenv("GW_MAX_BODY", str(8 * 1024 * 1024)))

PASS_REQ_HEADERS = ("content-type", "accept", "accept-language", "user-agent",
                    "x-requested-with", "if-none-match", "range")
DROP_RES_HEADERS = {"connection", "keep-alive", "transfer-encoding", "content-length",
                    "content-encoding", "set-cookie", "date", "server"}

app = FastAPI(title="HeritageLab Bearer Gateway (R1)", docs_url=None, redoc_url=None, openapi_url=None)


def _cors(origin: str) -> dict:
    if origin and origin in ORIGINS:
        return {"access-control-allow-origin": origin,
                "access-control-allow-credentials": "true",
                "access-control-expose-headers": "content-type, content-length, etag",
                "vary": "Origin"}
    return {}


def _is_admin(path: str) -> bool:
    return path == "/admin" or path.startswith("/admin/") or path.startswith("/api/admin")


def _bearer(request: Request):
    auth = request.headers.get("authorization", "")
    if auth.lower().startswith("bearer "):
        return auth[7:].strip() or None
    return None


def _session_token(set_cookies) -> str:
    for raw in set_cookies:
        first = raw.split(";", 1)[0]
        if "=" in first:
            name, value = first.split("=", 1)
            if name.strip() == SESSION_COOKIE and value.strip():
                return value.strip()
    return ""


def _fwd_headers(request: Request, token: str) -> dict:
    h = {}
    for k in PASS_REQ_HEADERS:
        v = request.headers.get(k)
        if v:
            h[k] = v
    cookies = []
    if token:
        cookies.append("%s=%s" % (SESSION_COOKIE, token))
    # Never forward browser cookies to the private API.
    if cookies:
        h["cookie"] = "; ".join(cookies)
    h["origin"] = UPSTREAM            # 管理面已在网关隔离，普通 API 不校验 Origin
    return h


@app.options("/{path:path}")
async def preflight(path: str, request: Request):
    if _is_admin(request.url.path):
        return Response(status_code=403)
    origin = (request.headers.get("origin") or "").rstrip("/")
    if not origin or origin not in ORIGINS:
        return Response(status_code=403, content=b'{"code":40300,"message":"origin not allowed"}')
    h = _cors(origin)
    h.update({"access-control-allow-methods": "GET,POST,PUT,PATCH,DELETE,OPTIONS",
              "access-control-allow-headers": request.headers.get(
                  "access-control-request-headers", "authorization,content-type"),
              "access-control-max-age": "600"})
    return Response(status_code=204, headers=h)


@app.get("/__gw/health")
async def health():
    conn = http.client.HTTPConnection(UP_HOST, UP_PORT, timeout=3)
    try:
        conn.request("GET", "/api/health")
        return Response(status_code=conn.getresponse().status)
    except OSError:
        return Response(status_code=503)
    finally:
        conn.close()


if os.getenv("ADMIN_HTTPS_HOST"):
    from adapter.management import install
    install(app, os.environ["ADMIN_HTTPS_HOST"], UP_HOST, UP_PORT, MAX_BODY)


@app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy(rest: str, request: Request):
    origin = (request.headers.get("origin") or "").rstrip("/")
    if origin not in ORIGINS and (origin or request.method not in ("GET","HEAD")):
        return Response(status_code=403, content=b'{"code":40300,"message":"origin not allowed"}')
    if BLOCK_ADMIN and _is_admin("/api/" + rest):
        return Response(status_code=404, content=b'{"code":40400,"message":"Not Found"}')

    body = await request.body()
    if len(body) > MAX_BODY:
        return Response(status_code=413, content=b'{"code":41300,"message":"payload too large"}')

    token = _bearer(request)
    path = "/api/" + rest
    if request.url.query:
        path += "?" + request.url.query            # 不做任何 token 参数处理
    headers = _fwd_headers(request, token)
    method = request.method

    is_auth = method == "POST" and rest in ("auth/login", "auth/register", "auth/phone")

    if is_auth:
        # 短 JSON：缓冲后注入 data.token（唯一的响应改写场景）
        def _do_buffered():
            conn = http.client.HTTPConnection(UP_HOST, UP_PORT, timeout=CONNECT_TIMEOUT)
            try:
                conn.request(method, path, body=body or None, headers=headers)
                r = conn.getresponse()
                data = r.read()
                return r.status, list(r.getheaders()), data
            finally:
                conn.close()

        status, hlist, payload = await run_in_threadpool(_do_buffered)
        out_headers = {k: v for (k, v) in hlist if k.lower() not in DROP_RES_HEADERS}
        out_headers.update(_cors(origin))
        tok = _session_token([v for (k, v) in hlist if k.lower() == "set-cookie"])
        if tok and "json" in str(out_headers.get("content-type", "")).lower():
            try:
                data = json.loads(payload.decode("utf-8"))
                if isinstance(data, dict) and isinstance(data.get("data"), dict):
                    data["data"].setdefault("token", tok)
                    payload = json.dumps(data, ensure_ascii=False).encode("utf-8")
            except Exception:  # noqa: BLE001
                pass
        return Response(content=payload, status_code=status, headers=out_headers)

    # 其余请求：逐块流式转发（SSE / 长响应不被缓冲）
    def _open_stream():
        conn = http.client.HTTPConnection(UP_HOST, UP_PORT, timeout=CONNECT_TIMEOUT)
        try:
            conn.request(method, path, body=body or None, headers=headers)
            # Allow model inference before the first response header.
            if conn.sock is not None:
                conn.sock.settimeout(READ_TIMEOUT)
            r = conn.getresponse()
            return conn, r
        except Exception:
            conn.close()
            raise

    try:
        conn, r = await run_in_threadpool(_open_stream)
    except Exception:
        return Response(status_code=502, content=b'{"code":50200,"message":"upstream unavailable"}')

    out_headers = {k: v for (k, v) in r.getheaders() if k.lower() not in DROP_RES_HEADERS}
    out_headers.update(_cors(origin))

    def gen():
        try:
            while True:
                chunk = r.read1(65536)   # read1：有数据即返回，保证 SSE 不被缓冲
                if not chunk:
                    break
                yield chunk
        finally:
            try:
                conn.close()
            except Exception:  # noqa: BLE001
                pass

    return StreamingResponse(gen(), status_code=r.status, headers=out_headers,
                             media_type=out_headers.get("content-type"))
# Serve the same public build on Railway without exposing the admin frontend.
from pathlib import Path
from fastapi.staticfiles import StaticFiles
public = Path(__file__).resolve().parents[1] / "dist" / "public"
if public.is_dir():
    ORIGINS.append("https://heritagelab-api-v7-production.up.railway.app")
    app.mount("/", StaticFiles(directory=str(public), html=True), name="public")
