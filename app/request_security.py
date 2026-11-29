"""HTTP 入口策略。部署时由本机 Nginx 覆盖转发头，Uvicorn 保留 socket 对端。"""

from ipaddress import ip_address

from starlette.datastructures import MutableHeaders
from starlette.requests import Request
from starlette.responses import JSONResponse

from .config import DEVELOPMENT, PUBLIC_ORIGIN, TRUSTED_PROXIES, parse_origin
from .login_limits import login_attempts

MAX_BODY_BYTES = 1024 * 1024
CSP = "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"


def _address(value: str):
    try:
        return ip_address(value)
    except ValueError:
        return None


def _trusted(addr) -> bool:
    return addr is not None and any(addr in network for network in TRUSTED_PROXIES)


def client_ip(request: Request) -> str:
    peer = _address(request.client.host) if request.client else None
    if _trusted(peer):
        # 从已知代理向外回溯，忽略客户端自行添加的更左侧地址。
        forwarded = ",".join(request.headers.getlist("x-forwarded-for"))
        for value in reversed(forwarded.split(",")):
            addr = _address(value.strip())
            if addr is None or not _trusted(peer):
                break
            peer = addr
    return str(peer) if peer is not None else "unknown"


def is_https(request: Request) -> bool:
    if request.scope["scheme"] == "https":
        return True
    peer = _address(request.client.host) if request.client else None
    return _trusted(peer) and request.headers.getlist("x-forwarded-proto") == ["https"]


class RequestSecurity:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope, receive)
        path = scope["path"].rstrip("/")
        api = path == "/api" or path.startswith("/api/")
        secure = is_https(request)

        async def send_headers(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Content-Type-Options"] = "nosniff"
                headers["X-Frame-Options"] = "DENY"
                headers["Referrer-Policy"] = "no-referrer"
                if not DEVELOPMENT or path not in ("/docs", "/redoc", "/docs/oauth2-redirect"):
                    headers["Content-Security-Policy"] = CSP
                if secure:
                    headers["Strict-Transport-Security"] = "max-age=31536000"
                if api:
                    headers["Cache-Control"] = "no-store"
            await send(message)

        async def reject(status: int, detail: str):
            await JSONResponse({"detail": detail}, status_code=status)(scope, receive, send_headers)

        if api and not secure:
            local = _address(client_ip(request))
            if not (DEVELOPMENT and local and local.is_loopback):
                return await reject(403, "请通过 HTTPS 访问")
        hosts = request.headers.getlist("host")
        scheme = "https" if secure else "http"
        host_origin = parse_origin(f"{scheme}://{hosts[0]}") if len(hosts) == 1 else None
        target = PUBLIC_ORIGIN if not DEVELOPMENT else host_origin
        peer = _address(request.client.host) if request.client else None
        local_health = path == "/health" and not secure and peer and peer.is_loopback
        if not local_health and (host_origin is None or host_origin != target):
            return await reject(400, "无效的站点 Host")
        if api and request.method not in ("GET", "HEAD", "OPTIONS"):
            origins = request.headers.getlist("origin")
            sources = origins or request.headers.getlist("referer")
            needs_origin = "gm_token" in request.cookies or path == "/api/auth/login"
            if sources or needs_origin:
                if len(sources) != 1 or parse_origin(sources[0], referer=not origins) != target:
                    return await reject(403, "请求来源与站点不一致")

        if path in ("/api/auth/login", "/api/auth/token") and request.method == "POST":
            if not login_attempts.admit(client_ip(request)):
                response = JSONResponse({"detail": "登录请求过多，请稍后重试"}, 429, headers={"Retry-After": "60"})
                return await response(scope, receive, send_headers)
            if path == "/api/auth/token":
                content_types = request.headers.getlist("content-type")
                if len(content_types) != 1 or content_types[0].partition(";")[0].strip().lower() != "application/json":
                    return await reject(415, "令牌接口仅接受 application/json")

        length = request.headers.get("content-length")
        if length is not None:
            if not length.isascii() or not length.isdecimal() or len(length) > 19:
                return await reject(400, "无效的请求长度")
            if int(length) > MAX_BODY_BYTES:
                return await reject(413, "请求体超过 1 MiB")

        # 在 FastAPI 解析 JSON 前限制真实长度，包括未声明长度的分块请求。
        body = bytearray()
        while True:
            message = await receive()
            if message["type"] == "http.disconnect":
                return
            chunk = message.get("body", b"")
            if len(body) + len(chunk) > MAX_BODY_BYTES:
                return await reject(413, "请求体超过 1 MiB")
            body.extend(chunk)
            if not message.get("more_body"):
                break
        consumed = False

        async def replay():
            nonlocal consumed
            if consumed:
                return await receive()
            consumed = True
            return {"type": "http.request", "body": bytes(body), "more_body": False}

        await self.app(scope, replay, send_headers)
