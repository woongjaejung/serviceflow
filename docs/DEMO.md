# Six-minute guided demo

The [recorded UI tour](assets/serviceflow-tour.mp4) is a shorter silent overview of stored synthetic data with captions. The recording uses the Korean interface from before the language switch was added. The current app starts in English and supports Korean from the header. The script below is for a live six-minute presentation. It is a guide, not a claim that each operation was newly executed in the recorded clip.

| Time | Show | Explain |
| --- | --- | --- |
| 0:00–0:40 | Login and customer navigation | “ServiceFlow is a synthetic customer-support project. I focused on the boundary between a useful model suggestion and an authorized business change.” |
| 0:40–1:35 | A missing-time booking request | “The system should ask for missing details. The server retains the offered slots so a follow-up such as ‘the last one’ is checked against the actual choices.” |
| 1:35–2:25 | Proposal and explicit confirmation | “A proposal is not a saved booking. Confirmation is bound to the payload, and the server checks ownership, policy and current state again.” |
| 2:25–3:15 | Replacement request and receipt status | “The worker processes a durable job. A lost response is an unknown result, not proof of rejection, so reconciliation prevents duplicate external work.” |
| 3:15–4:10 | Customer handoff and separate agent session | “The agent can claim and resolve the case. Automation stays paused until resolution, and stale model responses do not reopen the old workflow.” |
| 4:10–5:10 | Single-response and multi-turn reports | “I separate a correct first decision from completed business work. Report denominators include unstarted cases; unknown costs are not displayed as zero.” |
| 5:10–6:00 | Limits and next steps | “This is local, uses synthetic data and simulated shipping, and has a fixed evaluation catalog. Production identity, real integrations and sustained external operation need separate validation.” |

## Preparation

Use the fake mode for a no-cost demo. Follow [Local setup](LOCAL_SETUP.md), start the simulator/worker and generate local evaluation reports. Check that the chosen customer has a product and usable future slots. A product with an existing active booking should use the change flow; do not cancel another person's record to prepare the presentation.

Use the exact products, times and state shown in the current environment. For a missing-time conversation, begin with “수리 예약을 하고 싶어요,” answer the follow-up using displayed options, and explicitly confirm. Changing the message invalidates the older confirmation. A screenshot or typed draft alone does not demonstrate a saved operation.

## Portfolio description

> Built a full-stack customer-service workflow demo with server-enforced ownership and confirmation, durable replacement processing, role-scoped human handoffs, and separate single-response and multi-turn evaluations. Developed failure-recovery and cost-accounting checks alongside a responsive customer and agent interface. Demonstrated the system with synthetic data and local identity/shipping services.

Do not describe it as serving real customers, using a real logistics integration or meeting production availability targets.
