"""HTTPS management routes. No bearer bridge or cross-site admin API."""
import http.client
from pathlib import Path
from urllib.parse import quote

from fastapi import Request, Response
from starlette.concurrency import run_in_threadpool
from starlette.responses import FileResponse, RedirectResponse, StreamingResponse
from starlette.staticfiles import StaticFiles

ROOT = Path(__file__).resolve().parents[1] / "frontend"
SITE = "https://app-gso836vbggsh.miaoda.online"
SHARED = {"favicon.ico", "favicon.svg", "assets/ui/cloud.svg",
          "assets/ui/lacquer.svg", "assets/ui/loom.svg"}
SHARED.update("css/" + n + ".css" for n in ("tokens", "heritage-states", "exhibition", "guide"))
SHARED.update("js/" + n + ".js" for n in (
    "runtime-config", "dom-utils", "routes", "site-meta", "icons", "illustrations",
    "placeholder", "confirm-dialog", "heritage-states", "http", "chat-core", "guide"))
PROTECT = {"Cache-Control": "private, no-store", "X-Frame-Options": "DENY",
           "Referrer-Policy": "same-origin", "X-Content-Type-Options": "nosniff",
           "Content-Security-Policy": "frame-ancestors 'none'; base-uri 'self'; form-action 'self'; object-src 'none'; script-src 'self'"}


class AdminFiles(StaticFiles):
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers.update(PROTECT)
        return response


def install(app, host, upstream, port, max_body):
    origin = "https://" + host

    @app.get("/")
    def home():
        public = ROOT.parent / "dist" / "public" / "index.html"
        if public.is_file():
            return FileResponse(public)
        return RedirectResponse(SITE + "/")

    def asset(request: Request):
        path = request.url.path.lstrip("/")
        if path not in SHARED:
            return Response(status_code=404)
        return FileResponse(ROOT / path)

    for filename in sorted(SHARED):
        app.add_api_route("/"+filename, asset, methods=["GET","HEAD"], include_in_schema=False)

    @app.api_route("/api/admin/{rest:path}", methods=["GET","POST","DELETE","PATCH","PUT"])
    async def admin(rest: str, request: Request):
        h = request.headers
        if h.get("host","").lower() != host:
            return Response(status_code=403)
        if h.get("origin", origin) != origin or h.get("sec-fetch-site","same-origin") != "same-origin":
            return Response(status_code=403)
        if request.method != "GET" and h.get("origin") != origin:
            return Response(status_code=403)
        if any(part in ("", ".", "..") for part in rest.split("/")):
            return Response(status_code=404)
        body = bytearray()
        async for chunk in request.stream():
            if len(body) + len(chunk) > max_body:
                return Response(status_code=413)
            body.extend(chunk)
        headers = {k:h[k] for k in ("content-type","accept","origin","sec-fetch-site",
                   "x-csrf-token","x-admin-context","user-agent") if k in h}
        headers.update({"host": host, "x-forwarded-proto": "https"})
        cookies = [k+"="+v for k,v in request.cookies.items()
                   if k in ("admin_session","admin_csrf") and v.isascii() and v.isprintable()
                   and ";" not in v]
        if cookies:
            headers["cookie"] = "; ".join(cookies)
        path = "/api/admin/" + quote(rest, safe="/")
        if request.url.query:
            path += "?" + request.url.query

        def open_response():
            conn = http.client.HTTPConnection(upstream, port, timeout=60)
            try:
                conn.request(request.method, path, body=bytes(body) or None, headers=headers)
                return conn, conn.getresponse()
            except Exception:
                conn.close()
                raise

        try:
            conn, res = await run_in_threadpool(open_response)
        except (OSError, http.client.HTTPException, ValueError):
            return Response(status_code=502)
        def stream():
            try:
                while chunk := res.read(65536):
                    yield chunk
            finally:
                conn.close()
        response = StreamingResponse(stream(), status_code=res.status, headers=PROTECT)
        for k,v in res.getheaders():
            if k.lower() in ("content-type","content-disposition","pragma","expires"):
                response.headers[k] = v
            elif k.lower()=="set-cookie" and v.startswith(("admin_session=", "admin_csrf=")):
                response.headers.append("set-cookie", v)
        return response

    app.mount("/admin", AdminFiles(directory=ROOT/"admin", html=True), name="management")

