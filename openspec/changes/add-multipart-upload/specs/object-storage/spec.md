# object-storage (delta)

## MODIFIED Requirements

### Requirement: Volume-backed blob store
The system SHALL store object bytes as blob files under a configurable data directory (`AMPARI_DATA_DIR`, default `/data`), with blob filenames derived from generated UUIDs — never from bucket names or object keys — and the database mapping each `(bucket, key)` to its blob or to an ordered sequence of segment blobs (for multipart-completed objects). Reads, including `Range` reads, SHALL return the bytes of the segments in order as one contiguous object.

#### Scenario: Hostile object key
- **WHEN** a client uploads an object whose key contains `../`, very long segments, or non-ASCII characters
- **THEN** the bytes are stored inside the data directory in a UUID-named blob file and no path outside the data directory is read or written

#### Scenario: Range read across segment boundary
- **WHEN** a client requests a byte range of a multipart-completed object that starts inside one segment and ends inside a later one
- **THEN** the response contains exactly the requested bytes, identical to the same range of the originally uploaded data

### Requirement: Orphaned blob cleanup
The system SHALL detect and delete blob files that are not referenced by any object, object-segment, or multipart-part database row and are older than a safety threshold, at startup and periodically, so crashes between blob write and metadata commit do not leak disk space.

#### Scenario: Crash leaves an orphan
- **WHEN** a blob file exists with no referencing database row and its mtime is older than the safety threshold
- **THEN** the cleanup pass deletes the file and logs the deletion

#### Scenario: Referenced blobs are not orphans
- **WHEN** blob files older than the safety threshold are referenced by a part row of an in-progress multipart upload or by a segment row of a completed object
- **THEN** the cleanup pass leaves those files in place

### Requirement: ETag computation
The system SHALL compute the MD5 hex digest of the object bytes during upload streaming and store it as the object's ETag for single-part uploads (PutObject and CopyObject), matching S3 single-part upload semantics. Objects created by CompleteMultipartUpload SHALL instead carry the S3 multipart ETag (MD5 of concatenated binary part MD5s, suffixed with `-<partCount>`).

#### Scenario: ETag matches content
- **WHEN** a client uploads a body whose MD5 hex digest is `d41d8cd98f00b204e9800998ecf8427e`
- **THEN** PutObject, HeadObject, and GetObject all report ETag `"d41d8cd98f00b204e9800998ecf8427e"`

#### Scenario: Multipart object ETag is not a body digest
- **WHEN** an object is created via CompleteMultipartUpload from 2 parts
- **THEN** its ETag has the form `"<32-hex>-2"` and is not required to equal the MD5 of the object bytes
