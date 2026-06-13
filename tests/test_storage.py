"""Object storage: hostile keys, atomic/interrupted writes, ETag, sweeping."""

from __future__ import annotations

import hashlib
import os
from collections.abc import AsyncIterator

import pytest
from ampari import buckets as bucket_ops


async def _aiter(data: bytes, chunk: int = 4096) -> AsyncIterator[bytes]:
    for i in range(0, len(data), chunk):
        yield data[i : i + chunk]


async def _collect(stream) -> bytes:
    out = b""
    async for c in stream:
        out += c
    return out


@pytest.mark.parametrize(
    "key",
    [
        "../../etc/passwd",
        "a/" + "x" * 900,
        "ünïcödé/文件/🚀.bin",
        "..%2f..%2fwsj",
    ],
)
async def test_hostile_keys_stay_in_data_dir(db, key):
    async with db.sessionmaker() as session:
        bucket = await bucket_ops.create_bucket(session, "hostile")
        payload = b"hello hostile world"
        result = await db.objects.put(session, bucket, key, _aiter(payload), "text/plain", {})
        obj = await db.objects.get(session, bucket, key)

    assert obj is not None
    # Blob lives strictly inside the configured data dir under a UUID name.
    blob_path = db.blobstore.blob_path(bucket.id, obj.blob_id)
    real_root = os.path.realpath(db.settings.data_dir)
    assert os.path.realpath(blob_path).startswith(real_root)
    assert os.path.exists(blob_path)
    assert os.path.basename(blob_path) == obj.blob_id

    got = await _collect(db.objects.stream(bucket, obj))
    assert got == payload
    assert result.etag == hashlib.md5(payload).hexdigest()


async def test_etag_is_md5_hex(db):
    async with db.sessionmaker() as session:
        bucket = await bucket_ops.create_bucket(session, "etag")
        result = await db.objects.put(session, bucket, "empty", _aiter(b""), "text/plain", {})
    assert result.etag == "d41d8cd98f00b204e9800998ecf8427e"


async def test_interrupted_upload_leaves_no_object(db):
    async with db.sessionmaker() as session:
        bucket = await bucket_ops.create_bucket(session, "interrupt")

        async def failing() -> AsyncIterator[bytes]:
            yield b"partial data"
            raise RuntimeError("client disconnected")

        with pytest.raises(RuntimeError):
            await db.objects.put(session, bucket, "k", failing(), "text/plain", {})

        # No row, and no leftover blob in the bucket directory.
        assert await db.objects.get(session, bucket, "k") is None

    bucket_dir = os.path.join(db.settings.blobs_dir, bucket.id)
    leftovers = []
    for _root, _dirs, files in os.walk(bucket_dir):
        leftovers.extend(files)
    assert leftovers == []


async def test_overwrite_replaces_blob_and_keeps_one(db):
    async with db.sessionmaker() as session:
        bucket = await bucket_ops.create_bucket(session, "overwrite")
        r1 = await db.objects.put(session, bucket, "k", _aiter(b"AAAA"), "text/plain", {})
        obj1 = await db.objects.get(session, bucket, "k")
        old_blob = obj1.blob_id

        # A reader that opened the old version keeps reading valid bytes even
        # after the overwrite (atomic rename, stable file handle).
        old_stream = db.objects.stream(bucket, obj1)
        first_chunk = await old_stream.__anext__()

        r2 = await db.objects.put(session, bucket, "k", _aiter(b"BBBBBB"), "text/plain", {})
        rest = await _collect(old_stream)
        assert first_chunk + rest == b"AAAA"

        obj2 = await db.objects.get(session, bucket, "k")
        assert obj2.blob_id != old_blob
        assert obj2.size == 6
        assert r2.etag != r1.etag
        # Old blob deleted after commit.
        assert not db.blobstore.exists(bucket.id, old_blob)
        assert db.blobstore.exists(bucket.id, obj2.blob_id)


async def test_delete_removes_row_and_blob(db):
    async with db.sessionmaker() as session:
        bucket = await bucket_ops.create_bucket(session, "del")
        await db.objects.put(session, bucket, "k", _aiter(b"data"), "text/plain", {})
        obj = await db.objects.get(session, bucket, "k")
        blob_id = obj.blob_id
        deleted = await db.objects.delete(session, bucket, "k")
        assert deleted is True
        assert await db.objects.get(session, bucket, "k") is None
    assert not db.blobstore.exists(bucket.id, blob_id)


async def test_orphan_sweep_deletes_unreferenced_blob(db):
    from ampari.sweep import OrphanSweeper

    # Write a blob with no DB row -> orphan.
    result = await db.blobstore.write("orphan-bucket", _aiter(b"orphaned"))
    path = db.blobstore.blob_path("orphan-bucket", result.blob_id)
    assert os.path.exists(path)

    sweeper = OrphanSweeper(db.sessionmaker, db.blobstore, db.settings)
    deleted = await sweeper.sweep_once()
    assert deleted >= 1
    assert not os.path.exists(path)


async def test_sweep_keeps_referenced_blob(db):
    from ampari.sweep import OrphanSweeper

    async with db.sessionmaker() as session:
        bucket = await bucket_ops.create_bucket(session, "keep")
        await db.objects.put(session, bucket, "k", _aiter(b"keepme"), "text/plain", {})
        obj = await db.objects.get(session, bucket, "k")

    sweeper = OrphanSweeper(db.sessionmaker, db.blobstore, db.settings)
    await sweeper.sweep_once()
    assert db.blobstore.exists(bucket.id, obj.blob_id)
