# Evaluation

## Different questions need different checks

- Unit and integration tests check state transitions, authority, duplicate handling, accounting and failure recovery.
- Browser tests check visible state, input handling and the confirmation flow.
- Single-response evaluation checks an individual tool decision.
- Multi-turn evaluation checks an entire journey: clarification, proposal, confirmation and final stored state, including resuming after a handoff.

The version 3 multi-turn catalog contains 16 synthetic journeys across booking creation, booking changes, replacement requests and staff handoff/resume. It includes English/Korean and development/holdout splits. Two repetitions create 32 executions, not 32 independent cases. Catalog versions are frozen for comparison.

## Generate local reports without provider charges

The local database must be running and seeded. These commands use fake/scripted adapters and write ignored local reports:

```bash
mkdir -p evidence/evals evidence/multiturn
uv run python -m evals.run --mode fake --split dev --limit 5 --repeats 1
uv run python -m evals.multiturn.run --catalog multiturn-v3 --split dev --repeats 1 --output evidence/multiturn/protocol-dev.json
```

Use a new output name for each run. Scripted protocol success demonstrates the harness and workflow contract, not provider quality. Provider-backed evaluation requires deliberate `--live` opt-in and sufficient budget; inspect `--help` and use `--preflight` first.

## Reading the result

Final completion is the number of journeys passing all required checks divided by planned journeys, including unstarted ones. First-response appropriateness is measured separately before and after any server recovery. Latency is per message rather than the customer's thinking time. Unknown usage remains unknown; failure costs are included when recorded.

The reader verifies internal consistency and recomputes aggregates from rows. It is not a cryptographic signature of execution and does not replay the workflow when a report is opened. Raw reports can include sensitive operational details, so they stay local.

Before publication, a local provider run completed all 32 executions in the fixed v3 catalog; an earlier v2 run completed 24/32. These historical observations are not a general success-rate estimate and are not a fresh evaluation of this public commit. Original runtime reports, provider call IDs and local accounting records are intentionally not included. Re-run the catalog to produce evidence for your own environment.

`tests/fixtures/multiturn/` contains artificial parser fixtures. Their identifiers, timings, usage and text are fabricated; they are never benchmark evidence.
