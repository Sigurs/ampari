"""Orphaned-blob cleanup.

A crash between writing a blob and committing its metadata row leaves a blob
with no database reference. This sweeper deletes such blobs once they are older
than a safety threshold (so it never races a write in progress), at startup and
then on a periodic timer.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from ampari.blobstore import BlobStore
from ampari.config import Settings
from ampari.models import MultipartPart, Object, ObjectSegment

if TYPE_CHECKING:
    from ampari.multipart import MultipartService

log = logging.getLogger("ampari.sweep")


class OrphanSweeper:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        blobstore: BlobStore,
        settings: Settings,
        multipart: MultipartService | None = None,
    ) -> None:
        self.sessionmaker = sessionmaker
        self.blobstore = blobstore
        self.threshold = settings.orphan_threshold_seconds
        self.interval = settings.orphan_sweep_interval_seconds
        self.multipart = multipart
        self.multipart_retention = settings.multipart_retention_seconds
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        await self.sweep_once()
        self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
            self._task = None

    async def _loop(self) -> None:
        while True:
            try:
                await asyncio.sleep(self.interval)
                await self.sweep_once()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - sweep failures must not kill the loop
                log.exception("orphan sweep failed")

    async def sweep_once(self) -> int:
        # Expire abandoned uploads first so their now-unreferenced part blobs
        # become eligible orphans within the same pass.
        if self.multipart is not None:
            async with self.sessionmaker() as session:
                await self.multipart.expire_stale(session, retention=self.multipart_retention)

        cutoff = time.time() - self.threshold
        entries = await self.blobstore.scan()
        candidates = [(bid, path) for (bid, path, mtime) in entries if mtime < cutoff]
        if not candidates:
            return 0

        async with self.sessionmaker() as session:
            known = await self._known_blob_ids(session)

        deleted = 0
        for blob_id, path in candidates:
            if blob_id and blob_id in known:
                continue
            await self.blobstore.delete_path(path)
            deleted += 1
            log.info("deleted orphan blob %s", path)
        return deleted

    async def _known_blob_ids(self, session: AsyncSession) -> set[str]:
        """Every blob id referenced by a live object, segment, or part row."""
        known: set[str] = set()
        for column in (Object.blob_id, ObjectSegment.blob_id, MultipartPart.blob_id):
            rows = await session.execute(select(column))
            known.update(bid for bid in rows.scalars().all() if bid is not None)
        return known
