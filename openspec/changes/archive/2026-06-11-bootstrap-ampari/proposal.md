# Proposal: bootstrap-ampari

## Why

Local development against S3 typically requires either real cloud credentials or heavyweight emulators. ampari provides a lightweight, containerized, S3-compatible storage server purpose-built for local development and small deployments, with a frictionless "devAuth" mode that auto-provisions buckets as clients use them. The project currently has only a high-level spec (`specs.md`) and no code; this change bootstraps the full initial implementation.

## What Changes

- New Python 3.14 application managed with Poetry, exposing an S3-compatible API (bucket and object operations, presigned/signed URLs) for a single region.
- Object data stored on a filesystem volume; metadata, users, and keys stored in a database — SQLite by default, PostgreSQL supported for HA.
- Stateless application design: multiple instances can run concurrently against shared storage/database; the storage layer handles replication.
- `devAuth` mode (env-toggled): buckets are created dynamically on first use, with `bucket_name = access key id = secret access key` for zero-setup local development.
- Standard auth mode: users with access key/secret pairs scoped to buckets, managed via the admin UI.
- Simple admin web UI for bucket and user (key/secret) management, protected by a single admin user defined via environment variables.
- Optional audit logging: admin-activity log, plus per-bucket toggleable access logging of all bucket activity.
- Container image that runs as non-root and is compatible with arbitrary UID/GID.
- Build script in the repository root and GitHub Actions CI/CD (lint, test, image build/publish).

## Capabilities

### New Capabilities

- `s3-api`: S3-compatible HTTP API — bucket CRUD, object CRUD, listing, multipart-relevant basics, SigV4 request authentication, and presigned URL support; single region.
- `object-storage`: Filesystem-volume-backed object storage layout that is safe for multiple stateless app instances sharing the same volume.
- `auth`: Access key/secret credential model, SigV4 verification, standard mode vs. `devAuth` mode (dynamic bucket-on-first-use with bucket = key id = secret).
- `database`: Metadata persistence with SQLite default and PostgreSQL support, selected via environment configuration.
- `admin-ui`: Web UI for managing buckets and users/keys, guarded by a single env-defined admin account.
- `audit-logging`: Optional admin-activity audit log and per-bucket toggleable access logging.
- `deployment`: Container packaging (non-root, random UID/GID compatible), env-based configuration, root build script, and GitHub CI/CD workflows.

### Modified Capabilities

_None — greenfield project, no existing specs._

## Impact

- New codebase: Python 3.14 + Poetry project structure, application source, tests, Dockerfile, build script, and `.github/workflows/`.
- New runtime dependencies: ASGI web framework/server, database drivers (SQLite stdlib, PostgreSQL driver), templating for the admin UI.
- External interfaces: S3 wire API consumed by standard S3 clients/SDKs; admin UI over HTTP; configuration entirely via environment variables.
- No existing code or users are affected; nothing is breaking.
