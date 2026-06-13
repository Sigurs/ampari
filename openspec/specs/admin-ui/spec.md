# admin-ui

## Purpose

Provides the admin web UI for managing buckets, users, access keys, and viewing audit activity.

## Requirements

### Requirement: Admin authentication
The system SHALL serve an admin web UI under `/admin` protected by a login form that validates against `AMPARI_ADMIN_USER` and `AMPARI_ADMIN_PASSWORD` using constant-time comparison, issuing a signed session cookie on success. When the admin credentials are not configured, the admin UI SHALL be disabled and return HTTP 404.

#### Scenario: Successful login
- **WHEN** the configured admin username and password are submitted to the login form
- **THEN** a session cookie is set and the browser is redirected to the admin dashboard

#### Scenario: Unauthenticated access
- **WHEN** a request without a valid session cookie targets any admin page other than login
- **THEN** the browser is redirected to the login page

#### Scenario: Admin not configured
- **WHEN** `AMPARI_ADMIN_USER` or `AMPARI_ADMIN_PASSWORD` is unset and `/admin` is requested
- **THEN** the system returns HTTP 404

### Requirement: Bucket management
The admin UI SHALL allow the admin to list buckets with object counts and total size, create buckets, delete empty buckets, and toggle per-bucket access logging.

#### Scenario: Create a bucket
- **WHEN** the admin submits the create-bucket form with a valid bucket name
- **THEN** the bucket exists and appears in the bucket list and via the S3 ListBuckets API for granted users

#### Scenario: Toggle access logging
- **WHEN** the admin enables access logging on a bucket
- **THEN** subsequent S3 operations on that bucket produce access log entries

#### Scenario: Delete a non-empty bucket
- **WHEN** the admin attempts to delete a bucket that contains objects
- **THEN** the deletion is refused with an explanatory message and the bucket remains

### Requirement: User and key management
The admin UI SHALL allow the admin to create users (generating an access key id and secret), assign or revoke bucket grants, and delete users. The secret access key SHALL be displayed only once, at creation time.

#### Scenario: Create a user
- **WHEN** the admin creates a user with a grant to bucket `my-bucket`
- **THEN** the generated access key and secret are shown once, and an S3 client using them can access `my-bucket`

#### Scenario: Secret shown only once
- **WHEN** the admin revisits a user's detail page after creation
- **THEN** the access key id is visible but the secret is not retrievable

#### Scenario: Delete a user
- **WHEN** the admin deletes a user
- **THEN** S3 requests signed with that user's credentials return HTTP 403 with `InvalidAccessKeyId`

### Requirement: Audit log view
When audit logging is enabled, the admin UI SHALL provide a page listing audit log entries (most recent first) with timestamp, actor, action, and target, filterable by bucket.

#### Scenario: View recent admin activity
- **WHEN** audit logging is enabled and the admin creates a bucket, then opens the audit log page
- **THEN** the bucket-creation event appears at the top of the list
