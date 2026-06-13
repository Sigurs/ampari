"""Filesystem blob store.

Object bytes live at ``<root>/<bucket-id>/<aa>/<blob-uuid>`` where ``aa`` is a
two-character fan-out taken from the blob UUID. Filenames are never derived
from bucket names or object keys, so hostile keys can never escape the data
directory. Writes stream to a temp file on the same filesystem, fsync, then
atomic ``os.replace`` — readers always see a whole blob or none.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import os
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

READ_CHUNK = 1024 * 1024


@dataclass(frozen=True)
class WriteResult:
    blob_id: str
    size: int
    md5_hex: str


class BlobStore:
    def __init__(self, root: str) -> None:
        self.root = root

    def _dir_for(self, bucket_id: str, blob_id: str) -> str:
        return os.path.join(self.root, bucket_id, blob_id[:2])

    def blob_path(self, bucket_id: str, blob_id: str) -> str:
        return os.path.join(self._dir_for(bucket_id, blob_id), blob_id)

    async def write(self, bucket_id: str, chunks: AsyncIterator[bytes]) -> WriteResult:
        blob_id = uuid.uuid4().hex
        target_dir = self._dir_for(bucket_id, blob_id)
        os.makedirs(target_dir, exist_ok=True)
        tmp_path = os.path.join(target_dir, f".tmp-{uuid.uuid4().hex}")

        md5 = hashlib.md5()
        size = 0
        fh = open(tmp_path, "wb")  # noqa: SIM115 - closed in finally
        try:
            async for chunk in chunks:
                if not chunk:
                    continue
                fh.write(chunk)
                md5.update(chunk)
                size += len(chunk)
            fh.flush()
            os.fsync(fh.fileno())
        except BaseException:
            fh.close()
            _silent_unlink(tmp_path)
            raise
        else:
            fh.close()

        final_path = self.blob_path(bucket_id, blob_id)
        os.replace(tmp_path, final_path)
        return WriteResult(blob_id=blob_id, size=size, md5_hex=md5.hexdigest())

    def exists(self, bucket_id: str, blob_id: str) -> bool:
        return os.path.exists(self.blob_path(bucket_id, blob_id))

    async def iter_range(
        self,
        bucket_id: str,
        blob_id: str,
        start: int = 0,
        length: int | None = None,
    ) -> AsyncIterator[bytes]:
        """Yield bytes of a blob, optionally from ``start`` for ``length`` bytes."""
        path = self.blob_path(bucket_id, blob_id)
        remaining = length

        def _read(fh, want: int) -> bytes:
            return fh.read(want)

        fh = await asyncio.to_thread(open, path, "rb")
        try:
            if start:
                await asyncio.to_thread(fh.seek, start)
            while True:
                want = READ_CHUNK if remaining is None else min(READ_CHUNK, remaining)
                if want <= 0:
                    break
                data = await asyncio.to_thread(_read, fh, want)
                if not data:
                    break
                if remaining is not None:
                    remaining -= len(data)
                yield data
        finally:
            await asyncio.to_thread(fh.close)

    async def delete(self, bucket_id: str, blob_id: str) -> None:
        await asyncio.to_thread(_silent_unlink, self.blob_path(bucket_id, blob_id))

    async def scan(self) -> list[tuple[str, str, float]]:
        """Return (blob_id, full_path, mtime) for every file under the store.

        Stale ``.tmp-*`` files report a ``blob_id`` that can never match a
        database row, so the sweeper treats them as orphans too.
        """
        return await asyncio.to_thread(self._scan)

    def _scan(self) -> list[tuple[str, str, float]]:
        results: list[tuple[str, str, float]] = []
        if not os.path.isdir(self.root):
            return results
        for bucket_id in os.listdir(self.root):
            bucket_path = os.path.join(self.root, bucket_id)
            if not os.path.isdir(bucket_path):
                continue
            for prefix in os.listdir(bucket_path):
                prefix_path = os.path.join(bucket_path, prefix)
                if not os.path.isdir(prefix_path):
                    continue
                for name in os.listdir(prefix_path):
                    full = os.path.join(prefix_path, name)
                    try:
                        mtime = os.path.getmtime(full)
                    except OSError:
                        continue
                    blob_id = "" if name.startswith(".tmp-") else name
                    results.append((blob_id, full, mtime))
        return results

    async def delete_path(self, path: str) -> None:
        await asyncio.to_thread(_silent_unlink, path)


def _silent_unlink(path: str) -> None:
    with contextlib.suppress(FileNotFoundError):
        os.unlink(path)
