# Ämpäri

A lightweight, containerized, **S3-compatible storage server** for local
development and small deployments. It speaks enough of the S3 wire API for
common SDK workflows (bucket and object CRUD, `ListObjectsV2`, SigV4 auth,
presigned URLs), stores object bytes on a volume, and keeps metadata in SQLite
(default) or PostgreSQL.

> Status: **0.1.0** — initial bootstrap.

## Goals

- Provide easy S3 compatible storage for local development environments.
- Provide S3 compatible storage from a NAS (Unraid, etc.).

## Quickstart (devAuth)

The fastest path: enable devAuth and point any S3 client at it. In devAuth mode
the access key id, secret access key, and bucket name are all the same string,
and buckets are created automatically on first use.

```bash
docker run --rm -p 9000:9000 -v ampari-data:/data \
  -e AMPARI_DEV_AUTH=true ghcr.io/sigurs/ampari:latest
```

```bash
aws --endpoint-url http://localhost:9000 s3 cp ./file.txt s3://projectx/file.txt \
  --no-sign-request 2>/dev/null || true   # use the keys below instead
AWS_ACCESS_KEY_ID=projectx AWS_SECRET_ACCESS_KEY=projectx \
  aws --endpoint-url http://localhost:9000 s3 cp ./file.txt s3://projectx/file.txt
```

The bucket `projectx` is created on first use. A devAuth credential can only
touch the bucket whose name equals its key id.

## Configuration

All configuration is via environment variables. Every value has a default.

| Variable | Default | Purpose |
| --- | --- | --- |
| `AMPARI_DATA_DIR` | `/data` | Root for blob storage (and the SQLite file). |
| `DATABASE_URL` | `sqlite+aiosqlite:///<data_dir>/ampari.db` | SQLAlchemy async URL. Use PostgreSQL for HA. |
| `AMPARI_REGION` | `local` | Region reported by `GetBucketLocation`. |
| `AMPARI_DEV_AUTH` | `false` | Enable devAuth (bucket = key id = secret, auto-create). |
| `AMPARI_ADMIN_USER` | _unset_ | Admin UI username. Admin UI is 404 unless both this and the password are set. |
| `AMPARI_ADMIN_PASSWORD` | _unset_ | Admin UI password. |
| `AMPARI_SECRET_KEY` | _generated_ | Signs admin session cookies. Set it for sessions that survive restarts. |
| `AMPARI_AUDIT_LOG` | `false` | Record admin actions to the audit log. |
| `AMPARI_HOST` | `0.0.0.0` | Listen address. |
| `AMPARI_PORT` | `9000` | Listen port. |
| `AMPARI_ORPHAN_THRESHOLD_SECONDS` | `3600` | Age before an unreferenced blob is swept. |
| `AMPARI_ORPHAN_SWEEP_INTERVAL_SECONDS` | `3600` | Interval between orphan sweeps. |
| `AMPARI_MULTIPART_RETENTION_SECONDS` | `604800` | Age before an abandoned (uncompleted) multipart upload is removed. |

## Admin UI

Set `AMPARI_ADMIN_USER` and `AMPARI_ADMIN_PASSWORD` to enable the UI at
`/admin`. From there you can create/delete buckets, toggle per-bucket access
logging, manage users (the secret key is shown **once**, at creation), and — when
`AMPARI_AUDIT_LOG=true` — view the audit log.

## High availability / PostgreSQL

The application is stateless: object bytes live on a shared volume and all
coordination happens through filesystem atomic renames and database
transactions. Multiple instances can run against the same volume **and a shared
PostgreSQL database**:

```bash
DATABASE_URL=postgresql+asyncpg://user:pass@db:5432/ampari
```

**SQLite is single-instance only** and logs a warning on startup; it cannot back
an HA deployment. Migrations are applied automatically at startup and are safe
for simultaneous instance starts on PostgreSQL (advisory lock).

## Health

`GET /healthz` returns `200` when the database is reachable — suitable for
orchestrator liveness/readiness probes.

## Known limitations

- **Multipart upload** is supported (CreateMultipartUpload, UploadPart,
  CompleteMultipartUpload, AbortMultipartUpload, ListParts, ListMultipartUploads),
  so boto3's high-level `upload_file`/`upload_fileobj` work for objects of any
  size. **UploadPartCopy** (`x-amz-copy-source` on UploadPart) and
  **checksum-algorithm headers** (`x-amz-checksum-*`) are not implemented.
- **`CopyObject` re-streams the whole source.** Copying a multipart-completed
  (segmented) object writes a fresh single blob, so copying a hundreds-of-GB
  object is slow and transiently doubles its disk use; blob sharing across
  objects is out of scope.
- **Path-style addressing only** (`http://host/bucket/key`); virtual-host style
  is not supported.
- `aws-chunked` (`STREAMING-AWS4-HMAC-SHA256-PAYLOAD`) payloads are rejected;
  clients must send a plain payload.
- No versioning, object lock, lifecycle rules, ACLs, bucket policies, or CORS
  configuration. Single region.

## Ideas:
- Bootstrap YAML file

## Development

```bash
poetry install
poetry run ruff check .
poetry run pytest
./build.sh   # ruff -> pytest -> docker build
```
