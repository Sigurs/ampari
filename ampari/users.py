"""User / access-key management used by the admin UI."""

from __future__ import annotations

import secrets

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from ampari.models import BucketGrant, User


def generate_access_key_id() -> str:
    # AWS-style 20-char uppercase alphanumeric, prefixed for recognisability.
    alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
    return "MS3" + "".join(secrets.choice(alphabet) for _ in range(17))


def generate_secret_key() -> str:
    return secrets.token_urlsafe(30)


async def list_users(session: AsyncSession) -> list[User]:
    stmt = select(User).options(selectinload(User.grants)).order_by(User.access_key_id)
    return list((await session.execute(stmt)).scalars().all())


async def get_user(session: AsyncSession, user_id: str) -> User | None:
    stmt = select(User).options(selectinload(User.grants)).where(User.id == user_id)
    return (await session.execute(stmt)).scalar_one_or_none()


async def get_user_by_key(session: AsyncSession, access_key_id: str) -> User | None:
    stmt = (
        select(User).options(selectinload(User.grants)).where(User.access_key_id == access_key_id)
    )
    return (await session.execute(stmt)).scalar_one_or_none()


async def create_user(session: AsyncSession, grants: list[str] | None = None) -> tuple[User, str]:
    """Create a user, returning (user, plaintext_secret). The secret is only
    available here, at creation time."""
    access_key_id = generate_access_key_id()
    secret = generate_secret_key()
    user = User(access_key_id=access_key_id, secret_access_key=secret)
    for name in grants or []:
        user.grants.append(BucketGrant(bucket_name=name))
    session.add(user)
    await session.commit()
    await session.refresh(user)
    return user, secret


async def add_grant(session: AsyncSession, user: User, bucket_name: str) -> None:
    existing = {g.bucket_name for g in user.grants}
    if bucket_name in existing:
        return
    session.add(BucketGrant(user_id=user.id, bucket_name=bucket_name))
    await session.commit()


async def remove_grant(session: AsyncSession, user: User, bucket_name: str) -> None:
    for grant in list(user.grants):
        if grant.bucket_name == bucket_name:
            await session.delete(grant)
    await session.commit()


async def delete_user(session: AsyncSession, user: User) -> None:
    await session.delete(user)
    await session.commit()
