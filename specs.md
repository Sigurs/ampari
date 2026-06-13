Containerized application that provides S3 compatible storage.

Features:
- Project name: ampari
- Project URL: https://github.com/sigurs/ampari
- Containerized. Should run as non-root and compatible with random UID/GID.
- Latest Python3.14 but make it fast. Use Poetry for managing dependencies.
- Should be S3 compatible (including signed URLs).
- Single region.
- Files should be stored in a volume.
- Stateless - should support running multiple instances in HA. Storage handles replication not the application.
- Database should default to sqlite (non-HA) but Postgres should also be supported.
- Main use is for local development. "devAuth" mode via env variable that allows creation of buckets dynamically as they are used by clients.
  - In devAuth mode bucket_name = access key id = access key
- Simple admin UI for bucket and user (key/secret) management. Single admin user (for now - oidc etc.) that is defined via envs.
- Optional audit logging that logs admin activity, and bucket level toggleable logging that logs all bucket activity.
- Build script in root
  - GitHub CI/CD support.