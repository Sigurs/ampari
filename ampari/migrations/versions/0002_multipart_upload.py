"""multipart upload tables and wider object columns

Revision ID: 0002_multipart_upload
Revises: 0001_initial
Create Date: 2026-06-11

Adds the three multipart tables (object_segments, multipart_uploads,
multipart_parts), makes ``objects.blob_id`` nullable (multipart-completed
objects use segments instead of a single blob), and widens ``objects.size``
from Integer to BigInteger so objects above ~2 GiB are representable on
PostgreSQL. Column changes use Alembic batch mode so SQLite recreates the
table while PostgreSQL emits in-place ALTERs.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_multipart_upload"
down_revision: str | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "object_segments",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column(
            "object_id",
            sa.String(length=32),
            sa.ForeignKey("objects.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("blob_id", sa.String(length=32), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.UniqueConstraint("object_id", "seq", name="uq_object_segments_object_seq"),
    )

    op.create_table(
        "multipart_uploads",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column(
            "bucket_id",
            sa.String(length=32),
            sa.ForeignKey("buckets.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("key", sa.String(length=1024), nullable=False),
        sa.Column("content_type", sa.String(length=255), nullable=False),
        sa.Column("user_metadata", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index("ix_multipart_uploads_bucket_key", "multipart_uploads", ["bucket_id", "key"])

    op.create_table(
        "multipart_parts",
        sa.Column("id", sa.String(length=32), primary_key=True),
        sa.Column(
            "upload_id",
            sa.String(length=32),
            sa.ForeignKey("multipart_uploads.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("part_number", sa.Integer(), nullable=False),
        sa.Column("blob_id", sa.String(length=32), nullable=False),
        sa.Column("size", sa.BigInteger(), nullable=False),
        sa.Column("etag", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("upload_id", "part_number", name="uq_multipart_parts_upload_part"),
    )

    with op.batch_alter_table("objects") as batch:
        batch.alter_column("blob_id", existing_type=sa.String(length=32), nullable=True)
        batch.alter_column(
            "size", existing_type=sa.Integer(), type_=sa.BigInteger(), existing_nullable=False
        )


def downgrade() -> None:
    with op.batch_alter_table("objects") as batch:
        batch.alter_column(
            "size", existing_type=sa.BigInteger(), type_=sa.Integer(), existing_nullable=False
        )
        batch.alter_column("blob_id", existing_type=sa.String(length=32), nullable=False)

    op.drop_table("multipart_parts")
    op.drop_index("ix_multipart_uploads_bucket_key", table_name="multipart_uploads")
    op.drop_table("multipart_uploads")
    op.drop_table("object_segments")
