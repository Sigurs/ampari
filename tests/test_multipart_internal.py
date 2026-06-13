"""Service-level multipart tests: no-copy completion, cleanup, sweeper, concurrency."""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import AsyncIterator

import pytest
from ampari import buckets as bucket_ops
from ampari.models import MultipartUpload, ObjectSegment
from ampari.multipart import MultipartService
from ampari.s3.errors import S3Error
from ampari.sweep import OrphanSweeper
from sqlalchemy import select

MIB = 1024 * 1024


async def _aiter(data: bytes, chunk: int = 1 << 20) -> AsyncIterator[bytes]:
    for i in range(0, len(data), chunk):
        yield data[i : i + chunk]


async def _collect(stream) -> bytes:
    out = b""
    async for c in stream:
        out += c
    return out


def _service(db) -> MultipartService:
    return MultipartService(db.blobstore, db.objects)


async def _upload_part(mp, session, bucket, upload_id, n, data):
    return await mp.upload_part(session, bucket, upload_id, n, _aiter(data))


# -- 6.3 completion does not rewrite bytes ----------------------------------


async def test_complete_promotes_part_blobs_without_copying(db):
    mp = _service(db)
    async with db.sessionmaker() as session:
        bucket = await bucket_ops.create_bucket(session, "nocopy")
        upload = await mp.create(session, bucket, "obj", "application/octet-stream", {})
        p1 = await _upload_part(mp, session, bucket, upload.id, 1, b"A" * (6 * MIB))
        p2 = await _upload_part(mp, session, bucket, upload.id, 2, b"B" * (2 * MIB))
        part_blobs = [p1.blob_id, p2.blob_id]

        result = await mp.complete(
            session,
            bucket,
            "obj",
            upload.id,
            [(1, p1.etag), (2, p2.etag)],
        )
        # The object's segment blob ids are exactly the part blob ids (in order):
        # no new blob was written to hold the object bytes.
        seg_rows = (
            (
                await session.execute(
                    select(ObjectSegment)
                    .where(ObjectSegment.object_id == result.object.id)
                    .order_by(ObjectSegment.seq)
                )
            )
            .scalars()
            .all()
        )
        assert [s.blob_id for s in seg_rows] == part_blobs

        expected_etag = (
            hashlib.md5(bytes.fromhex(p1.etag) + bytes.fromhex(p2.etag)).hexdigest() + "-2"
        )
        assert result.etag == expected_etag

        # All segment blobs exist on disk.
        for blob_id in part_blobs:
            assert db.blobstore.exists(bucket.id, blob_id)

        # Deleting the object removes every segment blob.
        await db.objects.delete(session, bucket, "obj")
    for blob_id in part_blobs:
        assert not db.blobstore.exists(bucket.id, blob_id)


# -- 6.5 omitted parts are excluded and cleaned up --------------------------


async def test_omitted_part_excluded_and_blob_removed(db):
    mp = _service(db)
    async with db.sessionmaker() as session:
        bucket = await bucket_ops.create_bucket(session, "omit")
        upload = await mp.create(session, bucket, "obj", "application/octet-stream", {})
        p1 = await _upload_part(mp, session, bucket, upload.id, 1, b"A" * (6 * MIB))
        p2 = await _upload_part(mp, session, bucket, upload.id, 2, b"B" * (6 * MIB))
        p3 = await _upload_part(mp, session, bucket, upload.id, 3, b"C" * (1 * MIB))
        omitted_blob = p2.blob_id

        # Complete listing only parts 1 and 3.
        result = await mp.complete(session, bucket, "obj", upload.id, [(1, p1.etag), (3, p3.etag)])
        obj = await db.objects.get(session, bucket, "obj")
        assert obj.size == 7 * MIB
        data = await _collect(db.objects.stream(bucket, obj))
        assert data == b"A" * (6 * MIB) + b"C" * (1 * MIB)
        assert result.object.id == obj.id

    # The omitted part's blob was unlinked; the kept parts survive.
    assert not db.blobstore.exists(bucket.id, omitted_blob)
    assert db.blobstore.exists(bucket.id, p1.blob_id)
    assert db.blobstore.exists(bucket.id, p3.blob_id)


# -- 6.7 sweeper ------------------------------------------------------------


async def test_sweep_preserves_live_parts_and_segments(db):
    mp = _service(db)
    async with db.sessionmaker() as session:
        bucket = await bucket_ops.create_bucket(session, "sweep")
        # A live upload with one part.
        live = await mp.create(session, bucket, "live", "application/octet-stream", {})
        part = await _upload_part(mp, session, bucket, live.id, 1, b"A" * (6 * MIB))
        # A completed multipart object.
        done = await mp.create(session, bucket, "done", "application/octet-stream", {})
        dp1 = await _upload_part(mp, session, bucket, done.id, 1, b"X" * (6 * MIB))
        dp2 = await _upload_part(mp, session, bucket, done.id, 2, b"Y" * (1 * MIB))
        await mp.complete(session, bucket, "done", done.id, [(1, dp1.etag), (2, dp2.etag)])

    # Threshold is 0 in the db fixture, so every blob is sweep-eligible by age;
    # retention is large, so the live upload is not expired.
    sweeper = OrphanSweeper(db.sessionmaker, db.blobstore, db.settings, mp)
    await sweeper.sweep_once()

    assert db.blobstore.exists(bucket.id, part.blob_id)  # live part survives
    assert db.blobstore.exists(bucket.id, dp1.blob_id)  # segment blobs survive
    assert db.blobstore.exists(bucket.id, dp2.blob_id)


async def test_sweep_expires_stale_upload(db):
    mp = _service(db)
    async with db.sessionmaker() as session:
        bucket = await bucket_ops.create_bucket(session, "stale")
        upload = await mp.create(session, bucket, "obj", "application/octet-stream", {})
        part = await _upload_part(mp, session, bucket, upload.id, 1, b"A" * (6 * MIB))
        upload_id = upload.id

    sweeper = OrphanSweeper(db.sessionmaker, db.blobstore, db.settings, mp)
    sweeper.multipart_retention = -10  # force every upload past retention
    await sweeper.sweep_once()

    # Upload row and part blob are both gone.
    async with db.sessionmaker() as session:
        gone = (
            await session.execute(select(MultipartUpload).where(MultipartUpload.id == upload_id))
        ).scalar_one_or_none()
        assert gone is None
    assert not db.blobstore.exists(bucket.id, part.blob_id)


async def test_presigned_upload_part_authenticates(dev_server):
    import urllib.request

    from tests.conftest import make_s3_client

    c = make_s3_client(dev_server.base_url, "presignmp", "presignmp")
    c.create_bucket(Bucket="presignmp")
    uid = c.create_multipart_upload(Bucket="presignmp", Key="k")["UploadId"]

    url = c.generate_presigned_url(
        "upload_part",
        Params={"Bucket": "presignmp", "Key": "k", "UploadId": uid, "PartNumber": 1},
        ExpiresIn=300,
    )
    body = b"Z" * (6 * MIB)
    req = urllib.request.Request(url, data=body, method="PUT")
    with urllib.request.urlopen(req) as resp:
        assert resp.status == 200

    parts = c.list_parts(Bucket="presignmp", Key="k", UploadId=uid)["Parts"]
    assert len(parts) == 1
    assert parts[0]["Size"] == len(body)


# -- 6.8 concurrent complete vs abort ---------------------------------------


async def test_concurrent_complete_and_abort_single_winner(db):
    mp = _service(db)
    async with db.sessionmaker() as session:
        bucket = await bucket_ops.create_bucket(session, "race")
        upload = await mp.create(session, bucket, "obj", "application/octet-stream", {})
        p1 = await _upload_part(mp, session, bucket, upload.id, 1, b"A" * (6 * MIB))
        p2 = await _upload_part(mp, session, bucket, upload.id, 2, b"B" * (1 * MIB))
        upload_id = upload.id
        manifest = [(1, p1.etag), (2, p2.etag)]
        bucket_id = bucket.id

    async def do_complete():
        async with db.sessionmaker() as s:
            b = await bucket_ops.get_bucket(s, "race")
            return await mp.complete(s, b, "obj", upload_id, manifest)

    async def do_abort():
        async with db.sessionmaker() as s:
            b = await bucket_ops.get_bucket(s, "race")
            return await mp.abort(s, b, upload_id)

    results = await asyncio.gather(do_complete(), do_abort(), return_exceptions=True)
    no_such = [r for r in results if isinstance(r, S3Error) and r.code == "NoSuchUpload"]
    other_errors = [
        r for r in results if isinstance(r, BaseException) and not isinstance(r, S3Error)
    ]
    # Exactly one operation saw the upload already gone.
    assert len(no_such) == 1, results
    assert other_errors == [], other_errors

    # The upload id is unusable afterwards regardless of which side won.
    async with db.sessionmaker() as session:
        b = await bucket_ops.get_bucket(session, "race")
        with pytest.raises(S3Error) as ei:
            await mp.list_parts(session, b, upload_id, 1000, 0)
        assert ei.value.code == "NoSuchUpload"
        # No orphaned part rows remain referencing a deleted upload.
        leftover = (
            await session.execute(select(MultipartUpload).where(MultipartUpload.id == upload_id))
        ).scalar_one_or_none()
        assert leftover is None

    # If complete won, segment blobs survive; if abort won, part blobs are gone.
    completed = any(not isinstance(r, BaseException) for r in results if r is not None)
    if completed:
        async with db.sessionmaker() as session:
            b = await bucket_ops.get_bucket(session, "race")
            obj = await db.objects.get(session, b, "obj")
            assert obj is not None
            data = await _collect(db.objects.stream(b, obj))
            assert data == b"A" * (6 * MIB) + b"B" * (1 * MIB)
    else:
        for blob in (p1.blob_id, p2.blob_id):
            assert not db.blobstore.exists(bucket_id, blob)
