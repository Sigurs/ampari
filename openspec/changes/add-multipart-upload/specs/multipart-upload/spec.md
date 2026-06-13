# multipart-upload

## ADDED Requirements

### Requirement: Multipart upload lifecycle
The system SHALL support the S3 multipart upload API using path-style addressing: CreateMultipartUpload (`POST /<bucket>/<key>?uploads`), UploadPart (`PUT /<bucket>/<key>?partNumber=<n>&uploadId=<id>`), CompleteMultipartUpload (`POST /<bucket>/<key>?uploadId=<id>`), and AbortMultipartUpload (`DELETE /<bucket>/<key>?uploadId=<id>`), with S3-compatible XML responses and SigV4 authentication (header and presigned) applied exactly as for single-part object operations.

#### Scenario: boto3 transfer manager upload
- **WHEN** a boto3 client calls `upload_file` for a 20 MB file (above its multipart threshold) against an existing bucket
- **THEN** the upload succeeds and a subsequent `GET` of the key returns exactly the original 20 MB of bytes with the upload's `Content-Type` and `x-amz-meta-*` metadata

#### Scenario: Operations on an unknown upload id
- **WHEN** a client sends UploadPart, CompleteMultipartUpload, AbortMultipartUpload, or ListParts with an upload id that does not exist (or was already completed or aborted)
- **THEN** the system returns HTTP 404 with S3 error code `NoSuchUpload`

#### Scenario: devAuth bucket auto-creation
- **WHEN** a devAuth credential issues CreateMultipartUpload for its own bucket name before that bucket exists
- **THEN** the bucket is created automatically and the response returns an upload id, matching PutObject's devAuth behavior

### Requirement: Part upload and replacement
The system SHALL accept parts numbered 1–10000, store each part's bytes durably before acknowledging, return the part's MD5 hex digest as its ETag, and treat re-upload of an existing part number as an atomic replacement of that part.

#### Scenario: Part ETag
- **WHEN** a client uploads a part whose bytes have MD5 hex digest `d41d8cd98f00b204e9800998ecf8427e`
- **THEN** the UploadPart response carries ETag `"d41d8cd98f00b204e9800998ecf8427e"` and ListParts reports the same ETag for that part number

#### Scenario: Re-uploading a part number
- **WHEN** a client uploads part 2, uploads different bytes as part 2 again, and then completes the upload listing part 2 with the second ETag
- **THEN** the completed object contains the second version of part 2 and the first version's bytes are eventually removed from disk

### Requirement: Completion validation
CompleteMultipartUpload SHALL validate the client's part manifest before assembling the object: part numbers MUST be strictly ascending (`InvalidPartOrder`), every listed part MUST exist with a matching ETag (`InvalidPart`), every part except the last MUST be at least 5 MiB (`EntityTooSmall`), and an unparseable request body MUST yield `MalformedXML`. Parts uploaded but omitted from the manifest SHALL be excluded from the object and cleaned up.

#### Scenario: Wrong ETag in manifest
- **WHEN** a client completes an upload listing part 1 with an ETag that does not match the stored part
- **THEN** the system returns HTTP 400 with S3 error code `InvalidPart` and the upload remains open

#### Scenario: Undersized non-final part
- **WHEN** a client completes an upload whose manifest lists a 1 MiB part followed by another part
- **THEN** the system returns HTTP 400 with S3 error code `EntityTooSmall` and the upload remains open

### Requirement: Atomic completion with multipart ETag
CompleteMultipartUpload SHALL atomically materialize the object — the key SHALL never be observable in a partial state, and an interrupted completion SHALL leave either the previous object value or the upload still open and retryable. Completion SHALL NOT copy or rewrite part bytes: its work SHALL be proportional to the number of parts, not the object size, and SHALL require no additional disk space proportional to the object size, so objects of hundreds of gigabytes complete promptly. The completed object's ETag SHALL be the MD5 of the concatenated binary part MD5s, suffixed with `-<partCount>`, and the upload id SHALL be unusable afterwards. Concurrent Complete and Abort of the same upload SHALL resolve to exactly one winner, the loser receiving `NoSuchUpload`.

#### Scenario: Multipart ETag format
- **WHEN** a client completes an upload of 3 parts
- **THEN** the response, HeadObject, and GetObject all report an ETag of the form `"<32-hex>-3"` computed as md5-of-concatenated-part-md5s

#### Scenario: Completion does not rewrite bytes
- **WHEN** a client completes a multipart upload
- **THEN** the part blobs on disk become the completed object's storage in place (no new blob containing the object bytes is written), and free disk space does not decrease by the object's size during completion

#### Scenario: Crash during completion
- **WHEN** the process crashes before completion commits
- **THEN** subsequent GETs of the key return the previous object version or `NoSuchKey`, the upload is still listed as in progress, and retrying CompleteMultipartUpload succeeds

#### Scenario: Reading a completed multipart object
- **WHEN** a client GETs a completed multipart object, in full and with a `Range` that spans a part boundary
- **THEN** both responses return byte-identical data to the originally uploaded parts in order

### Requirement: Abort and listing
The system SHALL support AbortMultipartUpload (releasing all part storage), ListParts (`GET /<bucket>/<key>?uploadId=<id>` with `max-parts` and `part-number-marker` pagination, parts ordered by number), and ListMultipartUploads (`GET /<bucket>?uploads` with `prefix`, `max-uploads`, and `key-marker`/`upload-id-marker` pagination).

#### Scenario: Abort releases parts
- **WHEN** a client uploads parts and then aborts the upload
- **THEN** the response is HTTP 204, the upload no longer appears in ListMultipartUploads, and the part bytes are eventually removed from disk

#### Scenario: ListParts pagination
- **WHEN** an upload has 5 parts and a client calls ListParts with `max-parts=2`, following `NextPartNumberMarker` until `IsTruncated` is false
- **THEN** the responses together return parts 1 through 5 exactly once, in ascending order

### Requirement: Abandoned upload expiry
The system SHALL automatically remove multipart uploads (sessions and part storage) that have not been completed or aborted within a configurable retention period (`AMPARI_MULTIPART_RETENTION_SECONDS`, default 7 days), while part blobs belonging to live uploads SHALL never be removed by background cleanup regardless of age.

#### Scenario: Stale upload is expired
- **WHEN** an upload's age exceeds the retention period without completion
- **THEN** a cleanup pass removes the upload and its part blobs, and subsequent operations on its upload id return `NoSuchUpload`

#### Scenario: Live parts survive the orphan sweep
- **WHEN** a part blob's age exceeds the orphan threshold while its upload is still within retention
- **THEN** orphan cleanup leaves the blob in place and the part remains usable in CompleteMultipartUpload
