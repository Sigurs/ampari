# Tasks: bootstrap-ampari

## 1. Project scaffolding

- [x] 1.1 Initialize Poetry project: `pyproject.toml` (Python 3.14, FastAPI, uvicorn[standard], SQLAlchemy 2 async, aiosqlite, asyncpg, alembic, jinja2, itsdangerous; dev: pytest, pytest-asyncio, ruff, boto3, httpx) and commit `poetry.lock`
- [x] 1.2 Create package layout `ampari/` (app factory, `config.py` reading all `AMPARI_*`/`DATABASE_URL` envs with defaults, `main.py` entrypoint)
- [x] 1.3 Configure ruff (lint + format) and pytest (`pytest-asyncio` mode) in `pyproject.toml`
- [x] 1.4 Add `/healthz` endpoint with database reachability check

## 2. Database layer

- [x] 2.1 Define SQLAlchemy models: Bucket (name, access_logging flag, timestamps), Object (bucket, key, blob_id, size, etag, content_type, user metadata JSON, timestamps; unique (bucket, key)), User (access_key_id, secret, bucket grants), AuditLogEntry
- [x] 2.2 Set up Alembic with initial migration; apply migrations automatically on startup, safe for concurrent instance startup (Postgres advisory lock)
- [x] 2.3 Engine setup from `DATABASE_URL` with SQLite default (`/data/ampari.db`), WAL mode for SQLite, and startup warning that SQLite is single-instance only
- [x] 2.4 Test fixtures for SQLite (temp dir) and optional Postgres (env-gated) so the suite can run against both backends

## 3. Object storage

- [x] 3.1 Implement blob store: UUID-named blobs under `AMPARI_DATA_DIR/blobs/<bucket-id>/<aa>/`, streaming writes to temp file + fsync + atomic rename, streaming reads with Range support
- [x] 3.2 Compute MD5 ETag while streaming uploads
- [x] 3.3 Object service: put (write blob, commit row, delete replaced blob after commit), get/head, delete, copy, with DB transactions as the multi-instance serialization point
- [x] 3.4 Orphaned-blob sweep at startup and on a periodic timer (delete blobs older than threshold with no DB row)
- [x] 3.5 Tests: hostile keys (`../`, long, non-ASCII), interrupted upload leaves no partial object, concurrent overwrite consistency

## 4. SigV4 authentication

- [x] 4.1 Implement SigV4 verification: canonical request reconstruction, signing-key HMAC chain, constant-time compare; `Authorization` header form
- [x] 4.2 Implement presigned query-string form with `X-Amz-Expires` enforcement
- [x] 4.3 Reject `STREAMING-AWS4-HMAC-SHA256-PAYLOAD` content-sha256 with a clear error
- [x] 4.4 Credential resolution: stored users with bucket grants; AccessDenied for ungranted buckets; scoped ListBuckets
- [x] 4.5 devAuth mode: synthesize `key == secret == bucket` credential for unknown key ids, auto-create bucket on first use, deny cross-bucket access, keep stored credentials working
- [x] 4.6 Ensure no secrets or signatures appear in any log path
- [x] 4.7 Tests verifying real botocore-signed requests (header and presigned) validate correctly, plus wrong-secret/unknown-key/expired cases

## 5. S3 API endpoints

- [x] 5.1 S3 XML response/error infrastructure (Code/Message/Resource, correct status codes)
- [x] 5.2 Bucket endpoints: ListBuckets, CreateBucket, DeleteBucket (409 BucketNotEmpty), HeadBucket, GetBucketLocation reporting `AMPARI_REGION`
- [x] 5.3 Object endpoints: PutObject, GetObject (with Range/206), HeadObject, DeleteObject, CopyObject; preserve Content-Type and `x-amz-meta-*`
- [x] 5.4 ListObjectsV2 with prefix, delimiter, max-keys, continuation-token, CommonPrefixes, lexicographic order
- [x] 5.5 End-to-end tests driving the full API with boto3 (CRUD, listing pagination, presigned GET/PUT, range reads, error mapping)

## 6. Admin UI

- [x] 6.1 Session auth: login form against `AMPARI_ADMIN_USER`/`AMPARI_ADMIN_PASSWORD` (constant-time), signed cookie via `AMPARI_SECRET_KEY`; `/admin` returns 404 when admin envs unset
- [x] 6.2 Bucket pages: list with object count/size, create, delete (refuse non-empty), toggle access logging
- [x] 6.3 User pages: create (generate key/secret, show secret once), grant/revoke buckets, delete
- [x] 6.4 Audit log page: newest-first listing with bucket filter (visible when audit logging enabled)
- [x] 6.5 Tests for login flow, 404-when-unconfigured, bucket/user CRUD, secret-shown-once

## 7. Audit and access logging

- [x] 7.1 Audit service writing entries to DB and JSON lines to stdout via background task; failures reported to stderr without affecting the request
- [x] 7.2 Record all state-changing admin actions when `AMPARI_AUDIT_LOG=true`; no-op when disabled
- [x] 7.3 Per-bucket access logging middleware for all S3 operations (including 403s) when the bucket flag is on
- [x] 7.4 Tests: toggle behavior, denied-request logging, JSON stdout shape, log failure does not fail the S3 call

## 8. Container, build, CI/CD

- [x] 8.1 Multi-stage Dockerfile: Poetry export → venv → `python:3.14-slim` runtime; non-root user, `/data` group-owned GID 0 and group-writable, uvicorn with uvloop
- [x] 8.2 Verify container runs with `--user <random>:0` (write objects + SQLite db) — add a CI smoke test
- [x] 8.3 Root `build.sh`: ruff → pytest → docker build, exit non-zero on any failure
- [x] 8.4 `.github/workflows/ci.yml`: lint + tests on PRs and default-branch pushes
- [x] 8.5 `.github/workflows/release.yml`: build and push image to GHCR on default-branch pushes and `v*` tags (tag + latest)
- [x] 8.6 README: quickstart (devAuth one-liner), full env var reference, HA/Postgres notes, known limitations (no multipart upload, path-style only)
