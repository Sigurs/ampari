"""Object service: the bridge between the blob store and metadata rows.

Every mutation follows the same discipline: write the blob first, then commit
the metadata row, then delete any blob the commit replaced. The database
transaction (with ``SELECT ... FOR UPDATE`` on PostgreSQL) is the only
serialization point between instances — no lock files, no cross-instance chatter.

An object's bytes are either a single ``blob_id`` (PutObject/CopyObject) or an
ordered sequence of ``object_segments`` rows (CompleteMultipartUpload). Reads
stitch across whichever form the object uses.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ampari.blobstore import BlobStore
from ampari.models import Bucket, Object, ObjectSegment


@dataclass(frozen=True)
class PutResult:
    object: Object
    etag: str


class ObjectService:
    def __init__(self, blobstore: BlobStore) -> None:
        self.blobstore = blobstore

    async def put(
        self,
        session: AsyncSession,
        bucket: Bucket,
        key: str,
        chunks: AsyncIterator[bytes],
        content_type: str,
        user_metadata: dict[str, str],
    ) -> PutResult:
        result = await self.blobstore.write(bucket.id, chunks)
        old_blobs: list[str] = []
        try:
            stmt = (
                select(Object)
                .where(Object.bucket_id == bucket.id, Object.key == key)
                .with_for_update()
            )
            existing = (await session.execute(stmt)).scalar_one_or_none()
            if existing is not None:
                old_blobs = await self._take_old_blobs(session, existing)
                existing.blob_id = result.blob_id
                existing.size = result.size
                existing.etag = result.md5_hex
                existing.content_type = content_type
                existing.user_metadata = user_metadata
                obj = existing
            else:
                obj = Object(
                    bucket_id=bucket.id,
                    key=key,
                    blob_id=result.blob_id,
                    size=result.size,
                    etag=result.md5_hex,
                    content_type=content_type,
                    user_metadata=user_metadata,
                )
                session.add(obj)
            await session.commit()
        except IntegrityError:
            # A concurrent insert won the unique (bucket, key) race; retry as update.
            await session.rollback()
            stmt = (
                select(Object)
                .where(Object.bucket_id == bucket.id, Object.key == key)
                .with_for_update()
            )
            existing = (await session.execute(stmt)).scalar_one()
            old_blobs = await self._take_old_blobs(session, existing)
            existing.blob_id = result.blob_id
            existing.size = result.size
            existing.etag = result.md5_hex
            existing.content_type = content_type
            existing.user_metadata = user_metadata
            obj = existing
            await session.commit()
        except BaseException:
            await session.rollback()
            await self.blobstore.delete(bucket.id, result.blob_id)
            raise

        for blob_id in old_blobs:
            if blob_id != result.blob_id:
                await self.blobstore.delete(bucket.id, blob_id)

        await session.refresh(obj)
        return PutResult(object=obj, etag=result.md5_hex)

    async def _take_old_blobs(self, session: AsyncSession, obj: Object) -> list[str]:
        """Collect the blobs backing ``obj`` and remove any segment rows.

        Returns every blob id the object referenced (single blob and/or segment
        blobs) so the caller can unlink them after the commit. Segment rows are
        deleted in-session; the single ``blob_id`` is just reported.
        """
        blobs: list[str] = []
        if obj.blob_id is not None:
            blobs.append(obj.blob_id)
        seg_stmt = select(ObjectSegment).where(ObjectSegment.object_id == obj.id)
        for seg in (await session.execute(seg_stmt)).scalars().all():
            blobs.append(seg.blob_id)
            await session.delete(seg)
        return blobs

    async def get(self, session: AsyncSession, bucket: Bucket, key: str) -> Object | None:
        stmt = (
            select(Object)
            .where(Object.bucket_id == bucket.id, Object.key == key)
            .options(selectinload(Object.segments))
        )
        return (await session.execute(stmt)).scalar_one_or_none()

    async def delete(self, session: AsyncSession, bucket: Bucket, key: str) -> bool:
        stmt = (
            select(Object).where(Object.bucket_id == bucket.id, Object.key == key).with_for_update()
        )
        obj = (await session.execute(stmt)).scalar_one_or_none()
        if obj is None:
            return False
        blobs = await self._take_old_blobs(session, obj)
        await session.delete(obj)
        await session.commit()
        for blob_id in blobs:
            await self.blobstore.delete(bucket.id, blob_id)
        return True

    async def copy(
        self,
        session: AsyncSession,
        src_bucket: Bucket,
        src_key: str,
        dst_bucket: Bucket,
        dst_key: str,
        content_type: str | None = None,
        user_metadata: dict[str, str] | None = None,
    ) -> PutResult | None:
        src = await self.get(session, src_bucket, src_key)
        if src is None:
            return None

        async def _stream() -> AsyncIterator[bytes]:
            async for chunk in self.stream(src_bucket, src):
                yield chunk

        return await self.put(
            session,
            dst_bucket,
            dst_key,
            _stream(),
            content_type=content_type or src.content_type,
            user_metadata=user_metadata if user_metadata is not None else dict(src.user_metadata),
        )

    def _segments(self, obj: Object) -> list[tuple[str, int]]:
        """Resolve an object's storage to ordered ``(blob_id, size)`` segments."""
        if obj.blob_id is not None:
            return [(obj.blob_id, obj.size)]
        return [(seg.blob_id, seg.size) for seg in obj.segments]

    async def stream(
        self,
        bucket: Bucket,
        obj: Object,
        start: int = 0,
        length: int | None = None,
    ) -> AsyncIterator[bytes]:
        """Yield ``[start, start+length)`` of the object, stitched across segments.

        ``obj.segments`` must be loaded before the owning session closes (``get``
        does so), since streaming runs after the request handler returns.
        """
        segments = self._segments(obj)
        total = sum(size for _, size in segments)
        if length is None:
            length = max(0, total - start)
        end = start + length

        pos = 0
        for blob_id, size in segments:
            seg_start, seg_end = pos, pos + size
            pos = seg_end
            lo = max(start, seg_start)
            hi = min(end, seg_end)
            if lo >= hi:
                continue
            offset, take = lo - seg_start, hi - lo
            async for chunk in self.blobstore.iter_range(bucket.id, blob_id, offset, take):
                yield chunk
