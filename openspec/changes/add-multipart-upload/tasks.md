# Tasks: Add Multipart Upload

## 1. Data model and configuration

- [x] 1.1 Add `MultipartUpload`, `MultipartPart`, and `ObjectSegment` models to `ampari/models.py` (per design: upload id = uuid hex PK, FK cascades, `UNIQUE (upload_id, part_number)` / `UNIQUE (object_id, seq)`, BigInteger sizes); make `Object.blob_id` nullable and `Object.size` BigInteger
- [x] 1.2 Write Alembic migration `0002`: create the three tables, alter `objects.blob_id` nullable and `objects.size` to BigInteger (SQLite batch mode); verify upgrade on SQLite and PostgreSQL
- [x] 1.3 Add `multipart_retention_seconds` to `Settings` and `load_settings` (`AMPARI_MULTIPART_RETENTION_SECONDS`, default 604800)

## 2. Segment-aware object service

- [x] 2.1 Generalize `ObjectService.stream` to resolve an object's storage as ordered segments (`blob_id` = single segment; otherwise `object_segments` rows) and map range `[start, start+length)` onto per-segment `iter_range` calls via cumulative sizes
- [x] 2.2 Make `ObjectService.delete` and the overwrite path in `put` unlink all segment blobs of the replaced object (rows cascade; blobs after commit)
- [x] 2.3 Verify `copy` of a segmented object streams correctly through the new `stream` path (result is a single-blob object); existing single-part tests stay green

## 3. Multipart service

- [x] 3.1 Create `ampari/multipart.py` service: `create` (session row), `upload_part` (blob write + part-row upsert with FOR UPDATE and IntegrityError retry, old blob deleted), `abort` (rows then blobs)
- [x] 3.2 Implement `complete`: lock upload row, validate manifest (`InvalidPartOrder`, `InvalidPart`, `EntityTooSmall` for non-final parts < 5 MiB), then in one transaction upsert the object row (`blob_id NULL`, summed size, multipart ETag from stored part MD5s), insert segment rows pointing at the part blobs, and delete the upload; afterwards unlink only omitted-part blobs and the replaced object's blobs — never copy part bytes
- [x] 3.3 Implement `list_parts` (order by part number, `max-parts`/`part-number-marker`) and `list_uploads` (order by key then upload id, `prefix`/`max-uploads`/`key-marker`/`upload-id-marker`)

## 4. HTTP API

- [x] 4.1 Add XML builders to `ampari/s3/xml.py`: `initiate_multipart_upload_result`, `complete_multipart_upload_result`, `list_parts_result`, `list_multipart_uploads_result`; add a size-capped parser for the CompleteMultipartUpload body raising `MalformedXML`
- [x] 4.2 Register `POST` on the object route in `ampari/s3/router.py` and add query-param dispatch: CreateMultipartUpload, CompleteMultipartUpload, UploadPart (before the CopyObject/PutObject branch), ListParts, AbortMultipartUpload, plus `GET ?uploads` on the bucket route for ListMultipartUploads
- [x] 4.3 Wire handlers through `_logged` (operation names) and `_authorize`; CreateMultipartUpload uses `_resolve_bucket_for_write` for devAuth auto-create; unknown upload ids return `NoSuchUpload` (404)

## 5. Cleanup

- [x] 5.1 Extend `OrphanSweeper._known_blob_ids` to union `objects.blob_id`, `object_segments.blob_id`, and `multipart_parts.blob_id`
- [x] 5.2 Add stale-upload expiry to the sweep pass: delete uploads older than retention (rows in one transaction, then part blobs)

## 6. Tests

- [x] 6.1 End-to-end happy path: boto3 `upload_file` above the multipart threshold round-trips bytes, content type, and metadata; ETag has `-<n>` form and matches md5-of-part-md5s
- [x] 6.2 Segment read tests: full GET of a multipart object; ranges that start, end, and span part boundaries; suffix ranges — all byte-identical to the source data
- [x] 6.3 No-copy completion test: after complete, the object's segment blob ids equal the listed parts' blob ids (bytes were not rewritten); DELETE of the object removes all segment blobs
- [x] 6.4 Lifecycle tests: abort releases parts; `NoSuchUpload` after complete/abort and for unknown ids; part re-upload replaces bytes; devAuth auto-creates the bucket on CreateMultipartUpload
- [x] 6.5 Validation tests: `InvalidPart` (wrong ETag), `InvalidPartOrder`, `EntityTooSmall`, `MalformedXML`; upload remains open and retryable after each failure; omitted parts are excluded and their blobs cleaned up
- [x] 6.6 Listing tests: ListParts pagination returns every part exactly once in order; ListMultipartUploads supports prefix and markers
- [x] 6.7 Sweeper tests: part blob with a live part row and segment blob of a completed object both survive a sweep past the age threshold; upload older than retention is fully removed; presigned UploadPart request authenticates
- [x] 6.8 Concurrency test: concurrent Complete and Abort of one upload yield exactly one winner and one `NoSuchUpload`

## 7. Documentation

- [x] 7.1 Update README: remove multipart from Known limitations, note UploadPartCopy/checksum exclusions and slow CopyObject of huge objects, document `AMPARI_MULTIPART_RETENTION_SECONDS` in the configuration table
- [x] 7.2 Run `./build.sh` (ruff, pytest, docker build) and fix any fallout
