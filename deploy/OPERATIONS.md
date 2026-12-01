# Production operations

## Database migration

Run the versioned migration gate before rolling out web and worker processes:

```bash
docker compose --profile tools run --rm migrate
```

The command exits non-zero if the database does not reach the schema version expected by the application.

## PostgreSQL backup

Create a timestamped custom-format backup in the `postgres-backups` volume:

```bash
docker compose --profile tools run --rm backup
```

Copy backups from the volume to encrypted off-host storage and apply a retention policy. A backup is not considered valid until a scheduled restore drill has run `pg_restore --list` and restored it into an isolated database where `/health/ready` and the test suite pass.

Restoration is intentionally not automated by this repository because it overwrites database state. Operators must select the exact backup, restore into a new database, validate it, then switch `CVS_DATABASE_URL` during a controlled maintenance window.

## Object storage

Keep the S3 bucket private, enable bucket versioning and server-side encryption, and apply lifecycle rules to old render outputs. Web and worker identities need only `GetObject`, `PutObject` and `DeleteObject` within the configured `CVS_S3_PREFIX`.

## Scaling

Run multiple worker replicas against PostgreSQL and S3. Atomic `FOR UPDATE SKIP LOCKED` claims prevent duplicate rendering. Set `CVS_MAX_CONCURRENT_RENDERS` to the capacity of the whole worker pool and size each worker for the peak memory of FFmpeg/Manim jobs.

## Release gates

Before production rollout, require:

- CI tests, dependency audit and container build are green;
- database migration and restore drill pass;
- OIDC issuer, audience and JWKS validation pass in staging;
- S3 upload/download/delete and lifecycle policies pass in staging;
- alert routing for no workers, render backlog, 5xx rate and service unavailability reaches the on-call channel;
- a full project proceeds from creation through approval, render, playback and download.
