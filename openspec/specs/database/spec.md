# database

## Purpose

Defines the persistence layer: backend selection, automatic migrations, the metadata model, and SQLite/PostgreSQL operational constraints.

## Requirements

### Requirement: Database backend selection
The system SHALL select its database from the `DATABASE_URL` environment variable, supporting SQLite and PostgreSQL, and SHALL default to a SQLite database file inside the data directory (`sqlite+aiosqlite:////data/ampari.db`) when unset.

#### Scenario: Default SQLite
- **WHEN** the application starts with no `DATABASE_URL` set
- **THEN** it creates and uses a SQLite database file in the data directory and serves requests normally

#### Scenario: PostgreSQL backend
- **WHEN** the application starts with `DATABASE_URL` pointing at a reachable PostgreSQL server
- **THEN** all metadata, user, and audit persistence uses PostgreSQL and the full test suite behavior is identical to SQLite

### Requirement: Automatic schema migrations
The system SHALL manage its schema with versioned migrations and apply any pending migrations automatically at startup, concurrently safe so that multiple instances starting simultaneously against PostgreSQL do not corrupt the schema.

#### Scenario: Fresh database
- **WHEN** the application starts against an empty database
- **THEN** all tables are created via migrations and the application becomes ready

#### Scenario: Simultaneous startup
- **WHEN** two instances start at the same time against the same empty PostgreSQL database
- **THEN** migrations are applied exactly once and both instances become ready

### Requirement: Metadata model
The database SHALL persist buckets (name, settings including the access-logging flag, timestamps), objects (bucket, key, blob reference, size, ETag, content type, user metadata, timestamps), users (access key id, secret, bucket grants), and audit log entries.

#### Scenario: Metadata survives restart
- **WHEN** objects, buckets, and users are created and the application is restarted
- **THEN** all of them are still present and usable

### Requirement: SQLite is single-writer-instance only
The system SHALL document SQLite as unsupported for multi-instance HA deployments, enable WAL journal mode for local concurrency, and emit a startup warning when SQLite is used, stating that HA requires PostgreSQL.

#### Scenario: SQLite startup warning
- **WHEN** the application starts using SQLite
- **THEN** a log line warns that SQLite is for single-instance use and PostgreSQL is required for HA
