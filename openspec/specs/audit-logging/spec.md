# audit-logging

## Purpose

Records admin activity and per-bucket S3 access as audit and access log entries for observability and compliance.

## Requirements

### Requirement: Admin activity audit log
When `AMPARI_AUDIT_LOG=true`, the system SHALL record every state-changing admin action (login, bucket create/delete, logging toggle, user create/delete, grant change) as an audit entry containing timestamp, actor, action, target, and outcome. When the flag is false or unset, no admin audit entries SHALL be recorded.

#### Scenario: Admin action is audited
- **WHEN** audit logging is enabled and the admin deletes a user
- **THEN** an audit entry records the timestamp, the admin actor, the `user.delete` action, and the deleted user's access key id

#### Scenario: Audit disabled
- **WHEN** `AMPARI_AUDIT_LOG` is unset and the admin creates a bucket
- **THEN** no audit entry is recorded

### Requirement: Per-bucket access logging
The system SHALL support a per-bucket access-logging flag; while enabled, every S3 API operation on that bucket (puts, gets, heads, deletes, lists, including denied attempts) SHALL produce an access log entry containing timestamp, access key id, operation, object key where applicable, and result status.

#### Scenario: Bucket activity is logged
- **WHEN** access logging is enabled on `my-bucket` and a client gets an object from it
- **THEN** an access entry records the timestamp, the client's access key id, `GetObject`, the object key, and status 200

#### Scenario: Denied request is logged
- **WHEN** access logging is enabled on `my-bucket` and an ungranted user attempts GetObject
- **THEN** an access entry records the attempt with status 403

#### Scenario: Logging off by default
- **WHEN** a bucket is created and clients operate on it without the flag being enabled
- **THEN** no access entries are recorded for that bucket

### Requirement: Log destinations
Audit and access entries SHALL be persisted to the database (powering the admin UI view) and simultaneously emitted as single-line JSON to stdout for container log collection.

#### Scenario: JSON line on stdout
- **WHEN** an audited event occurs
- **THEN** the process emits one parseable JSON object on stdout containing the same fields as the database entry

### Requirement: Logging must not block the data path
Audit and access log writes SHALL be performed asynchronously; a logging failure (e.g., transient database error) SHALL not fail or delay the S3 operation that triggered it, and SHALL itself be reported to stderr.

#### Scenario: Log write failure
- **WHEN** the audit table is temporarily unwritable and a client performs a logged S3 operation
- **THEN** the S3 operation still succeeds and the logging failure is reported to stderr
