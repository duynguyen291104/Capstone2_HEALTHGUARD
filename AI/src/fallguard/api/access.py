"""Authorize the managed AI service using HealthGuard sessions and group roles."""
from __future__ import annotations

import re
from urllib.parse import parse_qs

import httpx
from starlette.requests import HTTPConnection
from starlette.responses import JSONResponse

from fallguard.calls.tokens import TokenError


class HealthGuardAccess:
    def __init__(self, app, *, backend_url: str, manager, groups=None):
        self.app = app
        self.backend_url = backend_url.rstrip("/")
        self.manager = manager
        self.groups = groups

    async def __call__(self, scope, receive, send):
        if scope["type"] not in {"http", "websocket"}:
            return await self.app(scope, receive, send)
        path = scope["path"]
        if scope["type"] == "http" and path == "/health" and scope["method"] == "GET":
            return await self.app(scope, receive, send)
        connection = HTTPConnection(scope)
        query = parse_qs(scope.get("query_string", b"").decode())
        headers = {"cookie": connection.headers.get("cookie", "")}
        group_id = connection.headers.get("x-care-group-id") or query.get("group_id", [""])[0]
        if group_id:
            headers["X-Care-Group-ID"] = group_id
        status = 401
        principal = None
        try:
            async with httpx.AsyncClient(timeout=5, trust_env=False) as client:
                response = await client.get(self.backend_url + "/api/v1/auth/fallguard-access", headers=headers)
            status = response.status_code if response.status_code in {401, 403} else 503
            if response.status_code == 200:
                principal = response.json()
                status = 403
        except (httpx.HTTPError, ValueError):
            status = 503
        target = self.app
        manager = self.manager
        if principal and self.groups is not None and principal.get("role") in {"OWNER", "CAREGIVER"}:
            target = await self.groups.get(principal["group_id"])
            manager = target.state.call_manager
        if principal and self.allowed(scope, query, connection, principal, manager=manager):
            scope.setdefault("state", {})["healthguard"] = principal
            return await target(scope, receive, send)
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 4401 if status == 401 else 4403})
        else:
            message = "Bạn không có quyền sử dụng chức năng giám sát này."
            await JSONResponse({"detail": message}, status_code=status)(scope, receive, send)

    def allowed(self, scope, query, connection, principal, *, manager=None):
        manager = manager or self.manager
        role = principal.get("role")
        if role not in {"OWNER", "CAREGIVER"}:
            return False
        path = scope["path"]
        if path == "/v1/calls/history":
            return scope["type"] == "http" and scope.get("method") == "GET"
        if path == "/v1/calls/device/ws":
            return role == "CAREGIVER"
        call_id = None
        if path == "/v1/calls/ws":
            call_id = query.get("call_id", [""])[0]
        else:
            match = re.fullmatch(r"/v1/calls/([^/]+)(?:/(ice|accept|decline|hangup|cancel|acknowledge))?", path)
            if match and match[1] not in {"status", "history"}:
                call_id = match[1]
        if call_id is not None:
            call = manager.get(call_id)
            if call is None or not (call.caller or "").startswith(principal["group_id"] + ":"):
                return False
            token = connection.headers.get("x-call-token") or query.get("token", [""])[0]
            expected = "caregiver" if role == "OWNER" else "home"
            try:
                manager.signer.verify(token, kind="join", subject=call_id, roles=(expected,))
            except TokenError:
                return False
            if role == "CAREGIVER":
                return (scope["type"] == "websocket" or
                        scope.get("method") == "GET" and (path.endswith("/ice") or path == "/v1/calls/" + call_id) or
                        scope.get("method") == "POST" and path.rsplit("/", 1)[-1] in {"accept", "decline", "hangup"})
            return True
        return role == "OWNER"
