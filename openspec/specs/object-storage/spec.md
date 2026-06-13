# object-storage

## Purpose

Defines the volume-backed blob store: safe object storage, atomic writes, multi-instance coordination, orphan cleanup, and ETag computation.

## Requirements

### Requirement: Volume-backed blob store
The system SHALL store object bytes as blob files under a configurable data directory (`AMPARI_DATA_DIR`, default `/data`), with blob filenames derived from generated UUIDs — never from bucket names or object keys — and the database mapping each `(bucket, key)` to its blob.

#### Scenario: Hostile object key
- **WHEN** a client uploads an object whose key contains `../`, very long segments, or non-ASCII characters
- **THEN** the bytes are stored inside the data directory in a UUID-named blob file and no path outside the data directory is read or written

### Requirement: Atomic writes
The system SHALL stream uploads to a temporary file on the same filesystem, sync it, and atomically rename it into place before committing the metadata row; an object SHALL never be observable in a partially written state.

#### Scenario: Interrupted upload
- **WHEN** an upload is aborted midway (client disconnect or process crash)
- **THEN** subsequent GET requests for that key return either the previous version of the object or `NoSuchKey` — never truncated bytes

#### Scenario: Concurrent overwrite
- **WHEN** two instances write the same key at the same time while a third reader streams a GET of the existing object
- **THEN** the reader receives a complete, consistent copy of one version, and after both writes the key resolves to exactly one of the two new versions

### Requirement: Multi-instance safety
The system SHALL coordinate concurrent access exclusively through filesystem atomic operations and database transactions, requiring no instance-to-instance communication or lock files, so multiple stateless instances can share one volume and database.

#### Scenario: Two instances, one volume
- **WHEN** two application instances run against the same data directory and database and clients perform interleaved puts, gets, lists, and deletes through both
- **THEN** all operations succeed with consistent results and no errors caused by cross-instance interference

### Requirement: Orphaned blob cleanup
The system SHALL detect and delete blob files that have no corresponding database row and are older than a safety threshold, at startup and periodically, so crashes between blob write and metadata commit do not leak disk space.

#### Scenario: Crash leaves an orphan
- **WHEN** a blob file exists with no database row and its mtime is older than the safety threshold
- **THEN** the cleanup pass deletes the file and logs the deletion

### Requirement: ETag computation
The system SHALL compute the MD5 hex digest of the object bytes during upload streaming and store it as the object's ETag, matching S3 single-part upload semantics.

#### Scenario: ETag matches content
- **WHEN** a client uploads a body whose MD5 hex digest is `d41d8cd98f00b204e9800998ecf8427e`
- **THEN** PutObject, HeadObject, and GetObject all report ETag `"d41d8cd98f00b204e9800998ecf8427e"`
