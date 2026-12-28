# Stage 10A — Read-only reconciliation dashboard

Requires the existing Stage 9A–9E project and the Python environment that
already runs its reconciliation tests. No new packages, API keys, Ollama
calls, internet, cloud account or separate frontend build are needed.

Copy these complete files into the existing project, preserving folders:

- orchestration/dashboard.py
- orchestration/dashboard.css
- tests/test_dashboard.py
- run_dashboard.py
- STAGE10A_README.md

Do not replace existing engines or databases.

## Run locally (PowerShell)

    python -m pytest tests/test_dashboard.py -v
    python -m pytest tests/ -v
    python run_dashboard.py --synthetic --month 2026-11

Expected: 25 new tests, 319 cumulative if all previously confirmed 294 pass.
The new tests were also independently executed with unittest discovery.
Open http://127.0.0.1:8765/ in the browser while the terminal process runs.
Ctrl+C stops the dashboard. If port 8765 is occupied, use
`python run_dashboard.py --synthetic --month 2026-11 --port 8766` and open
http://127.0.0.1:8766/.

## Views

Overview: full portfolio KPI totals; signed net raw gaps, absolute gap bars,
priorities and partner action queue. Filters change partner rows/chart and
case/evidence selections, but not full portfolio KPIs or run history.
Partners: raw SSP/DSP revenue, net and absolute row revenue gaps, impression
gap, finance/billing position, approved and pending adjustments, analysis
run ID, and closed-baseline status.
Investigations: active Stage 9D case queue. Click a case to inspect its
current version, draft evidence requirements, recorded review actions and
observation history. Held/historical cases aren't shown as active.
Evidence: draft requirements, case state and actual request status; no emails
are sent.
Run history: imported run IDs, timestamps, manifest hashes and published runs
awaiting import.

## Expected November demo

- SSP reported $160,000; DSP reported $145,500.
- Original net discrepancy $14,500 (not an outstanding amount).
- Recorded final closed revenue $45,000; Alpha invoice MATCHED, billing
  RECONCILED, recorded residual $0, approved deduction $5,000 and approved
  correction $2,000.
- Provisional unregistered gap $7,500 (not approved or final).
- Gamma P1, two active cases; Beta P2; Alpha no current action.
- The current case state and history reflect what is in your local store.

## Refresh and safety

Reads Stage 9D output directly via its read-only SQLite query path on each GET;
does not generate new reporting files, change analytical case states, call an
LLM, change invoices or approve adjustments. No browser writes or external
assets. Local loopback only, strict host validation, escaped HTML and no-store
headers; no general directory or database-file routes. This is a single-user
local tool without authentication or role-based access. Do not expose this
server to other devices or proxy it publicly. Only synthetic USD data supported.

Data is read from the latest imported analytical runs plus the current readable
ledger. The server does **not** detect edits to raw reports directly, rehash
source files, or execute incremental processing; run Stage 9E with --sync
then refresh the page. A published but unimported run causes a warning. Unknown
or excluded financial amounts are not zero; partial coverage and P0 blockers
are prominently flagged. Ledger and store snapshots, run history and individual
case history are sequential reads, not one cross-database transaction; refresh
after background commands complete. Do not use the dashboard as a financial
approval authority. No public deployment, login or write workflows at this stage.

If a database is missing, don't initialize a replacement to make the UI work.
Verify the existing Stage 8 and 9 setup. To import published analytics:
`python run_storage.py --synthetic --action sync --month 2026-11`.
Check the console for details if the dashboard reports unavailable data.

After stopping the dashboard, verify:
    python run_finance.py --synthetic --audit
    python run_billing.py --synthetic --action status

The existing $45,000 closure should remain unchanged.
