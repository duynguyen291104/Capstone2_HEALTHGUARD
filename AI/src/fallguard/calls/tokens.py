"""Short-lived signed tokens for call links and call participants.

Tokens are ``base64url(payload).base64url(HMAC-SHA256)``. They carry a *kind*
(``join`` for a participant of one call, ``start`` for the Telegram link that may
create a call for one event), a subject, an optional role and an expiry, so a token
for one call or event can never be used for another.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass


class TokenError(ValueError):
    """The token is malformed, forged, expired or issued for something else."""


@dataclass(frozen=True, slots=True)
class Claims:
    kind: str
    subject: str
    role: str
    expires_at: float


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class TokenSigner:
    def __init__(
        self,
        secret: str | bytes | None = None,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if isinstance(secret, str):
            secret = secret.encode("utf-8")
        # Without a configured secret a random per-process key is used: tokens then
        # die with the server, which is acceptable for short-lived call links.
        self._key = secret or secrets.token_bytes(32)
        self.persistent = bool(secret)
        self._clock = clock

    def sign(self, kind: str, subject: str, *, role: str = "", ttl: float = 3600.0) -> str:
        payload = json.dumps(
            {"k": kind, "s": subject, "r": role, "e": round(self._clock() + ttl, 3)},
            separators=(",", ":"),
        ).encode("utf-8")
        body = _b64(payload)
        return f"{body}.{_b64(self._mac(body))}"

    def verify(
        self,
        token: str,
        *,
        kind: str,
        subject: str | None = None,
        roles: Collection[str] | None = None,
    ) -> Claims:
        try:
            body, _, signature = str(token).partition(".")
            if not body or not signature:
                raise TokenError("malformed token")
            if not hmac.compare_digest(_unb64(signature), self._mac(body)):
                raise TokenError("invalid signature")
            data = json.loads(_unb64(body))
            claims = Claims(str(data["k"]), str(data["s"]), str(data.get("r", "")), float(data["e"]))
        except TokenError:
            raise
        except (ValueError, KeyError, TypeError) as error:
            raise TokenError("malformed token") from error
        if claims.kind != kind:
            raise TokenError("wrong token kind")
        if claims.expires_at <= self._clock():
            raise TokenError("token expired")
        if subject is not None and claims.subject != subject:
            raise TokenError("token is for a different subject")
        if roles is not None and claims.role not in roles:
            raise TokenError("role not allowed")
        return claims

    def _mac(self, body: str) -> bytes:
        return hmac.new(self._key, body.encode("ascii"), hashlib.sha256).digest()
