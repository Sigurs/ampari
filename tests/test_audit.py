"""Audit + access logging: persistence, JSON stdout, toggle, failure isolation."""

from __future__ import annotations

import contextlib
import dataclasses
import json
import re
import time

import httpx
from ampari.audit import AuditService
from ampari.models import AuditLogEntry
from sqlalchemy import select
from tests.conftest import make_s3_client

ADMIN_ENV = {"AMPARI_ADMIN_USER": "root", "AMPARI_ADMIN_PASSWORD": "s3cr3t"}


async def test_access_event_persisted_and_json_stdout(db, capsys):
    svc = AuditService(db.sessionmaker, db.settings)
    svc.start()
    svc.access(access_key_id="AKIA", operation="GetObject", bucket="b", object_key="k", status=200)
    await svc.drain()
    await svc.stop()

    out = capsys.readouterr().out
    json_lines = [json.loads(line) for line in out.splitlines() if line.startswith("{")]
    assert json_lines, "expected a JSON line on stdout"
    event = json_lines[-1]
    assert event["kind"] == "access"
    assert event["operation"] == "GetObject"
    assert event["bucket"] == "b"
    assert event["object_key"] == "k"
    assert event["status"] == 200
    assert event["access_key_id"] == "AKIA"

    async with db.sessionmaker() as session:
        rows = list((await session.execute(select(AuditLogEntry))).scalars().all())
    assert len(rows) == 1
    assert rows[0].operation == "GetObject"


async def test_admin_audit_respects_flag(db):
    # Disabled: audit_admin is a no-op.
    off = AuditService(db.sessionmaker, db.settings)  # db.settings.audit_log is False
    off.start()
    off.audit_admin("root", "bucket.create", target="x")
    await off.drain()
    await off.stop()
    async with db.sessionmaker() as session:
        count = len(list((await session.execute(select(AuditLogEntry))).scalars().all()))
    assert count == 0

    # Enabled: the action is recorded.
    on_settings = dataclasses.replace(db.settings, audit_log=True)
    on = AuditService(db.sessionmaker, on_settings)
    on.start()
    on.audit_admin("root", "user.delete", target="MS3ABC")
    await on.drain()
    await on.stop()
    async with db.sessionmaker() as session:
        rows = list((await session.execute(select(AuditLogEntry))).scalars().all())
    assert len(rows) == 1
    assert rows[0].action == "user.delete"
    assert rows[0].target == "MS3ABC"
    assert rows[0].actor == "root"


async def test_log_failure_does_not_raise(db, capsys):
    class _BoomSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        def add(self, _obj):
            pass

        async def commit(self):
            raise RuntimeError("database is down")

    def boom_sessionmaker():
        return _BoomSession()

    svc = AuditService(boom_sessionmaker, db.settings)
    svc.start()
    svc.access(access_key_id="AKIA", operation="PutObject", bucket="b", object_key="k", status=200)
    await svc.drain()  # must not raise even though the DB write fails
    await svc.stop()

    captured = capsys.readouterr()
    assert "audit write failed" in captured.err
    # The event still reached stdout (emitted before the DB write).
    assert any(line.startswith("{") for line in captured.out.splitlines())


def _poll_audit_page(client: httpx.Client, bucket: str, needle: str, timeout: float = 5.0) -> str:
    deadline = time.time() + timeout
    last = ""
    while time.time() < deadline:
        last = client.get(f"/admin/audit?bucket={bucket}").text
        if needle in last:
            return last
        time.sleep(0.1)
    return last


def test_denied_request_logged_and_off_by_default(server_factory):
    server = server_factory(**ADMIN_ENV)
    admin = httpx.Client(base_url=server.base_url, follow_redirects=False)
    admin.post("/admin/login", data={"username": "root", "password": "s3cr3t"})

    # A bucket with access logging ON, and a bucket left OFF.
    admin.post("/admin/buckets/create", data={"name": "logged"})
    admin.post("/admin/buckets/logged/logging")  # toggle on
    admin.post("/admin/buckets/create", data={"name": "quiet"})

    # A user granted only to "quiet" — can authenticate but not touch "logged".
    create_resp = admin.post("/admin/users/create", data={"grants": "quiet"})
    key = re.search(r"Access key id: <code>([^<]+)</code>", create_resp.text).group(1)
    secret = re.search(r"Secret access key: <code>([^<]+)</code>", create_resp.text).group(1)

    s3 = make_s3_client(server.base_url, key, secret)

    # Denied GET on the logged bucket -> 403, and it must be access-logged.
    with contextlib.suppress(Exception):  # boto3 raises on 403
        s3.get_object(Bucket="logged", Key="nope")

    page = _poll_audit_page(admin, "logged", key)
    assert key in page
    assert "403" in page

    # Operations on the non-logging bucket leave no access entries.
    s3.put_object(Bucket="quiet", Key="k", Body=b"x")
    s3.get_object(Bucket="quiet", Key="k")
    time.sleep(0.3)
    quiet_page = admin.get("/admin/audit?bucket=quiet").text
    # No access rows for quiet (admin bucket.create is an admin entry only if
    # audit is enabled, which it is not here).
    assert "GetObject" not in quiet_page
    assert "PutObject" not in quiet_page
