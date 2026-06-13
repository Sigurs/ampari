# s3-api

## Purpose

Defines the S3-compatible HTTP API surface: bucket and object operations, listing, error responses, presigned URLs, and single-region behavior.

## Requirements

### Requirement: Bucket operations
The system SHALL support S3-compatible bucket operations: CreateBucket (`PUT /<bucket>`), DeleteBucket (`DELETE /<bucket>`), HeadBucket (`HEAD /<bucket>`), and ListBuckets (`GET /`), using path-style addressing and returning S3-compatible XML responses and error codes.

#### Scenario: Create and list a bucket
- **WHEN** an authenticated client sends `PUT /my-bucket` followed by `GET /`
- **THEN** the bucket is created and the ListBuckets XML response includes `my-bucket`

#### Scenario: Delete a non-empty bucket
- **WHEN** a client sends `DELETE /my-bucket` while the bucket contains at least one object
- **THEN** the system returns HTTP 409 with S3 error code `BucketNotEmpty`

#### Scenario: Operation on a missing bucket
- **WHEN** a client sends `HEAD /no-such-bucket`
- **THEN** the system returns HTTP 404

### Requirement: Object operations
The system SHALL support PutObject, GetObject, HeadObject, DeleteObject, and CopyObject for keys up to 1024 bytes, preserving `Content-Type` and user metadata (`x-amz-meta-*`), returning an ETag on write, and supporting `Range` requests on read.

#### Scenario: Put then get an object
- **WHEN** a client uploads a body to `PUT /my-bucket/path/to/file.txt` and then requests `GET /my-bucket/path/to/file.txt`
- **THEN** the response returns the identical bytes, the original `Content-Type`, the stored `x-amz-meta-*` headers, and the same ETag returned by the upload

#### Scenario: Range read
- **WHEN** a client sends `GET` for an existing object with header `Range: bytes=0-99`
- **THEN** the system returns HTTP 206 with exactly the first 100 bytes and a correct `Content-Range` header

#### Scenario: Get a missing object
- **WHEN** a client requests `GET /my-bucket/missing-key`
- **THEN** the system returns HTTP 404 with S3 error code `NoSuchKey`

### Requirement: Object listing
The system SHALL implement ListObjectsV2 (`GET /<bucket>?list-type=2`) including `prefix`, `delimiter`, `max-keys`, and `continuation-token` parameters, with lexicographically ordered keys and `CommonPrefixes` grouping.

#### Scenario: List with prefix and delimiter
- **WHEN** a bucket contains keys `a/1.txt`, `a/2.txt`, and `b/1.txt` and a client lists with `prefix=` and `delimiter=/`
- **THEN** the response contains CommonPrefixes `a/` and `b/` and no Contents entries

#### Scenario: Pagination
- **WHEN** a bucket contains more keys than `max-keys` and the client passes the returned `NextContinuationToken` to a second request
- **THEN** the two responses together return every key exactly once, in lexicographic order

### Requirement: S3-compatible error responses
The system SHALL return errors as S3-compatible XML documents containing `Code`, `Message`, and `Resource` elements, with HTTP status codes matching S3 semantics, so that standard S3 SDKs surface typed errors.

#### Scenario: SDK receives a typed error
- **WHEN** a boto3 client calls `head_bucket` on a missing bucket
- **THEN** boto3 raises its standard `404`/`NoSuchBucket`-mapped client error rather than a parse failure

### Requirement: Presigned URLs
The system SHALL accept SigV4 presigned URLs (query-string `X-Amz-Signature` form) for GetObject and PutObject, honoring `X-Amz-Expires`, and SHALL reject expired or signature-invalid presigned requests.

#### Scenario: Presigned download
- **WHEN** a client generates a presigned GET URL with an S3 SDK using valid credentials and fetches it without an `Authorization` header
- **THEN** the object bytes are returned with HTTP 200

#### Scenario: Expired presigned URL
- **WHEN** a client fetches a presigned URL after its `X-Amz-Expires` window has passed
- **THEN** the system returns HTTP 403 with S3 error code `AccessDenied` (request expired)

### Requirement: Single region
The system SHALL operate as a single region whose name is set by `AMPARI_REGION` (default `local`) and SHALL report that region in API responses such as GetBucketLocation.

#### Scenario: Bucket location
- **WHEN** a client calls GetBucketLocation on an existing bucket with default configuration
- **THEN** the response reports the region `local`
