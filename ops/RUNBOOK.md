# Local operations

Start with `/health/live` for process health and `/health/ready` for database readiness. Check Docker, PostgreSQL and the identity provider before retrying writes.

Inspect operation state before retrying an ambiguous replacement. Use the supplied recovery and service-control commands with `--help`; avoid sending a new external request when the existing result is unknown. Database backups and simulator receipts must be reconciled together.

The write-pause control blocks new work; already-running work may finish. Per-process concurrency controls do not coordinate multiple API replicas. Keep backup files, environment variables, telemetry and runtime evidence out of Git.

For reproducible commands see [local setup](../docs/LOCAL_SETUP.md) and the [container rehearsal](container/README.md). None of these procedures establishes external deployment readiness.
