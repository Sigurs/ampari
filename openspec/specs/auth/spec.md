# auth

## Purpose

Authenticates S3 API requests using AWS SigV4 and enforces the per-user, per-bucket credential model, including devAuth mode.

## Requirements

### Requirement: SigV4 request authentication
The system SHALL verify AWS Signature Version 4 on every S3 API request, supporting both the `Authorization` header form and the presigned query-string form, using constant-time signature comparison, and SHALL reject requests with missing, malformed, or invalid signatures with S3-compatible errors.

#### Scenario: Valid signed request
- **WHEN** a standard S3 SDK signs a request with an access key/secret pair that exists in the system
- **THEN** the request is authenticated and processed

#### Scenario: Wrong secret
- **WHEN** a request is signed with a known access key id but the wrong secret
- **THEN** the system returns HTTP 403 with S3 error code `SignatureDoesNotMatch`

#### Scenario: Unknown access key
- **WHEN** a request is signed with an access key id that does not exist (and devAuth mode is off)
- **THEN** the system returns HTTP 403 with S3 error code `InvalidAccessKeyId`

### Requirement: Credential model
The system SHALL store users each having one access key id and secret access key, with each user granted access to an explicit set of buckets; a user SHALL only be able to operate on buckets they are granted.

#### Scenario: Access to an ungranted bucket
- **WHEN** an authenticated user performs GetObject on a bucket they are not granted
- **THEN** the system returns HTTP 403 with S3 error code `AccessDenied`

#### Scenario: ListBuckets is scoped
- **WHEN** an authenticated user calls ListBuckets
- **THEN** only buckets granted to that user are returned

### Requirement: devAuth mode
The system SHALL provide a devAuth mode, enabled via `AMPARI_DEV_AUTH=true`, in which a request signed with an access key id that matches no stored user is verified against the synthesized credential `access_key_id == secret_access_key == bucket_name`, granting access only to the bucket of the same name and creating that bucket automatically on first use. Stored credentials SHALL continue to work normally in devAuth mode.

#### Scenario: First use creates the bucket
- **WHEN** devAuth mode is on and a client configured with access key `projectx`, secret `projectx` puts an object to bucket `projectx` that does not yet exist
- **THEN** the bucket is created automatically and the upload succeeds

#### Scenario: devAuth credential cannot cross buckets
- **WHEN** devAuth mode is on and a client authenticated as `projectx`/`projectx` attempts GetObject on bucket `projecty`
- **THEN** the system returns HTTP 403 with S3 error code `AccessDenied`

#### Scenario: Mismatched devAuth secret
- **WHEN** devAuth mode is on and a request to bucket `projectx` is signed with access key `projectx` but a secret other than `projectx`
- **THEN** the system returns HTTP 403 with S3 error code `SignatureDoesNotMatch`

#### Scenario: devAuth off
- **WHEN** devAuth mode is disabled and a request uses a synthesized bucket-name credential not present in the database
- **THEN** the system returns HTTP 403 with S3 error code `InvalidAccessKeyId`

### Requirement: Secrets are never logged
The system SHALL never write secret access keys, admin passwords, or computed signatures to logs, audit records, or error responses.

#### Scenario: Failed auth log entry
- **WHEN** a request fails signature verification and the failure is logged
- **THEN** the log entry contains the access key id at most, and no secret or signature material
