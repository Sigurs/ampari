"""Shared test fixtures.

Provides an in-process uvicorn server (for real boto3/botocore end-to-end
tests) backed by a temp-dir SQLite database by default. Set
``AMPARI_TEST_DATABASE_URL`` to a reachable PostgreSQL async URL to run the
same suite against PostgreSQL.
"""

from __future__ import annotations

import os
import socket
import threading
import time
import urllib.request
from dataclasses import dataclass

import boto3
import pytest
import uvicorn
from ampari.app import create_app
from ampari.config import load_settings
from botocore.config import Config as BotoConfig


def _free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@dataclass
class ServerHandle:
    base_url: str
    app: object


class _RunningServer:
    def __init__(self, app, port: int) -> None:
        config = uvicorn.Config(
            app, host="127.0.0.1", port=port, log_level="warning", lifespan="on"
        )
        self.server = uvicorn.Server(config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.port = port

    def start(self) -> None:
        self.thread.start()
        base = f"http://127.0.0.1:{self.port}"
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                with urllib.request.urlopen(base + "/healthz", timeout=1) as resp:
                    if resp.status == 200:
                        return
            except Exception:  # noqa: BLE001
                time.sleep(0.05)
        raise RuntimeError("server did not become healthy in time")

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=20)


@pytest.fixture
def server_factory(tmp_path, monkeypatch):
    """Return a callable that starts a server with the given env overrides."""
    handles: list[_RunningServer] = []

    def make(**env) -> ServerHandle:
        data_dir = tmp_path / f"data-{len(handles)}"
        data_dir.mkdir()
        base_env = {
            "AMPARI_DATA_DIR": str(data_dir),
            "AMPARI_SECRET_KEY": "test-secret-key",
            "AMPARI_ORPHAN_THRESHOLD_SECONDS": "0",
        }
        test_db = os.environ.get("AMPARI_TEST_DATABASE_URL")
        if test_db:
            # Give each server its own schema isolation via a unique table prefix
            # is overkill; instead rely on a dedicated test database.
            base_env["DATABASE_URL"] = test_db
        base_env.update(env)
        for k, v in base_env.items():
            monkeypatch.setenv(k, str(v))

        settings = load_settings()
        app = create_app(settings)
        port = _free_port()
        running = _RunningServer(app, port)
        running.start()
        handles.append(running)
        return ServerHandle(base_url=f"http://127.0.0.1:{port}", app=app)

    yield make

    for h in reversed(handles):
        h.stop()


@pytest.fixture
def dev_server(server_factory) -> ServerHandle:
    return server_factory(AMPARI_DEV_AUTH="true")


@dataclass
class DBHarness:
    settings: object
    engine: object
    sessionmaker: object
    blobstore: object
    objects: object


@pytest.fixture
async def db(tmp_path):
    """An engine + sessionmaker + blob store with migrations applied.

    Uses SQLite by default, or ``AMPARI_TEST_DATABASE_URL`` if set.
    """
    from ampari.blobstore import BlobStore
    from ampari.config import Settings
    from ampari.db import create_engine, create_sessionmaker, run_migrations
    from ampari.objects import ObjectService

    data_dir = tmp_path / "unit"
    data_dir.mkdir()
    database_url = os.environ.get(
        "AMPARI_TEST_DATABASE_URL",
        f"sqlite+aiosqlite:///{data_dir / 'db.sqlite'}",
    )
    settings = Settings(
        data_dir=str(data_dir),
        database_url=database_url,
        region="local",
        dev_auth=False,
        admin_user=None,
        admin_password=None,
        secret_key="x",
        secret_key_generated=False,
        audit_log=False,
        host="127.0.0.1",
        port=0,
        orphan_threshold_seconds=0,
        orphan_sweep_interval_seconds=3600,
    )
    engine = create_engine(settings)
    await run_migrations(settings)
    sm = create_sessionmaker(engine)
    blobstore = BlobStore(settings.blobs_dir)
    objects = ObjectService(blobstore)
    try:
        yield DBHarness(settings, engine, sm, blobstore, objects)
    finally:
        await engine.dispose()


def make_s3_client(base_url: str, access_key: str, secret_key: str, region: str = "local"):
    return boto3.client(
        "s3",
        endpoint_url=base_url,
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name=region,
        config=BotoConfig(
            signature_version="s3v4",
            s3={"addressing_style": "path"},
            retries={"max_attempts": 0},
        ),
    )
