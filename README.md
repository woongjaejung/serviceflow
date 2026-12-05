# ServiceFlow

A customer-service workflow demo where AI can propose a change, but the server controls what is allowed and the customer confirms what gets saved.

![ServiceFlow customer workspace](docs/assets/customer-workspace.png)

ServiceFlow connects conversations, service appointments, replacement requests and staff handoffs. It is a local portfolio project using synthetic customers and a shipping simulator. It does not connect to real customer systems or send real shipments.

The interface starts in English. Use **English / 한국어** on the login page or workspace header to switch languages. Your choice stays on this browser after refresh; conversation content keeps its original language.

## Demo

![Demo walkthrough in the English interface: a customer opens the workspace, types "Please ship a replacement filter to my home.", the model proposes a filter replacement that is shown for review with nothing saved yet, the customer confirms, the request is queued and then completed by the local shipping simulator, the saved record appears in the replacement status list, the interface switches to Korean and back, and a staff handoff pauses AI replies](docs/assets/demo-walkthrough.gif)

Recorded from the local stack with the fake model and synthetic data ([MP4 version](docs/assets/demo-walkthrough.mp4)).

## How it works

![ServiceFlow workflow: a customer message is saved as a turn and a budget is reserved, the model proposes one tool call, the server checks ownership, policy and state and stores only a proposal, the customer confirms, and the server rechecks before saving a booking or queuing a durable replacement job; a handoff pauses the AI until a staff agent resolves it](docs/assets/workflow.png)

The model can only propose. Server code decides what is allowed, and nothing is saved until the customer confirms.

## Explore

- [Earlier recorded UI tour](docs/assets/serviceflow-tour.mp4) — an earlier silent, captioned tour of the local customer workspace in the Korean interface. It shows stored synthetic data, not a new model evaluation.
- [Six-minute guided demo](docs/DEMO.md) — narration, workflow and verification points.
- [Architecture](docs/ARCHITECTURE.md) — trust boundaries, confirmation, durable jobs and recovery.
- [Local setup](docs/LOCAL_SETUP.md) — run the login experience with a fake model and no provider key.
- [Evaluation](docs/EVALUATION.md) — fixed scenarios, multi-turn checks, the recorded OpenAI runs and honest measurement boundaries.

## What it demonstrates

| Capability | Behavior |
| --- | --- |
| Conversations | Ask for missing information, propose a booking or replacement, resume after staff assistance. |
| Explicit confirmation | A proposal alone does not change a booking or reserve replacement inventory. |
| Server authority | Ownership, policy, current state and confirmation are checked outside the model. |
| Durable processing | Confirmed replacement jobs survive process restarts; ambiguous external outcomes remain distinct from success. |
| Staff workflows | Separate customer and agent roles, organization-scoped handoffs and evaluation views. |
| Practical UX | English/Korean language switching, responsive navigation, preserved drafts, readable outcomes and jumps to the latest reply. |
| Cost control | Persisted usage accounting, reservation of estimated cost and a configurable cumulative spending cap. |

## Run locally

Requirements: Docker with Compose, Python 3.13, uv and Node 24. Use the pinned dependency lockfiles.

```bash
uv sync --frozen
npm --prefix apps/web ci
cp .env.example .env

docker compose -f ops/compose.yaml up -d --wait
uv run alembic upgrade head
uv run python -m serviceflow.db.seed
mkdir -p evidence/evals evidence/multiturn
```

The sample defaults to a fake model. No API key is required. Continue with [local login setup](docs/LOCAL_SETUP.md) to use the customer navigation shown above. The optional [container rehearsal](ops/container/README.md) runs a separate synthetic-selector demo at port 8180.

## Verify

Start the test database using the Compose command above, then run:

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy src
uv run pytest
npm --prefix apps/web run lint
npm --prefix apps/web run typecheck
npm --prefix apps/web run build
```

Browser tests have different runtime requirements. [Local setup](docs/LOCAL_SETUP.md#browser-checks) explains the mock-only, database and login suites. GitHub Actions defines those checks; a workflow file is not a claim that a particular remote run passed.

## Scope and publication

This is a single-server local demonstration, not a deployed production platform. The identity provider is a local Keycloak realm; shipping is simulated; evaluation cases are fixed synthetic examples. Repeated cases are not independent customers or proof of general model quality.

Only implementation, tests, sanitized parser fixtures and selected public documentation/media are included. Local environment files, account/session state, raw model traces, backups, internal progress notes and original execution reports are intentionally excluded. Parser fixtures are artificial test inputs, not benchmark evidence. [Publication policy](docs/PUBLICATION.md) describes the checks.
