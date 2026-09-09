# Local setup

Use synthetic data only. The credentials in the sample configuration and Keycloak realm are deliberately public local fixtures. Do not reuse them for external deployment.

## Customer and staff login

Complete the installation, database migration and seed commands in the root README. Start the local identity provider and wait for its discovery endpoint before seeding identity links:

```bash
docker compose -f ops/compose.oidc.yaml up -d
curl --fail http://127.0.0.1:8081/realms/serviceflow/.well-known/openid-configuration
uv run python ops/seed_s4_identity.py
```

Run the API in one terminal and the web app in another:

```bash
SERVICEFLOW_SYNTHETIC_AUTH=false SERVICEFLOW_OIDC_ENABLED=true SERVICEFLOW_LLM_MODE=fake uv run uvicorn serviceflow.api.main:create_app --factory --host 127.0.0.1 --port 8000 --no-access-log
```

```bash
npm --prefix apps/web run dev -- --host 127.0.0.1 --port 5173
```

Open `http://127.0.0.1:5173`. Customer: `customer-northstar`; agent: `agent-northstar`. Both use the public fixture password `serviceflow-local-only`. Use separate browser profiles for simultaneous customer and staff sessions. The Keycloak credential-entry page uses its own theme.

Replacement processing needs two additional terminals:

```bash
uv run uvicorn serviceflow.simulators.shipping:create_app --factory --host 127.0.0.1 --port 8010 --no-access-log
```

```bash
uv run python -m serviceflow.worker.jobs
```

Keep local state and database volumes. Stop services with `docker compose -f ops/compose.yaml stop` and `docker compose -f ops/compose.oidc.yaml stop`; do not delete volumes to troubleshoot routine errors.

## Optional provider calls

Keep `OPENAI_API_KEY` in the ignored root `.env` or inject it through the server environment. Never use a `VITE_` variable for a provider key. Set `SERVICEFLOW_LLM_MODE=openai` explicitly only when paid calls are intended. The sample's fake default makes no provider calls.

The current adapter contract uses `gpt-5.6-luna` with reasoning `none`; access depends on the provider account. `low` is an explicit alternative. These are project settings, not a claim about universal availability or current provider pricing. The server persists charged or reserved usage against its configured budget. Review adapter rate assumptions and the local budget before enabling paid evaluation.

## Browser checks

Install the browser binary once:

```bash
npm --prefix apps/web exec -- playwright install chromium
```

The following tests replace API responses in the browser and do not call a model:

```bash
npm --prefix apps/web run test:e2e -- '(^|/)(conversation|replacement)\.spec\.ts$'
```

The full `test:e2e` suite requires a seeded local API with `SERVICEFLOW_SYNTHETIC_AUTH=true`, `SERVICEFLOW_OIDC_ENABLED=false`, `SERVICEFLOW_LLM_MODE=fake`, plus the shipping simulator and worker. The `test:oidc` suite requires the opposite identity flags, fake mode, identity seeding and at least one locally generated single-response report. These suites create synthetic records. Do not run them against shared customer data.

## Evaluation directories

Runtime reports are not distributed. Create the ignored `evidence/evals` and `evidence/multiturn` directories before opening the operations views. Empty reports are expected on a new installation. Generate reports using the commands in [Evaluation](EVALUATION.md); never copy parser fixtures into these directories.

## Display language

The app defaults to English, including when the browser prefers Korean. Choose **한국어** on the login page or in the workspace header for Korean. The selection is saved locally in this browser; blocked browser storage still allows switching for the current page. Switching does not reset drafts or confirmation state and makes no model requests. Customer messages, model replies and stored product names keep their original language. Dates retain the Asia/Seoul time zone.
