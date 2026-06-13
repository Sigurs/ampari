"""Runtime configuration, sourced entirely from environment variables.

Every setting has a sensible default so that the zero-config dev path
(``AMPARI_DEV_AUTH=true`` and a volume at ``/data``) just works.
"""

from __future__ import annotations

import os
import secrets
from dataclasses import dataclass, field
from functools import lru_cache


def _env_bool(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw)
    except ValueError:
        return default


@dataclass(frozen=True)
class Settings:
    """Immutable view of all runtime configuration."""

    data_dir: str
    database_url: str
    region: str
    dev_auth: bool
    admin_user: str | None
    admin_password: str | None
    secret_key: str
    secret_key_generated: bool
    audit_log: bool
    host: str
    port: int
    orphan_threshold_seconds: int
    orphan_sweep_interval_seconds: int
    multipart_retention_seconds: int = 604800
    # True only when AMPARI_SECRET_KEY was explicitly provided.
    _explicit_secret: bool = field(default=False, repr=False)

    @property
    def admin_enabled(self) -> bool:
        return bool(self.admin_user) and bool(self.admin_password)

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def blobs_dir(self) -> str:
        return os.path.join(self.data_dir, "blobs")


def load_settings() -> Settings:
    data_dir = os.environ.get("AMPARI_DATA_DIR", "/data")

    database_url = os.environ.get("DATABASE_URL")
    if not database_url:
        db_path = os.path.join(data_dir, "ampari.db")
        database_url = f"sqlite+aiosqlite:///{db_path}"

    secret_key = os.environ.get("AMPARI_SECRET_KEY")
    generated = False
    if not secret_key:
        secret_key = secrets.token_urlsafe(48)
        generated = True

    return Settings(
        data_dir=data_dir,
        database_url=database_url,
        region=os.environ.get("AMPARI_REGION", "local"),
        dev_auth=_env_bool("AMPARI_DEV_AUTH"),
        admin_user=os.environ.get("AMPARI_ADMIN_USER") or None,
        admin_password=os.environ.get("AMPARI_ADMIN_PASSWORD") or None,
        secret_key=secret_key,
        secret_key_generated=generated,
        audit_log=_env_bool("AMPARI_AUDIT_LOG"),
        host=os.environ.get("AMPARI_HOST", "0.0.0.0"),
        port=_env_int("AMPARI_PORT", 9000),
        orphan_threshold_seconds=_env_int("AMPARI_ORPHAN_THRESHOLD_SECONDS", 3600),
        orphan_sweep_interval_seconds=_env_int("AMPARI_ORPHAN_SWEEP_INTERVAL_SECONDS", 3600),
        multipart_retention_seconds=_env_int("AMPARI_MULTIPART_RETENTION_SECONDS", 604800),
        _explicit_secret=bool(os.environ.get("AMPARI_SECRET_KEY")),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
