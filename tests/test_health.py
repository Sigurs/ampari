"""Health endpoint and metadata persistence."""

from __future__ import annotations

import httpx
from ampari import buckets as bucket_ops
from ampari import users as user_ops
from ampari.db import check_database, create_engine, create_sessionmaker


def test_healthz_ok(dev_server):
    resp = httpx.get(dev_server.base_url + "/healthz")
    assert resp.status_code == 200
    assert resp.json()["status"] == "ok"


async def test_check_database_true(db):
    assert await check_database(db.engine) is True


async def test_metadata_persists_across_engine_restart(db):
    async with db.sessionmaker() as session:
        await bucket_ops.create_bucket(session, "persist")
        user, _secret = await user_ops.create_user(session, ["persist"])
        key_id = user.access_key_id

    # Simulate a restart: a brand-new engine against the same database URL.
    engine2 = create_engine(db.settings)
    sm2 = create_sessionmaker(engine2)
    try:
        async with sm2() as session:
            bucket = await bucket_ops.get_bucket(session, "persist")
            assert bucket is not None
            fetched = await user_ops.get_user_by_key(session, key_id)
            assert fetched is not None
            assert [g.bucket_name for g in fetched.grants] == ["persist"]
    finally:
        await engine2.dispose()
