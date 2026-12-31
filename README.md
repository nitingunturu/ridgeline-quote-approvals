# Ridgeline Quote Approvals

Takes draft quotes from the extraction team, prices them against the nightly
reporting export, checks stock through the hourly API, and routes them to the
right approver. A person signs off on every quote. Nothing writes to SAP.

## Repository

<!-- TODO: replace with your public GitHub URL before submitting -->
https://github.com/YOUR-USERNAME/ridgeline-quote-approvals

## How to Run

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
```

Process the sample drafts and write `outputs/routing_results.json`:

```bash
# against the mock stock API (terminal 1, then terminal 2)
python data/mock_stock_api.py
PYTHONPATH=src python -m ridgeline.cli

# or without the server, reading stock from the fixture
PYTHONPATH=src python -m ridgeline.cli --offline
```

Run the tests:

```bash
PYTHONPATH=src python -m pytest -q
```

Start the review API:

```bash
PYTHONPATH=src uvicorn ridgeline.api:app --port 8000
curl -H 'X-User-Id: S01' localhost:8000/quotes
curl -X POST -H 'X-User-Id: S01' localhost:8000/quotes/DQ-24102/approve
```

Show what the policy change below would be worth, without editing anything:

```bash
PYTHONPATH=src python -m ridgeline.cli --offline --baseline contract
```

## Approach

**Pricing.** For each line the contract price wins when one is valid today,
otherwise list price. An expired contract falls back to list and flags the line
for a specialist rather than silently repricing. The draft's
`proposed_discount_pct` applies on top. Money is `Decimal` throughout, rounded
once at the end.

**Stock.** One batched call to the hourly API per run, with retry and backoff.
A reading older than 24 hours, zero stock across all warehouses, a part the API
does not know, and a part the API could not be reached for are four distinct
flags, because a specialist resolves each of them differently.

**Routing.** `rules.yaml` holds the tiers, the thresholds, the staleness limits,
the retry policy and the duplicate window. `routing.py` walks the tiers in order
and takes the first whose conditions hold, then resolves the approver by role
and region and falls back to `backup_approver_id` when that person is out.
Thresholds are compared against the effective discount *as reported*, to two
decimals, so the published number always justifies the tier it produced.
DQ-24107 at 15.38% is the case that makes this matter.

**Store.** SQLite holds quote workflow state, approvals and the audit log. That
is the only state this service owns; everything else is a read. At 400 RFQs a
week SQLite is genuinely sufficient; Postgres in production for concurrent
approvers and backups.

**Stubbed, and why.**

| Stubbed | Why | Production |
|---|---|---|
| Editing a quote | The brief allows it, and the reprice path is the same code | An edit writes new line values, reruns `price_quote` and `route`, and appends an audit row with before and after. If the new effective discount crosses a tier, the existing approval is voided and it reroutes |
| Notifications | Not the bottleneck being solved | Push the approval to the approver in Teams or email with the margin impact inline, so the decision does not require opening another system |
| Identity | A header is enough to prove the rule | SSO with the approver table synced from HR, not from a nightly CSV |
| Returning quotes to SAP | SAP writes take months to approve | An approved quote is exported to a file drop or an outbound queue that Ridgeline's SAP team consumes on their own schedule |

**The one decision that matters most.** Policy rule 6 measures the effective
discount against **list** price. Contract customers therefore trip the 15% and
25% thresholds on discounts no rep ever granted. On the ten sample drafts:

- **DQ-24107** proposed 12%, lands at 15.38%, escalates from specialist to a
  regional manager purely because one line prices off contract.
- **DQ-24103** proposed 22%, lands at 26.22%, escalates from regional manager to
  the VP for the same reason.

That is one escalation in six removed and another dropped a tier, out of the 30%
of quotes that currently wait four to six hours. So the service implements the
policy exactly as written, and exposes `pricing.discount_baseline` in
`rules.yaml` so Ridgeline can see the number and decide. Setting it to
`contract` measures only the discretionary discount granted on top of the price
the customer is already entitled to. That is Ridgeline's call to make, not this
service's, but it should be made with the figure in front of them.

## Reliability

**Stock API retries.** Three attempts with 0.5s, 1s, 2s backoff and a 3s
timeout, all from `rules.yaml`. A 404 is a permanent answer and is not retried.
When retries are exhausted the affected lines are flagged
`stock unavailable after retries` and the quote continues to a specialist. It is
never blocked and the stock figure is never guessed.

**Stale data.** Stock readings over 24 hours and a reporting export over 36
hours are flagged. At the fixed processing time the export is 31.5 hours old, so
it is fresh and nothing is flagged for it; tightening the limit in `rules.yaml`
puts the flag on every quote, which is covered by a test.

**Duplicates.** Same `rfq_id` and the same set of lines inside 24 hours is
marked `duplicate` with `duplicate_of` set, and no second approval request is
created. DQ-24110 arrives 1.23 hours after DQ-24102 and is caught.

Preventing double approval under concurrency is stubbed. In production the
status transition is a conditional update guarded by the current status, so two
approvers racing produce one winner and one 409, and the ingest endpoint is
idempotent on `draft_id`.

**Roles.** `X-User-Id` resolves against the approver table. A quote specialist
signs off first on every quote. Only the routed approver can give the second
approval, and a manager in the wrong region gets a 403. Backup chains in the
approver table are circular, so hops are capped at one and the cap is
configurable.

## Production

```mermaid
flowchart LR
    subgraph RID["Ridgeline, on premises"]
        SAP[("SAP\nsystem of record")]
        RDB[("Reporting DB\nnightly 02:00 export")]
        STK["Stock API\nhourly snapshot"]
    end

    SAP -- "nightly export" --> RDB
    SAP -. "no writes, ever" .-x SVC

    subgraph SVC["Quote Approvals service"]
        ING["Ingest\nPOST /quotes"]
        ENG["Pricing + stock + routing\nrules.yaml"]
        ST[("Postgres\nquotes, approvals, audit")]
        API["Review API"]
    end

    EXT["Extraction service\nRFQ to draft quote"] --> ING
    RDB -- "read only" --> ENG
    STK -- "read only, retried" --> ENG
    ING --> ENG --> ST
    ST --> API
    API --> PPL["Specialists, regional managers, VP"]
    PPL -- "approved" --> OUT["Outbound file drop\nconsumed by SAP team"]
```

**Deployment and the SAP boundary.** Two containers behind the internal load
balancer, Postgres managed. The reporting export is pulled on a schedule into a
read replica; the stock API is called per quote. The service holds no SAP
credentials that permit writes, so the constraint is enforced by access, not by
convention. Approved quotes land in an outbound drop that Ridgeline's SAP team
consumes on their own timeline, which keeps the months-long SAP change off the
critical path.

**What to monitor.** Time from draft received to final approval, as a
distribution and not a mean, split by tier. That is the number this project
exists to move, and the baseline is four to six hours on 30% of quotes. Also:
share of quotes escalated beyond a specialist, stock API error and retry rate,
export age at processing time, approvals sitting unactioned over an hour, and
the count of quotes flagged `stock unavailable after retries`.

**Changing rules without a release.** `rules.yaml` is the policy. Move it to a
config service or a database table with a version and an effective date, give
sales operations a form over it, require a second approver on changes, and stamp
the rule version onto every routed quote so an audit can reproduce exactly why a
quote went where it did. The engine already reads the version; it is in
`/health`.

**Two more weeks.** Push approvals into Teams with the margin impact inline so
the decision does not require opening another system, because queueing is the
delay and not the decision. Add the quote edit and reprice path for real. Put
the `discount_baseline` question in front of sales operations with the measured
figure. Add an approver dashboard showing the oldest waiting quote. Replay the
last quarter of real RFQs through the rules to size the change before anyone
commits to it.
