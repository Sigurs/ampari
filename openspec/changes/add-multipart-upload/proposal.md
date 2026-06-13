# Add Multipart Upload

## Why

ampari rejects multipart uploads, so boto3's high-level `upload_file`/`upload_fileobj` (and most S3 SDK transfer managers) fail for any object above the 8 MB default threshold. The README lists multipart as the top known limitation and "the obvious follow-up" — without it, the server cannot claim compatibility with the most common large-object workflow.

## What Changes

- Implement the S3 multipart upload API: CreateMultipartUpload (`POST /<bucket>/<key>?uploads`), UploadPart (`PUT /<bucket>/<key>?partNumber=N&uploadId=...`), CompleteMultipartUpload (`POST /<bucket>/<key>?uploadId=...`), AbortMultipartUpload (`DELETE /<bucket>/<key>?uploadId=...`), and ListParts (`GET /<bucket>/<key>?uploadId=...`).
- Add ListMultipartUploads (`GET /<bucket>?uploads`) so clients can discover and clean up in-progress uploads.
- Add `POST` to the S3 object route (currently only GET/PUT/DELETE/HEAD are registered) and dispatch on the `uploads`/`uploadId`/`partNumber` query parameters.
- Persist upload sessions, parts, and object segments in three new tables (`multipart_uploads`, `multipart_parts`, `object_segments`) via an Alembic migration; part bytes are stored as ordinary UUID-named blobs.
- Completion promotes part blobs into the object's segments — no byte copying, so completing a hundreds-of-GB object is fast and needs no extra disk. Reads (including ranges) stitch across segments.
- Completed objects get the S3 multipart ETag (`md5-of-concatenated-part-md5s` + `-<partCount>`), not a whole-body MD5.
- Widen `objects.size` to a 64-bit column (currently 32-bit on PostgreSQL, capping objects at ~2 GiB).
- Teach the orphan sweeper that blobs referenced by part rows are live, and extend it to expire abandoned multipart uploads (configurable retention, parts and session removed together).
- Support UploadPartCopy is **out of scope**; versioning/checksum-algorithm headers remain out of scope.

## Capabilities

### New Capabilities
- `multipart-upload`: The S3 multipart upload API surface and its lifecycle semantics — create/upload-part/complete/abort/list-parts/list-uploads, part validation rules, multipart ETag format, atomicity of completion, and cleanup of abandoned uploads.

### Modified Capabilities
- `object-storage`: The "Volume-backed blob store" requirement generalizes from one blob per object to one-or-more ordered segment blobs. The "ETag computation" requirement is scoped to single-part uploads (multipart-completed objects carry the multipart ETag format). The "Orphaned blob cleanup" requirement changes from "no corresponding database row in `objects`" to "not referenced by any object, segment, or multipart-part row", so live blobs survive the sweep.

## Impact

- **Code**: `ampari/s3/router.py` (new routes + dispatch), `ampari/s3/xml.py` (new XML builders/parsers), a new `ampari/multipart.py` (session/part service, completion), `ampari/objects.py` (segment-aware stream/delete/overwrite), `ampari/models.py` + new Alembic migration (three tables, nullable `objects.blob_id`, BigInteger `objects.size`), `ampari/sweep.py` (segment/part-aware orphan scan, stale-upload expiry), `ampari/config.py` (retention setting). `ampari/blobstore.py` is unchanged.
- **API**: new S3 endpoints; existing endpoints unchanged. SigV4 (header and presigned) must cover POST requests.
- **Dependencies**: none added.
- **Operations**: one new env var for abandoned-upload retention; database migration applied automatically at startup as today.
- **Docs**: README "Known limitations" section updated.
