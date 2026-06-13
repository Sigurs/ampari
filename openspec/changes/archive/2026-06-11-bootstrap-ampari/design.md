# Design: bootstrap-ampari

## Context

ampari is a greenfield project: an S3-compatible storage server aimed primarily at local development, with enough rigor (HA-capable statelessness, Postgres support, audit logging) to serve small real deployments. The only existing artifact is `specs.md` at the repo root. The repository will be published at https://github.com/sigurs/ampari.

Constraints from the project spec:

- Python 3.14, Poetry-managed, and performance-conscious.
- Containerized, non-root, compatible with arbitrary/random UID:GID.
- Stateless app instances; object bytes on a shared volume; replication is the storage layer's problem.
- SQLite by default, PostgreSQL optional.
- All configuration via environment variables.

## Goals / Non-Goals

**Goals:**

- A working S3 API covering the operations common SDKs need for basic workflows: bucket create/delete/list, object put/get/delete/head, object listing (ListObjectsV2), SigV4 auth, and presigned URLs.
- Zero-setup local development via `devAuth` mode.
- Admin UI for bucket and credential management with a single env-defined admin.
- Optional audit and bucket-access logging.
- Reproducible container build, root build script, GitHub Actions CI/CD.

**Non-Goals:**

- Multi-region, bucket replication, versioning, object lock, lifecycle rules.
- Full S3 API surface (ACLs, bucket policies, CORS config, website hosting, multipart upload may land later as its own change).
- OIDC/multi-admin auth (explicitly deferred in the project spec).
- Storage-level durability/replication — delegated to the volume.

## Decisions

### Web framework: FastAPI on uvicorn (uvloop + httptools)

S3 routing is path/header-driven XML, not JSON-schema-shaped, so most of the S3 surface is implemented as raw Starlette-style routes under FastAPI rather than heavily annotated endpoints. FastAPI still buys us the admin UI ergonomics, dependency injection, and async streaming. uvicorn with uvloop and httptools addresses the "make it fast" requirement on 3.14.

*Alternatives:* Litestar (faster in microbenchmarks, smaller ecosystem), aiohttp (lower level, more boilerplate). FastAPI's ubiquity wins for a project meant to be contributed to.

### Persistence: SQLAlchemy 2.0 async + Alembic

One metadata model serving both SQLite (`aiosqlite`) and PostgreSQL (`asyncpg`), selected by `DATABASE_URL` (default `sqlite+aiosqlite:////data/ampari.db`). Alembic migrations run automatically on startup. SQLite is documented as single-instance only; Postgres is required for HA.

*Alternatives:* raw SQL per backend (two code paths to maintain), Tortoise/Piccolo (smaller communities). SQLAlchemy is the safe, fast-enough choice.

### Object layout: DB-mapped blobs, not key-named files

Object bytes live at `/data/blobs/<bucket-id>/<aa>/<blob-uuid>` (two-level fan-out by UUID prefix); the DB maps `(bucket, key) → blob, size, etag, content-type, timestamps`. Writes stream to a temp file in the same filesystem, fsync, then atomic `rename()`; the metadata row is committed only after the rename, and the old blob is deleted after commit.

Rationale: S3 keys allow characters and lengths that are unsafe as filesystem paths; UUID blobs make overwrites atomic (readers of the old blob keep a valid file handle) and make multi-instance writers safe without cross-instance locking — the DB transaction is the serialization point.

*Alternatives:* key-derived paths (breaks on weird keys, racy overwrites), content-addressed SHA-256 store (dedupe, but needs refcounting GC — complexity not justified yet).

### Auth: own SigV4 implementation

SigV4 verification (header `Authorization` and presigned query form) implemented in-process: canonical request reconstruction, HMAC chain, constant-time comparison. Single hardcoded-defaultable region (`AMPARI_REGION`, default `local`), service `s3`. Path-style addressing only (`/bucket/key`); virtual-host style is out of scope since local dev uses explicit endpoints.

`devAuth` mode (`AMPARI_DEV_AUTH=true`): when a request's access key id has no matching user, the server synthesizes the credential `access_key == secret == bucket_name`, verifies the signature against it, and auto-creates the bucket on first use. Real credentials in the DB still work in devAuth mode.

*Alternatives:* vendoring botocore's signing for verification (it signs, doesn't verify; awkward to invert), skipping signature checks in dev mode entirely (breaks clients that expect signing to matter, and hides integration bugs).

### Admin UI: server-rendered Jinja2 + session cookie

Plain HTML forms (optionally light htmx), no JS build toolchain. Admin login with `AMPARI_ADMIN_USER` / `AMPARI_ADMIN_PASSWORD` envs, signed session cookie (key from `AMPARI_SECRET_KEY`, generated and logged if unset). Served from `/admin` on the same port as the S3 API.

*Alternatives:* SPA (build complexity for ~6 screens), separate port (more container/firewall friction).

### Audit logging: DB table + structured stdout

Audit events (admin actions always when `AMPARI_AUDIT_LOG=true`; bucket access events when the bucket's `access_logging` flag is on) are written to an `audit_log` table and emitted as JSON lines to stdout. The DB table powers the admin UI's log view; stdout integrates with container log pipelines. Writes are fire-and-forget (background task) so logging cannot block the data path.

### Container: `python:3.14-slim`, GID-0 pattern

Multi-stage build (Poetry export → pip install into venv → slim runtime). Runs as a fixed non-root UID with all writable paths (`/data`) group-owned by GID 0 with group-write. No `USER root` at runtime, read-only rootfs compatible except `/tmp` and `/data`.

### Tooling: ruff + pytest, `build.sh`, GitHub Actions

`ruff` (lint + format), `pytest` with `pytest-asyncio`, and end-to-end tests driving the real API with `boto3` against a temp dir + SQLite. Root `build.sh` wraps lint → test → `docker build`. Workflows: `ci.yml` (lint/test on PR and main, matrix later), `release.yml` (image to GHCR on tags/main).

## Risks / Trade-offs

- [SigV4 is fiddly — canonicalization edge cases (URL encoding, duplicate headers, chunked payloads)] → Test verification against boto3/botocore-generated requests in CI; explicitly reject `STREAMING-AWS4-HMAC-SHA256-PAYLOAD` (aws-chunked) initially and document that clients must send plain payloads, until chunked signing is implemented.
- [SQLite + multiple instances corrupts the HA story] → Enforce: refuse to start more than implicit single use — documented loudly; HA requires `DATABASE_URL` pointing at Postgres. WAL mode enabled for local concurrency.
- [Orphaned blobs if a process dies between blob write and DB commit] → Startup/periodic sweep deleting blobs older than a threshold with no DB row.
- [No multipart upload means large-file uploads via SDK default settings fail] → boto3's high-level `upload_file` auto-switches to multipart at 8 MB; document the limitation and `put_object` workaround in README; multipart is the obvious follow-up change.
- [Admin password in env is weak security] → Acceptable for the stated local-dev focus; constant-time comparison, no password in logs, documented as not production-grade auth.
- [Python 3.14 is new — dependency wheels may lag] → All chosen deps (FastAPI, SQLAlchemy, asyncpg, uvloop) ship 3.14 wheels as of mid-2026; CI pins exact versions via Poetry lock.

## Migration Plan

Greenfield — nothing to migrate. First release is `0.1.0`; Alembic owns the schema from revision one, so later releases upgrade in place.

## Open Questions

- Multipart upload: follow-up change, or pulled into scope if e2e testing shows SDK defaults make ampari too annoying without it?
- Should bucket-access logging also support delivery to a bucket (S3 server-access-log style) or is DB+stdout enough? (Assumed: DB+stdout is enough for now.)
