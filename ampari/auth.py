"""Credential resolution and request authentication.

Ties the pure SigV4 machinery in :mod:`ampari.sigv4` to stored users and
the devAuth fallback. Never logs secrets or signatures.
"""

from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload
from starlette.requests import Request

from ampari import sigv4
from ampari.config import Settings
from ampari.models import User
from ampari.s3.errors import S3Error


@dataclass(frozen=True)
class AuthContext:
    access_key_id: str
    allowed_buckets: frozenset[str]
    dev_synthetic: bool

    def can_access(self, bucket_name: str) -> bool:
        return bucket_name in self.allowed_buckets


def _header_lookup(request: Request):
    def lookup(name: str) -> str | None:
        # Starlette headers are case-insensitive.
        return request.headers.get(name)

    return lookup


def _raw_path(request: Request) -> str:
    raw = request.scope.get("raw_path")
    if raw:
        return raw.decode("latin-1")
    return request.url.path


def _raw_query(request: Request) -> str:
    qs = request.scope.get("query_string", b"")
    return qs.decode("latin-1")


async def authenticate(request: Request, session: AsyncSession, settings: Settings) -> AuthContext:
    """Verify SigV4 and resolve the caller's allowed buckets, or raise S3Error."""
    query_params = dict(request.query_params)
    is_presigned = "X-Amz-Signature" in query_params
    auth_header = request.headers.get("authorization")

    try:
        if is_presigned:
            parsed = sigv4.parse_presigned(query_params)
        elif auth_header:
            parsed = sigv4.parse_authorization_header(auth_header, _header_lookup(request))
        else:
            raise S3Error("AccessDenied", "missing authentication credentials")
    except sigv4.SignatureError as exc:
        raise S3Error(exc.code, exc.message) from exc

    # Record the access key id (never the secret/signature) so access logs can
    # attribute even failed requests.
    request.state.access_key_id = parsed.access_key_id

    if is_presigned and sigv4.is_presigned_expired(parsed):
        raise S3Error("AccessDenied", "request has expired")

    secret, allowed_buckets, dev_synthetic = await _resolve_credential(
        parsed.access_key_id, session, settings
    )

    ok = sigv4.verify(
        secret,
        parsed,
        request.method,
        _raw_path(request),
        _raw_query(request),
        _header_lookup(request),
    )
    if not ok:
        raise S3Error("SignatureDoesNotMatch", "the request signature does not match")

    return AuthContext(
        access_key_id=parsed.access_key_id,
        allowed_buckets=allowed_buckets,
        dev_synthetic=dev_synthetic,
    )


async def _resolve_credential(
    access_key_id: str, session: AsyncSession, settings: Settings
) -> tuple[str, frozenset[str], bool]:
    stmt = (
        select(User).options(selectinload(User.grants)).where(User.access_key_id == access_key_id)
    )
    user = (await session.execute(stmt)).scalar_one_or_none()
    if user is not None:
        grants = frozenset(g.bucket_name for g in user.grants)
        return user.secret_access_key, grants, False

    if settings.dev_auth:
        # Synthesize bucket == key id == secret, scoped to that one bucket.
        return access_key_id, frozenset({access_key_id}), True

    raise S3Error("InvalidAccessKeyId", "the access key id does not exist")
