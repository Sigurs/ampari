"""SQLAlchemy 2.0 models for buckets, objects, users, and audit entries.

The same models serve both SQLite and PostgreSQL; only portable column
types are used (String, Integer, Boolean, JSON, DateTime).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def _uuid() -> str:
    return uuid.uuid4().hex


def _now() -> datetime:
    return datetime.now(UTC)


class Base(DeclarativeBase):
    pass


class Bucket(Base):
    __tablename__ = "buckets"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(255), unique=True, nullable=False)
    access_logging: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    objects: Mapped[list[Object]] = relationship(
        back_populates="bucket", cascade="all, delete-orphan"
    )


class Object(Base):
    __tablename__ = "objects"
    __table_args__ = (
        UniqueConstraint("bucket_id", "key", name="uq_objects_bucket_key"),
        Index("ix_objects_bucket_key", "bucket_id", "key"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    bucket_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("buckets.id", ondelete="CASCADE"), nullable=False
    )
    key: Mapped[str] = mapped_column(String(1024), nullable=False)
    # Null for multipart-completed objects, whose bytes live in object_segments.
    blob_id: Mapped[str | None] = mapped_column(String(32), nullable=True)
    size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    etag: Mapped[str] = mapped_column(String(64), nullable=False)
    content_type: Mapped[str] = mapped_column(
        String(255), default="application/octet-stream", nullable=False
    )
    user_metadata: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    bucket: Mapped[Bucket] = relationship(back_populates="objects")
    segments: Mapped[list[ObjectSegment]] = relationship(
        back_populates="object",
        cascade="all, delete-orphan",
        order_by="ObjectSegment.seq",
    )


class ObjectSegment(Base):
    """One ordered blob of a multipart-completed object's byte stream."""

    __tablename__ = "object_segments"
    __table_args__ = (UniqueConstraint("object_id", "seq", name="uq_object_segments_object_seq"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    object_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("objects.id", ondelete="CASCADE"), nullable=False
    )
    seq: Mapped[int] = mapped_column(Integer, nullable=False)
    blob_id: Mapped[str] = mapped_column(String(32), nullable=False)
    size: Mapped[int] = mapped_column(BigInteger, nullable=False)

    object: Mapped[Object] = relationship(back_populates="segments")


class MultipartUpload(Base):
    """An in-progress S3 multipart upload session; its id is the public UploadId."""

    __tablename__ = "multipart_uploads"
    __table_args__ = (Index("ix_multipart_uploads_bucket_key", "bucket_id", "key"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    bucket_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("buckets.id", ondelete="CASCADE"), nullable=False
    )
    key: Mapped[str] = mapped_column(String(1024), nullable=False)
    content_type: Mapped[str] = mapped_column(
        String(255), default="application/octet-stream", nullable=False
    )
    user_metadata: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    parts: Mapped[list[MultipartPart]] = relationship(
        back_populates="upload",
        cascade="all, delete-orphan",
        order_by="MultipartPart.part_number",
    )


class MultipartPart(Base):
    """A single uploaded part of a multipart upload; bytes stored as a blob."""

    __tablename__ = "multipart_parts"
    __table_args__ = (
        UniqueConstraint("upload_id", "part_number", name="uq_multipart_parts_upload_part"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    upload_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("multipart_uploads.id", ondelete="CASCADE"), nullable=False
    )
    part_number: Mapped[int] = mapped_column(Integer, nullable=False)
    blob_id: Mapped[str] = mapped_column(String(32), nullable=False)
    size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    etag: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    upload: Mapped[MultipartUpload] = relationship(back_populates="parts")


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    access_key_id: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    secret_access_key: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)

    grants: Mapped[list[BucketGrant]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class BucketGrant(Base):
    """A user's grant to operate on a named bucket."""

    __tablename__ = "bucket_grants"
    __table_args__ = (UniqueConstraint("user_id", "bucket_name", name="uq_grant_user_bucket"),)

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    user_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    bucket_name: Mapped[str] = mapped_column(String(255), nullable=False)

    user: Mapped[User] = relationship(back_populates="grants")


class AuditLogEntry(Base):
    """Unified record for admin-activity audit and per-bucket access logs.

    ``kind`` is ``admin`` or ``access``. Nullable columns let one table serve
    both views: admin entries use actor/action/target; access entries use
    access_key_id/operation/object_key/status.
    """

    __tablename__ = "audit_log"
    __table_args__ = (
        Index("ix_audit_ts", "ts"),
        Index("ix_audit_bucket", "bucket"),
    )

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    ts: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    actor: Mapped[str | None] = mapped_column(String(255), nullable=True)
    action: Mapped[str | None] = mapped_column(String(64), nullable=True)
    target: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    bucket: Mapped[str | None] = mapped_column(String(255), nullable=True)
    object_key: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    access_key_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    operation: Mapped[str | None] = mapped_column(String(64), nullable=True)
    status: Mapped[int | None] = mapped_column(Integer, nullable=True)
    outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
    details: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)

    def to_event(self) -> dict:
        """Serialize to the JSON shape emitted to stdout / shown in the UI."""
        return {
            "id": self.id,
            "ts": self.ts.isoformat() if self.ts else None,
            "kind": self.kind,
            "actor": self.actor,
            "action": self.action,
            "target": self.target,
            "bucket": self.bucket,
            "object_key": self.object_key,
            "access_key_id": self.access_key_id,
            "operation": self.operation,
            "status": self.status,
            "outcome": self.outcome,
            "details": self.details or {},
        }
