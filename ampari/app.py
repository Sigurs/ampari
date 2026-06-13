"""Application factory and lifespan wiring."""

from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from ampari.config import Settings, get_settings
from ampari.db import (
    check_database,
    create_engine,
    create_sessionmaker,
    run_migrations,
    warn_if_sqlite,
)

log = logging.getLogger("ampari")


def _configure_logging() -> None:
    if not logging.getLogger().handlers:
        logging.basicConfig(
            level=logging.INFO,
            format="%(levelname)s [%(name)s] %(message)s",
        )


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings: Settings = app.state.settings
    warn_if_sqlite(settings)
    if settings.secret_key_generated:
        log.warning(
            "AMPARI_SECRET_KEY not set; generated an ephemeral key. "
            "Admin sessions will not survive restarts — set it for stable sessions."
        )

    engine = create_engine(settings)
    app.state.engine = engine
    app.state.sessionmaker = create_sessionmaker(engine)

    await run_migrations(settings)

    # Services that depend on the database/blob store.
    from ampari.audit import AuditService
    from ampari.blobstore import BlobStore
    from ampari.multipart import MultipartService
    from ampari.objects import ObjectService

    app.state.blobstore = BlobStore(settings.blobs_dir)
    app.state.audit = AuditService(app.state.sessionmaker, settings)
    app.state.objects = ObjectService(app.state.blobstore)
    app.state.multipart = MultipartService(app.state.blobstore, app.state.objects)

    app.state.audit.start()

    # Orphan blob sweep: once at startup, then periodically.
    from ampari.sweep import OrphanSweeper

    app.state.sweeper = OrphanSweeper(
        app.state.sessionmaker, app.state.blobstore, settings, app.state.multipart
    )
    await app.state.sweeper.start()

    try:
        yield
    finally:
        await app.state.sweeper.stop()
        await app.state.audit.stop()
        await engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    _configure_logging()
    settings = settings or get_settings()

    app = FastAPI(
        title="ampari",
        version="0.1.0",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.settings = settings

    from ampari.s3.errors import S3Error

    @app.exception_handler(S3Error)
    async def _s3_error_handler(_request, exc: S3Error):  # noqa: ANN202
        return exc.to_response()

    @app.get("/healthz")
    async def healthz() -> JSONResponse:
        ok = await check_database(app.state.engine)
        if ok:
            return JSONResponse({"status": "ok"}, status_code=200)
        return JSONResponse({"status": "unavailable"}, status_code=503)

    # Routers (S3 API, admin UI) are registered here.
    from ampari.admin.router import register_admin
    from ampari.s3.router import register_s3

    register_admin(app)
    register_s3(app)

    return app
