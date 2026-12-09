"""Owner-only entry point around the unchanged FallGuard application.

Keep the friend's model, four pages, API, calls and live monitoring untouched.
Only this integration boundary handles HealthGuard login and profile grants.
"""

from __future__ import annotations

import os
from http.cookies import SimpleCookie
from pathlib import Path

import httpx
from starlette.requests import Request
from starlette.responses import HTMLResponse, JSONResponse

SECTIONS = {"/", "/ask", "/analytics", "/home"}
CONTEXT_COOKIE = "healthguard_ai_context"
ENTRY_HTML = """<!doctype html><html lang="vi"><meta charset="utf-8">
<meta name="referrer" content="no-referrer"><title>HealthGuard</title>
<body><p id="status">Đang kiểm tra quyền truy cập…</p><script>
(async () => {
  const params = new URLSearchParams(location.hash.slice(1));
  history.replaceState(null, '', location.pathname);
  try {
    const response = await fetch('/healthguard-session', {method:'POST', credentials:'include',
      headers:{'Content-Type':'application/json'},
      body:JSON.stringify({context_token:params.get('healthguard'), target:params.get('section') || '/'})});
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || 'Không truy cập được.');
    location.replace(data.target);
  } catch (error) { document.getElementById('status').textContent = error.message; }
})();
</script></body></html>"""


class AccessDenied(Exception):
    def __init__(self, status: int, message: str):
        self.status, self.message = status, message


class OwnerOnlyFallGuard:
    def __init__(
        self,
        app,
        *,
        api_url: str,
        service_key: str,
        cookie_name: str = "healthguard_access_token",
        transport=None,
    ):
        self.app, self.api_url, self.key = app, api_url.rstrip("/"), service_key
        self.cookie_name, self.transport = cookie_name, transport

    def _cookies(self, scope):
        cookies = SimpleCookie()
        try:
            cookies.load(
                dict(scope.get("headers", [])).get(b"cookie", b"").decode("latin-1")
            )
        except Exception:
            return {}
        return {name: value.value for name, value in cookies.items()}

    async def _authorize(self, scope, context_token=None, *, context_required=True):
        cookies = self._cookies(scope)
        session = cookies.get(self.cookie_name)
        if not session:
            raise AccessDenied(
                401, "Hãy đăng nhập tài khoản chủ nhóm trên HealthGuard trước."
            )
        try:
            async with httpx.AsyncClient(
                timeout=5, trust_env=False, transport=self.transport
            ) as client:
                response = await client.get(
                    f"{self.api_url}/api/v1/auth/me",
                    headers={"Cookie": f"{self.cookie_name}={session}"},
                )
                if response.status_code == 401:
                    raise AccessDenied(
                        401,
                        "Phiên đăng nhập đã hết hạn. Hãy đăng nhập lại HealthGuard.",
                    )
                response.raise_for_status()
                auth = response.json()
                groups = {
                    item["id"]
                    for item in auth.get("groups", [])
                    if item.get("role") == "OWNER"
                }
                if not groups:
                    raise AccessDenied(403, "Chỉ chủ nhóm có quyền truy cập trang này.")
                if not context_required:
                    return None
                token = context_token or cookies.get(CONTEXT_COOKIE)
                if not isinstance(token, str) or not token or len(token) > 2048:
                    raise AccessDenied(
                        403,
                        "Hãy mở mục Giám sát té ngã trên HealthGuard.",
                    )
                response = await client.post(
                    f"{self.api_url}/api/v1/integrations/fallguard/context",
                    headers={"X-HealthGuard-Service-Key": self.key},
                    json={"context_token": token},
                )
                if response.status_code in (401, 403, 404, 422):
                    raise AccessDenied(
                        403, "Quyền giám sát không còn hợp lệ. Hãy mở lại từ HealthGuard."
                    )
                response.raise_for_status()
                profile = response.json()
                if (
                    profile.get("owner_user_id") != auth.get("user", {}).get("id")
                    or profile.get("group_id") not in groups
                ):
                    raise AccessDenied(403, "Bạn không có quyền truy cập hồ sơ này.")
                return token, profile
        except (httpx.HTTPError, ValueError, KeyError):
            raise AccessDenied(
                503, "Chưa kiểm tra được phiên đăng nhập. Kiểm tra backend HealthGuard."
            ) from None

    async def __call__(self, scope, receive, send):
        kind, path, method = (
            scope["type"],
            scope.get("path", ""),
            scope.get("method", ""),
        )
        if kind not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        # Startup health has no private data. Telegram callbacks already require
        # the separate service key inside the original application.
        if (
            kind == "http" and path == "/health" and method == "GET"
        ) or path == "/v1/integrations/telegram/update":
            return await self.app(scope, receive, send)
        try:
            if kind == "http" and path == "/healthguard-entry" and method == "GET":
                await self._authorize(scope, context_required=False)
                return await HTMLResponse(
                    ENTRY_HTML,
                    headers={
                        "Cache-Control": "no-store",
                        "Referrer-Policy": "no-referrer",
                    },
                )(scope, receive, send)
            if kind == "http" and path == "/healthguard-session" and method == "POST":
                await self._authorize(scope, context_required=False)
                request = Request(scope, receive)
                if int(request.headers.get("content-length", "0")) > 8192:
                    raise AccessDenied(413, "Liên kết không hợp lệ.")
                import json

                chunks = []
                size = 0
                async for chunk in request.stream():
                    size += len(chunk)
                    if size > 8192:
                        raise AccessDenied(413, "Liên kết không hợp lệ.")
                    chunks.append(chunk)
                body = json.loads(b"".join(chunks))
                target = body.get("target", "/")
                if target not in SECTIONS:
                    raise AccessDenied(422, "Trang đích không hợp lệ.")
                token, profile = await self._authorize(scope, body.get("context_token"))
                monitor = getattr(
                    getattr(self.app, "state", None), "live_monitor", None
                )
                if (
                    monitor
                    and monitor.running
                    and monitor.status().get("person_id") != (
                        profile.get("elder_id") or f"group:{profile['group_id']}"
                    )
                ):
                    raise AccessDenied(
                        409,
                        "Đang có phiên theo dõi hồ sơ khác. Hãy dừng camera của phiên đó trước khi đổi hồ sơ.",
                    )
                response = JSONResponse(
                    {"target": target}, headers={"Cache-Control": "no-store"}
                )
                response.set_cookie(
                    CONTEXT_COOKIE,
                    token,
                    httponly=True,
                    samesite="strict",
                    secure=scope.get("scheme") == "https",
                    max_age=28800,
                    path="/",
                )
                return await response(scope, receive, send)
            token, _ = await self._authorize(scope)
        except AccessDenied as error:
            if kind == "websocket":
                await send({"type": "websocket.close", "code": 4403})
                return
            return await JSONResponse(
                {"detail": error.message},
                status_code=error.status,
                headers={"Cache-Control": "no-store"},
            )(scope, receive, send)
        except (ValueError, TypeError, AttributeError):
            return await JSONResponse(
                {"detail": "Yêu cầu không hợp lệ."}, status_code=422
            )(scope, receive, send)
        # The HttpOnly grant is authoritative; stale browser headers cannot select
        # another profile. Preserve every other part of the original application.
        forwarded = dict(scope)
        forwarded["headers"] = [
            (key, value)
            for key, value in scope.get("headers", [])
            if key.lower() != b"x-healthguard-context"
        ] + [(b"x-healthguard-context", token.encode("ascii"))]

        async def private_send(message):
            if message["type"] == "http.response.start":
                message = dict(message)
                headers = [
                    (key, value)
                    for key, value in message.get("headers", [])
                    if key.lower() != b"cache-control"
                ]
                message["headers"] = headers + [
                    (b"cache-control", b"private, no-store")
                ]
            await send(message)

        return await self.app(forwarded, receive, private_send)


def create_app():
    # Match the friend's existing CLI startup, using the same config and checkpoint.
    from fallguard.api.main import create_app as original_factory
    from fallguard.config import load_config

    root = Path(__file__).resolve().parent
    ai = root / "AI"
    config_path = Path(os.getenv("FALLGUARD_CONFIG") or "configs/risk_v1.yaml")
    if not config_path.is_absolute():
        config_path = ai / config_path
    settings = load_config(config_path)
    if not os.getenv("FALLGUARD_MODEL_PATH"):
        for candidate in ("urfd_activity_v1", "urfd_preview_gru"):
            checkpoint = ai / "artifacts" / candidate / "best.pt"
            if checkpoint.is_file():
                os.environ["FALLGUARD_MODEL_PATH"] = str(checkpoint)
                break
    key = os.environ.get("HEALTHGUARD_SERVICE_KEY", "")
    if len(key) < 32:
        raise RuntimeError(
            "Start the owner gateway through run-healthguard.cmd --with-ai."
        )
    return OwnerOnlyFallGuard(
        original_factory(settings),
        api_url=os.getenv("HEALTHGUARD_API_URL", "http://127.0.0.1:8000"),
        service_key=key,
        cookie_name=os.getenv("HEALTHGUARD_AUTH_COOKIE", "healthguard_access_token"),
    )
