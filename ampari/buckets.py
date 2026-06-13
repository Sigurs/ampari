"""Bucket-level metadata operations shared by the S3 API and admin UI."""

from __future__ import annotations

import re

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from ampari.models import Bucket, Object

# S3 bucket naming: 3-63 chars, lowercase letters, digits, dots, hyphens.
_BUCKET_RE = re.compile(r"^[a-z0-9][a-z0-9.\-]{1,61}[a-z0-9]$")


def is_valid_bucket_name(name: str) -> bool:
    if not _BUCKET_RE.match(name):
        return False
    if ".." in name:
        return False
    # Reject IP-address-like names, as S3 does.
    return re.match(r"^\d+\.\d+\.\d+\.\d+$", name) is None


async def get_bucket(session: AsyncSession, name: str) -> Bucket | None:
    stmt = select(Bucket).where(Bucket.name == name)
    return (await session.execute(stmt)).scalar_one_or_none()


async def create_bucket(session: AsyncSession, name: str) -> Bucket:
    bucket = Bucket(name=name)
    session.add(bucket)
    await session.commit()
    await session.refresh(bucket)
    return bucket


async def list_buckets(session: AsyncSession) -> list[Bucket]:
    stmt = select(Bucket).order_by(Bucket.name)
    return list((await session.execute(stmt)).scalars().all())


async def count_objects(session: AsyncSession, bucket_id: str) -> int:
    stmt = select(func.count()).select_from(Object).where(Object.bucket_id == bucket_id)
    return int((await session.execute(stmt)).scalar_one())


async def bucket_stats(session: AsyncSession, bucket_id: str) -> tuple[int, int]:
    """Return (object_count, total_size) for a bucket."""
    stmt = select(func.count(), func.coalesce(func.sum(Object.size), 0)).where(
        Object.bucket_id == bucket_id
    )
    count, total = (await session.execute(stmt)).one()
    return int(count), int(total or 0)


async def delete_bucket(session: AsyncSession, bucket: Bucket) -> None:
    await session.delete(bucket)
    await session.commit()
