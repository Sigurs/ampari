# deployment

## Purpose

Defines container packaging, runtime configuration, health checks, the Python/Poetry toolchain, and the build/CI/CD pipeline.

## Requirements

### Requirement: Non-root container with random UID/GID support
The container image SHALL run as a non-root user by default and SHALL function when started with an arbitrary UID (e.g., `--user 12345:0`), with all writable paths group-owned by GID 0 and group-writable. The image SHALL NOT require any root-owned writable path at runtime.

#### Scenario: Default non-root run
- **WHEN** the image is run with no `--user` override and a volume mounted at `/data`
- **THEN** the process runs as a non-root UID and serves the S3 API

#### Scenario: Random UID
- **WHEN** the image is run as `--user 4242526:0` with a GID-0-writable volume at `/data`
- **THEN** the application starts, writes objects and the SQLite database successfully, and serves requests

### Requirement: Environment-variable configuration
All runtime configuration SHALL be provided via environment variables — including `AMPARI_DATA_DIR`, `DATABASE_URL`, `AMPARI_REGION`, `AMPARI_DEV_AUTH`, `AMPARI_ADMIN_USER`, `AMPARI_ADMIN_PASSWORD`, `AMPARI_SECRET_KEY`, `AMPARI_AUDIT_LOG`, and the listen port — each with a sensible default, and all documented in the README.

#### Scenario: Zero-config dev start
- **WHEN** the container starts with only `AMPARI_DEV_AUTH=true` set and a volume at `/data`
- **THEN** it serves a working devAuth S3 endpoint with SQLite, with no other configuration

### Requirement: Health endpoint
The system SHALL expose an unauthenticated `GET /healthz` endpoint returning HTTP 200 when the application can reach its database, suitable for container orchestrator liveness/readiness probes.

#### Scenario: Healthy instance
- **WHEN** the application is running and the database is reachable and `/healthz` is requested
- **THEN** the system returns HTTP 200

### Requirement: Python 3.14 with Poetry
The project SHALL target Python 3.14, manage dependencies with Poetry (committed `pyproject.toml` and `poetry.lock`), and run under an ASGI server configured for performance (uvloop event loop).

#### Scenario: Reproducible install
- **WHEN** `poetry install` is run on a clean Python 3.14 environment
- **THEN** dependencies resolve from the lock file and the test suite can run

### Requirement: Root build script
The repository SHALL contain an executable `build.sh` at the root that runs lint, tests, and the container image build, exiting non-zero if any step fails.

#### Scenario: Clean build
- **WHEN** `./build.sh` is run on a checkout with Docker available
- **THEN** lint and tests run, the image builds, and the script exits 0

#### Scenario: Failing tests abort the build
- **WHEN** `./build.sh` is run while a test is failing
- **THEN** the script exits non-zero and does not build the image

### Requirement: GitHub CI/CD
The repository SHALL include GitHub Actions workflows that run lint and tests on every pull request and push to the default branch, and build and publish the container image to GitHub Container Registry on pushes to the default branch and version tags.

#### Scenario: PR validation
- **WHEN** a pull request is opened
- **THEN** the CI workflow runs ruff lint and the pytest suite and reports status on the PR

#### Scenario: Release publish
- **WHEN** a version tag `v0.1.0` is pushed
- **THEN** the workflow builds the image and publishes it to GHCR tagged `v0.1.0` and `latest`
