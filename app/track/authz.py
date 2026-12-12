"""Caller-class guard: behavioural data is internal service / staff only."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Optional

from fastapi import Depends, Header, HTTPException, Request

from ..config import load_settings

logger = logging.getLogger("track.metrics")

INTERNAL_KINDS = frozenset({"internal_service", "staff"})
MEMBER_KIND = "member"
ALLOWED_KINDS = INTERNAL_KINDS | {MEMBER_KIND}


@dataclass(frozen=True)
class CallerContext:
    subject_id: str
    subject_type: str
    org_id: uuid.UUID
    site_id: Optional[uuid.UUID]


class TokenError(ValueError):
    """Raised when a bearer token is missing a required claim or is not valid."""


def _b64encode(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def encode_token(payload: Dict[str, Any], secret: str) -> str:
    """Sign a token for local tooling and tests; production tokens are issued by IAM."""
    body = _b64encode(json.dumps(payload, separators=(",", ":")).encode("utf-8"))
    signing_input = ("v1." + body).encode("ascii")
    signature = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    return "v1." + body + "." + _b64encode(signature)


def decode_token(token: str, secret: str, now: Optional[float] = None) -> CallerContext:
    parts = token.split(".")
    if len(parts) != 3 or parts[0] != "v1":
        raise TokenError("malformed token")
    payload_b64, signature_b64 = parts[1], parts[2]
    signing_input = ("v1." + payload_b64).encode("ascii")
    expected = hmac.new(secret.encode("utf-8"), signing_input, hashlib.sha256).digest()
    if not hmac.compare_digest(expected, _b64decode(signature_b64)):
        raise TokenError("bad signature")
    try:
        payload = json.loads(_b64decode(payload_b64))
    except (ValueError, TypeError) as exc:
        raise TokenError("undecodable payload") from exc
    expires_at = payload.get("exp")
    if not isinstance(expires_at, (int, float)):
        raise TokenError("missing exp")
    current = time.time() if now is None else now
    if float(expires_at) <= current:
        raise TokenError("expired")
    subject_type = payload.get("subject_type")
    if subject_type not in ALLOWED_KINDS:
        raise TokenError("unknown subject type")
    try:
        org_id = uuid.UUID(str(payload["org_id"]))
        site_raw = payload.get("site_id")
        site_id = uuid.UUID(str(site_raw)) if site_raw else None
    except (KeyError, ValueError, TypeError) as exc:
        raise TokenError("invalid org or site claim") from exc
    return CallerContext(
        subject_id=str(payload.get("sub", "")),
        subject_type=str(subject_type),
        org_id=org_id,
        site_id=site_id,
    )


async def get_caller_context(authorization: Optional[str] = Header(default=None)) -> CallerContext:
    if not authorization or not authorization.lower().startswith("bearer "):
        raise HTTPException(status_code=401, detail="missing bearer token")
    token = authorization.split(" ", 1)[1].strip()
    if not token:
        raise HTTPException(status_code=401, detail="missing bearer token")
    try:
        return decode_token(token, load_settings().token_secret)
    except TokenError as exc:
        raise HTTPException(status_code=401, detail="invalid token: " + str(exc)) from exc


async def require_internal_caller(
    request: Request,
    ctx: CallerContext = Depends(get_caller_context),
) -> CallerContext:
    """Resolve caller class before any query or parameter validation runs."""
    if ctx.subject_type == MEMBER_KIND:
        route = request.scope.get("route")
        route_path = getattr(route, "path", None) or request.url.path
        logger.warning(
            "track.metrics.forbidden caller_class=%s subject=%s route=%s",
            ctx.subject_type,
            ctx.subject_id,
            route_path,
        )
        raise HTTPException(
            status_code=403,
            detail="behavioural metrics are available to internal services and staff only",
        )
    return ctx
