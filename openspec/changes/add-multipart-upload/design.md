# Design: Add Multipart Upload

## Context

ampari stores object bytes as UUID-named blobs (`BlobStore`, atomic temp-file + `os.replace`) and metadata in SQLAlchemy rows; `ObjectService.put` writes the blob first, then commits the row, with PostgreSQL `FOR UPDATE` as the only cross-instance serialization point. The S3 router registers only GET/PUT/DELETE/HEAD and has no multipart dispatch. The orphan sweeper deletes any blob older than `orphan_threshold_seconds` (default 1 h) whose `blob_id` appears in no `objects` row — which would silently destroy multipart part blobs mid-upload if parts were stored as plain blobs without database references.

## Goals / Non-Goals

**Goals:**
- boto3 `upload_file` / `upload_fileobj` and equivalent SDK transfer managers work out of the box for objects of any size.
- Multipart state survives restarts and is safe across multiple instances sharing one volume + PostgreSQL, using the existing discipline (blob first, DB transaction as the only lock).
- Hundred-GB-scale objects are first-class: CompleteMultipartUpload runs in time proportional to the part count (not the object size) and needs no extra disk space.
- Abandoned uploads are eventually cleaned up without operator action.
- S3-compatible ETag semantics: `md5(concat(part_md5_bytes))-<partCount>` for multipart-completed objects.

**Non-Goals:**
- UploadPartCopy (`x-amz-copy-source` on UploadPart).
- Checksum-algorithm headers (`x-amz-checksum-*`), versioning interactions, lifecycle-rule-driven expiry policies.
- Blob sharing/refcounting across objects (CopyObject keeps re-streaming bytes; see Risks).

## Decisions

### 1. Dispatch on query parameters within the existing routes, plus POST

Add `POST` to the `/{bucket}/{key:path}` route and `GET ?uploads` handling to the bucket route. Dispatch order in `object_dispatch`:
- `POST` + `uploads` in query → CreateMultipartUpload
- `POST` + `uploadId` → CompleteMultipartUpload
- `PUT` + `partNumber` + `uploadId` → UploadPart (checked before the CopyObject/PutObject branch)
- `GET` + `uploadId` → ListParts
- `DELETE` + `uploadId` → AbortMultipartUpload

This mirrors how the bucket route already dispatches on `location`, and requires no new URL structure. SigV4 verification is method-generic (the method is part of the canonical request), so header-auth and presigned multipart requests work without auth changes; UploadPart bodies are plain payloads like PutObject (aws-chunked stays rejected, consistent with the existing limitation).

### 2. Three new tables; part bytes are ordinary blobs

```
multipart_uploads: id (uuid hex PK = the public UploadId), bucket_id FK→buckets CASCADE,
                   key, content_type, user_metadata JSON, created_at
multipart_parts:   id PK, upload_id FK→multipart_uploads CASCADE, part_number int,
                   blob_id, size (BigInteger), etag, created_at
                   UNIQUE (upload_id, part_number)
object_segments:   id PK, object_id FK→objects CASCADE, seq int, blob_id, size (BigInteger)
                   UNIQUE (object_id, seq)
```

One Alembic migration (`0002`) that also makes `objects.blob_id` nullable (multipart-completed objects use segments instead) and widens `objects.size` from `Integer` to `BigInteger` — on PostgreSQL the current `Integer` column caps object size at ~2 GiB, which multipart immediately violates. Part bytes go through the existing `BlobStore.write` under the owning bucket's id — no new storage layout, hostile keys still never touch the filesystem. Alternative considered: staging parts in a separate directory tree outside the sweeper's view; rejected because it duplicates write/cleanup machinery and still needs DB rows for ListParts and ETag validation.

Re-uploading an existing part number follows the `ObjectService.put` pattern: write new blob, `SELECT ... FOR UPDATE` the part row, swap `blob_id`, commit, delete the old blob (with the same IntegrityError-retry for the concurrent-insert race on the unique constraint).

### 3. The sweeper treats part-referenced blobs as live, and expires stale uploads

`OrphanSweeper._known_blob_ids` becomes the union of `objects.blob_id`, `object_segments.blob_id`, and `multipart_parts.blob_id`. The same sweep pass also deletes uploads older than a new `AMPARI_MULTIPART_RETENTION_SECONDS` (default 7 days): delete the upload row (parts cascade) in one transaction, then unlink the part blobs — any blob missed between commit and unlink is unreferenced and caught by the next orphan pass. Abort uses the identical row-then-blob sequence. This keeps "DB row exists ⇒ blob is live; no row ⇒ orphan after threshold" as the single invariant.

### 4. Complete promotes part blobs into object segments — no byte copying

Multipart objects can be hundreds of gigabytes, so completion must not be O(object size): concatenating parts into one blob would hold the Complete request open for hours (real S3 returns promptly; SDKs time out) and transiently double disk usage. Instead, the part blobs *become* the object's storage.

CompleteMultipartUpload:
1. Parse the request XML (stdlib `xml.etree.ElementTree` on a size-capped body; the document is trivially flat — `MalformedXML` on parse failure).
2. Lock the upload row `FOR UPDATE` (missing → `NoSuchUpload`), load its parts, validate the manifest: strictly ascending part numbers (`InvalidPartOrder`), each listed part exists with matching ETag (`InvalidPart`), every part except the last ≥ 5 MiB (`EntityTooSmall`) — matching real S3 so SDK retry behavior is faithful.
3. In one transaction: upsert the `objects` row (`blob_id = NULL`, `size` = sum of part sizes, the upload's content-type/metadata, the multipart ETag computed from the parts' stored MD5s), insert one `object_segments` row per listed part pointing at the existing part blob, and delete the upload row (part rows cascade).
4. After commit, unlink only the leftovers: blobs of parts that were uploaded but omitted from the manifest, and the replaced object's previous blob/segments if the key existed.

Completion is O(part count) in DB work and moves zero bytes.

The read path generalizes from "one blob" to "ordered segments": `ObjectService.stream` resolves the object's segments (a single-part object's `blob_id` acts as one segment) and, for a range request, computes which segments intersect `[start, start+length)` from the cumulative sizes, then chains `BlobStore.iter_range` calls with per-segment offsets. `delete` and overwrite-in-`put` unlink all segment blobs of the replaced object. GET/HEAD headers (`Content-Length`, ETag, ranges) are unchanged.

Alternative considered: concatenate parts into one final blob so read paths stay single-blob. Rejected per above — O(size) completion time and 2× transient disk are unacceptable at hundred-GB scale; the segment read path is bounded, well-localized complexity.

Crash safety keeps the existing invariants: a crash before the commit leaves the upload intact (Complete is retryable); a crash after the commit only leaves unreferenced leftover blobs, which the orphan sweep collects. Concurrent Complete/Abort of the same upload serialize on the upload row; the loser sees the row gone and returns `NoSuchUpload`.

### 5. Listing endpoints are minimal but paginated

ListParts supports `max-parts` and `part-number-marker`, ordered by part number. ListMultipartUploads supports `prefix`, `max-uploads`, and `key-marker`/`upload-id-marker`, ordered by (key, upload id); `delimiter` is omitted (boto3 cleanup tooling doesn't need it). New builders in `s3/xml.py` follow the existing string-building style.

### 6. devAuth and access control reuse existing paths

CreateMultipartUpload resolves the bucket via `_resolve_bucket_for_write` (so devAuth auto-creates on first use); all multipart operations authorize against the bucket exactly like object operations, and emit access-log entries via `_logged` with their S3 operation names.

## Risks / Trade-offs

- [Read path now stitches segments; off-by-one in range/segment mapping corrupts reads] → The logic is confined to one resolver in `ObjectService.stream`; tests cover ranges that start, end, and span part boundaries, plus suffix ranges.
- [CopyObject of a multipart object re-streams all bytes into a single blob, so copying a hundred-GB object is slow and large] → Pre-existing behavior of `copy` (it already streams); documented as a limitation. Blob refcounting to share segments across objects is explicitly out of scope.
- [SQLite + concurrent UploadPart from one client (boto3 uploads parts in parallel) may hit write contention] → Parts blobs stream outside any transaction; the DB write per part is a single short insert. SQLite is already documented as single-instance/dev only.
- [Sweeper change is load-bearing: a bug that misses `multipart_parts` or `object_segments` references destroys live data] → Covered by dedicated tests: part blob with a live part row, and segment blob of a completed object, must both survive a sweep past the age threshold.
- [ETag-format change for multipart objects could surprise integrity-checking clients] → This matches real S3 behavior; single-part PutObject ETags are unchanged.
- [Widening `objects.size` to BigInteger touches an existing column] → Additive, lossless type change; covered by the existing automatic-migration path on both engines (SQLite stores 64-bit integers natively).

## Migration Plan

One Alembic migration: create the three tables, make `objects.blob_id` nullable, widen `objects.size` to BigInteger; applied automatically at startup (existing advisory-lock path covers simultaneous instance starts; SQLite column changes use batch mode). Existing rows keep their `blob_id` and need no backfill — a single-part object is simply an object with no segment rows. Rollback = downgrade dropping the tables and reverting column types, valid only while no multipart-completed (segmented or >2 GiB) objects exist; leftover part blobs are collected by the regular orphan sweep.

## Open Questions

None — scope deliberately excludes UploadPartCopy and checksum headers (revisit on demand).
