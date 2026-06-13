"""Admin UI routes: session auth, bucket and user management, audit log view."""

from __future__ import annotations

import hmac

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from sqlalchemy import select
from starlette.requests import Request

from ampari import buckets as bucket_ops
from ampari import users as user_ops
from ampari.admin.templates import render
from ampari.config import Settings
from ampari.models import AuditLogEntry

COOKIE_NAME = "ampari_admin"
SESSION_MAX_AGE = 86400
_SALT = "ampari-admin-session"


def _serializer(settings: Settings) -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(settings.secret_key, salt=_SALT)


def register_admin(app: FastAPI) -> None:
    Admin().register(app)


class Admin:
    def register(self, app: FastAPI) -> None:
        r = app.add_api_route
        r("/admin", self.dashboard, methods=["GET"], include_in_schema=False)
        r("/admin/login", self.login_form, methods=["GET"], include_in_schema=False)
        r("/admin/login", self.login_submit, methods=["POST"], include_in_schema=False)
        r("/admin/logout", self.logout, methods=["POST"], include_in_schema=False)
        r("/admin/buckets", self.buckets, methods=["GET"], include_in_schema=False)
        r("/admin/buckets/create", self.bucket_create, methods=["POST"], include_in_schema=False)
        r(
            "/admin/buckets/{name}/delete",
            self.bucket_delete,
            methods=["POST"],
            include_in_schema=False,
        )
        r(
            "/admin/buckets/{name}/logging",
            self.bucket_logging,
            methods=["POST"],
            include_in_schema=False,
        )
        r("/admin/users", self.users, methods=["GET"], include_in_schema=False)
        r("/admin/users/create", self.user_create, methods=["POST"], include_in_schema=False)
        r("/admin/users/{user_id}", self.user_detail, methods=["GET"], include_in_schema=False)
        r(
            "/admin/users/{user_id}/grant",
            self.user_grant,
            methods=["POST"],
            include_in_schema=False,
        )
        r(
            "/admin/users/{user_id}/revoke",
            self.user_revoke,
            methods=["POST"],
            include_in_schema=False,
        )
        r(
            "/admin/users/{user_id}/delete",
            self.user_delete,
            methods=["POST"],
            include_in_schema=False,
        )
        r("/admin/audit", self.audit, methods=["GET"], include_in_schema=False)

    # -- guards ---------------------------------------------------------------

    def _settings(self, request: Request) -> Settings:
        return request.app.state.settings

    def _ensure_enabled(self, request: Request) -> None:
        if not self._settings(request).admin_enabled:
            raise _NotFound()

    def _current_admin(self, request: Request) -> str | None:
        token = request.cookies.get(COOKIE_NAME)
        if not token:
            return None
        try:
            data = _serializer(self._settings(request)).loads(token, max_age=SESSION_MAX_AGE)
        except BadSignature, SignatureExpired:
            return None
        return data.get("user")

    def _require_admin(self, request: Request) -> str:
        self._ensure_enabled(request)
        user = self._current_admin(request)
        if user is None:
            raise _Redirect("/admin/login")
        return user

    def _audit(self, request: Request, action: str, *, target=None, bucket=None):
        actor = self._current_admin(request) or "?"
        request.app.state.audit.audit_admin(actor, action, target=target, bucket=bucket)

    # -- auth -----------------------------------------------------------------

    async def dashboard(self, request: Request) -> Response:
        try:
            self._require_admin(request)
        except _NotFound:
            return _not_found()
        except _Redirect as r:
            return RedirectResponse(r.url, status_code=303)
        return RedirectResponse("/admin/buckets", status_code=303)

    async def login_form(self, request: Request) -> Response:
        try:
            self._ensure_enabled(request)
        except _NotFound:
            return _not_found()
        return HTMLResponse(render("login"))

    async def login_submit(self, request: Request) -> Response:
        try:
            self._ensure_enabled(request)
        except _NotFound:
            return _not_found()
        settings = self._settings(request)
        form = await request.form()
        username = str(form.get("username", ""))
        password = str(form.get("password", ""))
        user_ok = hmac.compare_digest(username, settings.admin_user or "")
        pass_ok = hmac.compare_digest(password, settings.admin_password or "")
        if not (user_ok and pass_ok):
            return HTMLResponse(render("login", error="Invalid credentials"), status_code=401)
        token = _serializer(settings).dumps({"user": username})
        resp = RedirectResponse("/admin/buckets", status_code=303)
        resp.set_cookie(COOKIE_NAME, token, httponly=True, samesite="lax", max_age=SESSION_MAX_AGE)
        request.app.state.audit.audit_admin(username, "login")
        return resp

    async def logout(self, request: Request) -> Response:
        resp = RedirectResponse("/admin/login", status_code=303)
        resp.delete_cookie(COOKIE_NAME)
        return resp

    # -- buckets --------------------------------------------------------------

    async def buckets(self, request: Request) -> Response:
        async def handler() -> Response:
            sm = request.app.state.sessionmaker
            async with sm() as session:
                rows = await bucket_ops.list_buckets(session)
                data = []
                for b in rows:
                    count, size = await bucket_ops.bucket_stats(session, b.id)
                    data.append(
                        {
                            "name": b.name,
                            "count": count,
                            "size": size,
                            "access_logging": b.access_logging,
                        }
                    )
            return HTMLResponse(self._page(request, "buckets", buckets=data))

        return await _guarded(request, self, handler)

    async def bucket_create(self, request: Request) -> Response:
        async def handler() -> Response:
            form = await request.form()
            name = str(form.get("name", "")).strip()
            sm = request.app.state.sessionmaker
            if not bucket_ops.is_valid_bucket_name(name):
                return self._flash_redirect("/admin/buckets")
            async with sm() as session:
                if await bucket_ops.get_bucket(session, name) is None:
                    await bucket_ops.create_bucket(session, name)
                    self._audit(request, "bucket.create", target=name, bucket=name)
            return RedirectResponse("/admin/buckets", status_code=303)

        return await _guarded(request, self, handler)

    async def bucket_delete(self, request: Request, name: str) -> Response:
        async def handler() -> Response:
            sm = request.app.state.sessionmaker
            async with sm() as session:
                b = await bucket_ops.get_bucket(session, name)
                if b is None:
                    return RedirectResponse("/admin/buckets", status_code=303)
                count = await bucket_ops.count_objects(session, b.id)
                if count > 0:
                    return HTMLResponse(
                        self._page(
                            request,
                            "buckets",
                            buckets=await self._bucket_rows(session),
                            flash=f"Cannot delete {name}: bucket is not empty.",
                        ),
                        status_code=409,
                    )
                await bucket_ops.delete_bucket(session, b)
                self._audit(request, "bucket.delete", target=name, bucket=name)
            return RedirectResponse("/admin/buckets", status_code=303)

        return await _guarded(request, self, handler)

    async def bucket_logging(self, request: Request, name: str) -> Response:
        async def handler() -> Response:
            sm = request.app.state.sessionmaker
            async with sm() as session:
                b = await bucket_ops.get_bucket(session, name)
                if b is not None:
                    b.access_logging = not b.access_logging
                    await session.commit()
                    self._audit(request, "bucket.logging", target=name, bucket=name)
            return RedirectResponse("/admin/buckets", status_code=303)

        return await _guarded(request, self, handler)

    async def _bucket_rows(self, session) -> list[dict]:
        rows = await bucket_ops.list_buckets(session)
        data = []
        for b in rows:
            count, size = await bucket_ops.bucket_stats(session, b.id)
            data.append(
                {"name": b.name, "count": count, "size": size, "access_logging": b.access_logging}
            )
        return data

    # -- users ----------------------------------------------------------------

    async def users(self, request: Request) -> Response:
        async def handler() -> Response:
            sm = request.app.state.sessionmaker
            async with sm() as session:
                rows = await user_ops.list_users(session)
                data = [
                    {
                        "id": u.id,
                        "access_key_id": u.access_key_id,
                        "grant_names": [g.bucket_name for g in u.grants],
                    }
                    for u in rows
                ]
            return HTMLResponse(self._page(request, "users", users=data))

        return await _guarded(request, self, handler)

    async def user_create(self, request: Request) -> Response:
        async def handler() -> Response:
            form = await request.form()
            grants_raw = str(form.get("grants", "")).strip()
            grants = [g.strip() for g in grants_raw.split(",") if g.strip()] if grants_raw else []
            sm = request.app.state.sessionmaker
            async with sm() as session:
                user, secret = await user_ops.create_user(session, grants)
                self._audit(request, "user.create", target=user.access_key_id)
                rows = await user_ops.list_users(session)
                data = [
                    {
                        "id": u.id,
                        "access_key_id": u.access_key_id,
                        "grant_names": [g.bucket_name for g in u.grants],
                    }
                    for u in rows
                ]
            return HTMLResponse(
                self._page(
                    request, "users", users=data, new_secret=secret, new_key=user.access_key_id
                )
            )

        return await _guarded(request, self, handler)

    async def user_detail(self, request: Request, user_id: str) -> Response:
        async def handler() -> Response:
            sm = request.app.state.sessionmaker
            async with sm() as session:
                user = await user_ops.get_user(session, user_id)
                if user is None:
                    return _not_found()
                grants = [g.bucket_name for g in user.grants]
                view = {"id": user.id, "access_key_id": user.access_key_id}
            return HTMLResponse(self._page(request, "user_detail", user=view, grants=grants))

        return await _guarded(request, self, handler)

    async def user_grant(self, request: Request, user_id: str) -> Response:
        async def handler() -> Response:
            form = await request.form()
            bucket = str(form.get("bucket", "")).strip()
            sm = request.app.state.sessionmaker
            async with sm() as session:
                user = await user_ops.get_user(session, user_id)
                if user is not None and bucket:
                    await user_ops.add_grant(session, user, bucket)
                    self._audit(request, "user.grant", target=user.access_key_id, bucket=bucket)
            return RedirectResponse(f"/admin/users/{user_id}", status_code=303)

        return await _guarded(request, self, handler)

    async def user_revoke(self, request: Request, user_id: str) -> Response:
        async def handler() -> Response:
            form = await request.form()
            bucket = str(form.get("bucket", "")).strip()
            sm = request.app.state.sessionmaker
            async with sm() as session:
                user = await user_ops.get_user(session, user_id)
                if user is not None and bucket:
                    await user_ops.remove_grant(session, user, bucket)
                    self._audit(request, "user.revoke", target=user.access_key_id, bucket=bucket)
            return RedirectResponse(f"/admin/users/{user_id}", status_code=303)

        return await _guarded(request, self, handler)

    async def user_delete(self, request: Request, user_id: str) -> Response:
        async def handler() -> Response:
            sm = request.app.state.sessionmaker
            async with sm() as session:
                user = await user_ops.get_user(session, user_id)
                if user is not None:
                    key = user.access_key_id
                    await user_ops.delete_user(session, user)
                    self._audit(request, "user.delete", target=key)
            return RedirectResponse("/admin/users", status_code=303)

        return await _guarded(request, self, handler)

    # -- audit ----------------------------------------------------------------

    async def audit(self, request: Request) -> Response:
        async def handler() -> Response:
            bucket_filter = request.query_params.get("bucket") or None
            sm = request.app.state.sessionmaker
            async with sm() as session:
                stmt = select(AuditLogEntry).order_by(AuditLogEntry.ts.desc()).limit(500)
                if bucket_filter:
                    stmt = stmt.where(AuditLogEntry.bucket == bucket_filter)
                entries = list((await session.execute(stmt)).scalars().all())
                views = [e.to_event() for e in entries]
            return HTMLResponse(
                self._page(request, "audit", entries=views, bucket_filter=bucket_filter)
            )

        return await _guarded(request, self, handler)

    # -- rendering helpers ----------------------------------------------------

    def _page(self, request: Request, template: str, **ctx) -> str:
        ctx.setdefault("audit_enabled", self._settings(request).audit_log)
        ctx.setdefault("flash", None)
        return render(template, **ctx)

    def _flash_redirect(self, url: str) -> Response:
        return RedirectResponse(url, status_code=303)


class _Redirect(Exception):
    def __init__(self, url: str) -> None:
        self.url = url


class _NotFound(Exception):
    pass


def _not_found() -> Response:
    return Response(status_code=404)


async def _guarded(request: Request, admin: Admin, handler) -> Response:
    """Require an authenticated admin, then run the async handler.

    Guard failures translate to a 404 (admin disabled) or a redirect to login.
    """
    try:
        admin._require_admin(request)
    except _NotFound:
        return _not_found()
    except _Redirect as r:
        return RedirectResponse(r.url, status_code=303)

    return await handler()
