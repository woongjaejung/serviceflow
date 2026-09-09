# Isolated container rehearsal

This package builds the API, worker, shipping simulator and web app with a separate PostgreSQL database. It binds the web entry point to loopback port 8180 and forces a fake model with zero provider budget.

```bash
docker compose -f ops/container/compose.rehearsal.yaml build
docker compose -f ops/container/compose.rehearsal.yaml up -d --wait
```

Open `http://127.0.0.1:8180`. This package uses synthetic account selectors rather than the local Keycloak customer navigation. For the login UI, use the root README and local setup guide.

Optional verification creates synthetic data and checks persisted outcomes:

```bash
uv run python ops/container/verify_rehearsal.py --restart --output evidence/container-check.json
```

The API, worker and simulator share a network namespace; recreate them together when replacing the API container. Volumes retain database and simulator state. This is a local packaging rehearsal, not an internet-facing deployment template.
