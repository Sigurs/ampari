"""Multipart upload service: sessions, parts, completion, and listing.

Part bytes are stored as ordinary blobs (same ``BlobStore`` as single-part
objects). Completion does not copy bytes — the part blobs become the completed
object's ``object_segments``, so a hundred-GB object completes in time
proportional to the part count and needs no extra disk. The database
transaction is the only serialization point, exactly as in
:class:`ampari.objects.ObjectService`.
"""

from __future__ import annotations

import hashlib
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from ampari.blobstore import BlobStore
from ampari.models import Bucket, MultipartPart, MultipartUpload, Object, ObjectSegment
from ampari.objects import ObjectService
from ampari.s3.errors import S3Error

# S3's minimum size for every part except the last.
MIN_PART_SIZE = 5 * 1024 * 1024
MAX_PART_NUMBER = 10000


def _norm_etag(etag: str) -> str:
    """Strip surrounding quotes/whitespace so manifest ETags compare equal."""
    return etag.strip().strip('"')


@dataclass(frozen=True)
class CompleteResult:
    object: Object
    etag: str


@dataclass(frozen=True)
class PartListing:
    upload: MultipartUpload
    parts: list[MultipartPart]
    is_truncated: bool
    next_part_number_marker: int | None


@dataclass(frozen=True)
class UploadListing:
    uploads: list[MultipartUpload]
    is_truncated: bool
    next_key_marker: str | None
    next_upload_id_marker: str | None


def _no_such_upload(upload_id: str) -> S3Error:
    return S3Error("NoSuchUpload", "the specified upload does not exist", resource=upload_id)


class MultipartService:
    def __init__(self, blobstore: BlobStore, objects: ObjectService) -> None:
        self.blobstore = blobstore
        self.objects = objects

    async def create(
        self,
        session: AsyncSession,
        bucket: Bucket,
        key: str,
        content_type: str,
        user_metadata: dict[str, str],
    ) -> MultipartUpload:
        upload = MultipartUpload(
            bucket_id=bucket.id,
            key=key,
            content_type=content_type,
            user_metadata=user_metadata,
        )
        session.add(upload)
        await session.commit()
        await session.refresh(upload)
        return upload

    async def get_upload(
        self, session: AsyncSession, bucket: Bucket, upload_id: str
    ) -> MultipartUpload | None:
        stmt = select(MultipartUpload).where(
            MultipartUpload.id == upload_id, MultipartUpload.bucket_id == bucket.id
        )
        return (await session.execute(stmt)).scalar_one_or_none()

    async def _lock_part(
        self, session: AsyncSession, upload_id: str, part_number: int
    ) -> MultipartPart | None:
        stmt = (
            select(MultipartPart)
            .where(
                MultipartPart.upload_id == upload_id,
                MultipartPart.part_number == part_number,
            )
            .with_for_update()
        )
        return (await session.execute(stmt)).scalar_one_or_none()

    async def upload_part(
        self,
        session: AsyncSession,
        bucket: Bucket,
        upload_id: str,
        part_number: int,
        chunks: AsyncIterator[bytes],
    ) -> MultipartPart:
        if not 1 <= part_number <= MAX_PART_NUMBER:
            raise S3Error("InvalidArgument", "part number must be between 1 and 10000")

        # Capture the id before any rollback expires the ORM object, so the
        # post-rollback blob cleanup below never triggers a sync-context reload.
        bucket_id = bucket.id

        # The blob write consumes the request body; a missing upload surfaces as
        # a foreign-key IntegrityError on insert below (handled as NoSuchUpload).
        # Draining the body this way avoids deadlocking a client mid-upload.
        result = await self.blobstore.write(bucket_id, chunks)
        old_blob_id: str | None = None
        try:
            existing = await self._lock_part(session, upload_id, part_number)
            if existing is not None:
                old_blob_id = existing.blob_id
                existing.blob_id = result.blob_id
                existing.size = result.size
                existing.etag = result.md5_hex
                part = existing
            else:
                part = MultipartPart(
                    upload_id=upload_id,
                    part_number=part_number,
                    blob_id=result.blob_id,
                    size=result.size,
                    etag=result.md5_hex,
                )
                session.add(part)
            await session.commit()
        except IntegrityError:
            # Either a concurrent insert of the same part number won the unique
            # race, or the upload was aborted out from under us (FK violation).
            await session.rollback()
            existing = await self._lock_part(session, upload_id, part_number)
            if existing is None:
                await self.blobstore.delete(bucket_id, result.blob_id)
                raise _no_such_upload(upload_id) from None
            old_blob_id = existing.blob_id
            existing.blob_id = result.blob_id
            existing.size = result.size
            existing.etag = result.md5_hex
            part = existing
            await session.commit()
        except BaseException:
            await session.rollback()
            await self.blobstore.delete(bucket_id, result.blob_id)
            raise

        if old_blob_id and old_blob_id != result.blob_id:
            await self.blobstore.delete(bucket_id, old_blob_id)
        await session.refresh(part)
        return part

    async def abort(self, session: AsyncSession, bucket: Bucket, upload_id: str) -> None:
        stmt = (
            select(MultipartUpload)
            .where(MultipartUpload.id == upload_id, MultipartUpload.bucket_id == bucket.id)
            .with_for_update()
        )
        upload = (await session.execute(stmt)).scalar_one_or_none()
        if upload is None:
            raise _no_such_upload(upload_id)
        bucket_id = bucket.id
        blobs = await self._part_blob_ids(session, upload_id)
        if not await self._delete_upload_row(session, upload_id):
            # Lost a race with a concurrent complete/abort: the row is gone.
            await session.rollback()
            raise _no_such_upload(upload_id)
        await session.commit()
        for blob_id in blobs:
            await self.blobstore.delete(bucket_id, blob_id)

    async def _part_blob_ids(self, session: AsyncSession, upload_id: str) -> list[str]:
        stmt = select(MultipartPart.blob_id).where(MultipartPart.upload_id == upload_id)
        return list((await session.execute(stmt)).scalars().all())

    async def _delete_upload_row(self, session: AsyncSession, upload_id: str) -> bool:
        """Conditionally delete the upload row; part rows cascade at the DB level.

        Returns True if this caller deleted the row, False if it was already
        gone — the cross-engine way to pick exactly one winner when Complete and
        Abort race (``FOR UPDATE`` is a no-op on SQLite)."""
        result = await session.execute(
            delete(MultipartUpload).where(MultipartUpload.id == upload_id)
        )
        return result.rowcount > 0

    async def complete(
        self,
        session: AsyncSession,
        bucket: Bucket,
        key: str,
        upload_id: str,
        manifest: list[tuple[int, str]],
    ) -> CompleteResult:
        upload_stmt = (
            select(MultipartUpload)
            .where(MultipartUpload.id == upload_id, MultipartUpload.bucket_id == bucket.id)
            .with_for_update()
        )
        upload = (await session.execute(upload_stmt)).scalar_one_or_none()
        if upload is None:
            raise _no_such_upload(upload_id)

        parts_stmt = (
            select(MultipartPart)
            .where(MultipartPart.upload_id == upload_id)
            .order_by(MultipartPart.part_number)
        )
        all_parts = list((await session.execute(parts_stmt)).scalars().all())
        parts_by_num = {p.part_number: p for p in all_parts}

        selected = self._validate_manifest(manifest, parts_by_num)

        etag = self._multipart_etag(selected)
        total_size = sum(p.size for p in selected)
        selected_blobs = {p.blob_id for p in selected}

        # One transaction: upsert the object row, attach segments, drop the upload.
        obj_stmt = (
            select(Object).where(Object.bucket_id == bucket.id, Object.key == key).with_for_update()
        )
        existing_obj = (await session.execute(obj_stmt)).scalar_one_or_none()
        old_blobs: list[str] = []
        if existing_obj is not None:
            old_blobs = await self.objects._take_old_blobs(session, existing_obj)
            existing_obj.blob_id = None
            existing_obj.size = total_size
            existing_obj.etag = etag
            existing_obj.content_type = upload.content_type
            existing_obj.user_metadata = upload.user_metadata
            obj = existing_obj
        else:
            obj = Object(
                bucket_id=bucket.id,
                key=key,
                blob_id=None,
                size=total_size,
                etag=etag,
                content_type=upload.content_type,
                user_metadata=upload.user_metadata,
            )
            session.add(obj)
            await session.flush()  # assign obj.id for the segment FKs

        for seq, part in enumerate(selected):
            session.add(
                ObjectSegment(object_id=obj.id, seq=seq, blob_id=part.blob_id, size=part.size)
            )
        bucket_id = bucket.id
        # Drop the upload last; if it was deleted by a concurrent abort/complete,
        # this whole transaction rolls back and the upload stays the winner's.
        if not await self._delete_upload_row(session, upload_id):
            await session.rollback()
            raise _no_such_upload(upload_id)
        await session.commit()

        # Only leftovers get unlinked: omitted parts and the replaced object's
        # former blobs. Selected part blobs are now live as segments.
        leftover = [p.blob_id for p in all_parts if p.blob_id not in selected_blobs]
        leftover += [b for b in old_blobs if b not in selected_blobs]
        for blob_id in leftover:
            await self.blobstore.delete(bucket_id, blob_id)

        await session.refresh(obj)
        return CompleteResult(object=obj, etag=etag)

    def _validate_manifest(
        self, manifest: list[tuple[int, str]], parts_by_num: dict[int, MultipartPart]
    ) -> list[MultipartPart]:
        if not manifest:
            raise S3Error("MalformedXML", "the completion request lists no parts")

        prev = 0
        selected: list[MultipartPart] = []
        for part_number, client_etag in manifest:
            if part_number <= prev:
                raise S3Error(
                    "InvalidPartOrder",
                    "the list of parts was not in ascending order by part number",
                )
            prev = part_number
            part = parts_by_num.get(part_number)
            if part is None or _norm_etag(part.etag) != _norm_etag(client_etag):
                raise S3Error(
                    "InvalidPart",
                    "one or more of the specified parts could not be found or the "
                    "ETag did not match the part's entity",
                )
            selected.append(part)

        for part in selected[:-1]:
            if part.size < MIN_PART_SIZE:
                raise S3Error(
                    "EntityTooSmall",
                    "a part other than the last was smaller than the 5 MiB minimum",
                )
        return selected

    def _multipart_etag(self, parts: list[MultipartPart]) -> str:
        digest = hashlib.md5(b"".join(bytes.fromhex(_norm_etag(p.etag)) for p in parts))
        return f"{digest.hexdigest()}-{len(parts)}"

    async def list_parts(
        self,
        session: AsyncSession,
        bucket: Bucket,
        upload_id: str,
        max_parts: int,
        part_number_marker: int,
    ) -> PartListing:
        upload = await self.get_upload(session, bucket, upload_id)
        if upload is None:
            raise _no_such_upload(upload_id)
        stmt = select(MultipartPart).where(MultipartPart.upload_id == upload_id)
        if part_number_marker:
            stmt = stmt.where(MultipartPart.part_number > part_number_marker)
        stmt = stmt.order_by(MultipartPart.part_number).limit(max_parts + 1)
        rows = list((await session.execute(stmt)).scalars().all())
        truncated = len(rows) > max_parts
        rows = rows[:max_parts]
        next_marker = rows[-1].part_number if truncated and rows else None
        return PartListing(upload, rows, truncated, next_marker)

    async def list_uploads(
        self,
        session: AsyncSession,
        bucket: Bucket,
        prefix: str,
        max_uploads: int,
        key_marker: str,
        upload_id_marker: str,
    ) -> UploadListing:
        stmt = select(MultipartUpload).where(MultipartUpload.bucket_id == bucket.id)
        if prefix:
            stmt = stmt.where(MultipartUpload.key.startswith(prefix))
        if key_marker:
            if upload_id_marker:
                stmt = stmt.where(
                    or_(
                        MultipartUpload.key > key_marker,
                        and_(
                            MultipartUpload.key == key_marker,
                            MultipartUpload.id > upload_id_marker,
                        ),
                    )
                )
            else:
                stmt = stmt.where(MultipartUpload.key > key_marker)
        stmt = stmt.order_by(MultipartUpload.key, MultipartUpload.id).limit(max_uploads + 1)
        rows = list((await session.execute(stmt)).scalars().all())
        truncated = len(rows) > max_uploads
        rows = rows[:max_uploads]
        next_key = rows[-1].key if truncated and rows else None
        next_uid = rows[-1].id if truncated and rows else None
        return UploadListing(rows, truncated, next_key, next_uid)

    async def expire_stale(self, session: AsyncSession, *, retention: int) -> int:
        """Delete uploads older than ``retention`` seconds; return the count.

        Rows go in one transaction, then their part blobs are unlinked — any
        blob missed between commit and unlink is unreferenced and collected by
        the next orphan pass.
        """
        cutoff = datetime.now(UTC) - timedelta(seconds=retention)
        stmt = select(MultipartUpload).where(MultipartUpload.created_at < cutoff).with_for_update()
        stale = list((await session.execute(stmt)).scalars().all())
        if not stale:
            return 0
        to_unlink: list[tuple[str, str]] = []
        for upload in stale:
            for blob_id in await self._part_blob_ids(session, upload.id):
                to_unlink.append((upload.bucket_id, blob_id))
            await session.delete(upload)
        await session.commit()
        for bucket_id, blob_id in to_unlink:
            await self.blobstore.delete(bucket_id, blob_id)
        return len(stale)
