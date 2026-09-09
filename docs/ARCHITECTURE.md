# Architecture

## Request and authority flow

```mermaid
flowchart LR
    Customer[Customer browser] --> API[FastAPI]
    API --> Identity[Server session and ownership]
    Identity --> Policy[Policy and state checks]
    Policy --> Model[Fake or provider adapter]
    Model --> Proposal[Validated proposal]
    Proposal --> Confirm[Customer confirmation]
    Confirm --> Recheck[Server recheck]
    Recheck --> DB[(PostgreSQL)]
    DB --> Worker[Durable replacement worker]
    Worker --> Shipping[Local shipping simulator]
```

The browser submits a message or form. The model selects from allowed tools; it cannot directly write arbitrary database records. The server validates identity, resource ownership, policy and input. Missing booking information is requested before a proposal can be confirmed. Displayed slot choices are retained so later references can be checked against the actual choices.

Confirmation binds the customer to a specific proposed payload. The server verifies the confirmation, payload hash and current database state again before committing. Repeated requests reuse stored outcomes. Database constraints protect concurrent reservations.

## External work and uncertainty

A confirmed replacement reserves inventory and creates a durable job. A separate worker talks to a local shipping simulator. The simulator persists receipts independently, allowing response-loss and restart scenarios to be exercised.

Queued, executing, accepted, rejected and unknown outcomes are different states. An ambiguous response does not prove failure and must not trigger an uncontrolled duplicate submission or premature inventory release. Recovery reconciles persisted jobs and external receipts.

## Identity and human handoff

The local OpenID Connect flow uses server-side sessions and CSRF protection. Customer and agent routes have different role requirements. Customer data and staff queues are scoped by the authenticated principal's organization.

A handoff pauses automated conversation handling. An agent claims the case, records a resolution and allows the customer to resume. An old response or confirmation is not revived by the handoff transition. Staff resolution itself does not silently change a booking or shipment.

## Evaluation and operations

Single-response evaluation and multi-turn completion are separate measurements. The staff UI reads stored reports; viewing the UI does not run the model. The multi-turn reader validates catalog metadata, denominators, states and usage consistency before aggregating rows. It returns a compact projection rather than raw conversations and tool arguments.

Resource controls, a write-pause switch, durable cost accounting, local load testing and backup/restore drills support operational experiments. Concurrency guards are per process. Local drills do not establish multi-region availability or production readiness.

## Code map

| Path | Responsibility |
| --- | --- |
| `apps/web/src/` | Login, customer workflows and staff views |
| `src/serviceflow/api/` | HTTP contracts and authorization |
| `src/serviceflow/domain/` | Workflow rules and state transitions |
| `src/serviceflow/adapters/` | Model calls and durable cost accounting |
| `src/serviceflow/worker/` | Replacement job execution |
| `src/serviceflow/simulators/` | Local external-system simulator |
| `db/migrations/` | Database evolution |
| `evals/` | Fixed catalogs and evaluation execution |
| `tests/` | Unit, contract and database checks |
| `ops/` | Local execution, load and recovery tools |
