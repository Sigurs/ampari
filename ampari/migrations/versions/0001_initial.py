"""initial schema

Revision ID: 0001_initial
Revises:
Create Date: 2026-06-11

The greenfield baseline. The schema is created directly from the SQLAlchemy
models so the models stay the single source of truth from revision one;
later changes will be expressed as ordinary incremental migrations.

Only the tables that existed at this revision are created here — tables added
by later revisions are listed by name and excluded, so this migration stays a
frozen snapshot even as the models grow.
"""

from collections.abc import Sequence

from alembic import op
from ampari.models import Base

revision: str = "0001_initial"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Tables present at this baseline. Pinned by name so adding models in later
# revisions does not retroactively change what this migration creates.
_TABLES = ("buckets", "objects", "users", "bucket_grants", "audit_log")


def _baseline_tables() -> list:
    return [Base.metadata.tables[name] for name in _TABLES]


def upgrade() -> None:
    bind = op.get_bind()
    Base.metadata.create_all(bind=bind, tables=_baseline_tables())


def downgrade() -> None:
    bind = op.get_bind()
    Base.metadata.drop_all(bind=bind, tables=_baseline_tables())
