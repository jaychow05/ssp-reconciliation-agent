# Stage 10B — Partner registry and controlled report intake

Requires the completed Stage 10A project. Replace only the three Stage 10A
dashboard files and add the three new source/test files plus this README.
No registry JSON, existing report or database is included in this package.
No new dependencies or paid services.

## Installation

Copy these complete files into the existing project:
- orchestration/dashboard.py (replacement)
- orchestration/dashboard.css (replacement)
- run_dashboard.py (replacement)
- orchestration/ingestion.py (new)
- orchestration/dashboard_ingestion.py (new)
- tests/test_ingestion_workspace.py (new)
- STAGE10B_README.md

Stop the dashboard first. In PowerShell:

    python -m pytest tests/test_ingestion_workspace.py -v
    python -m pytest tests/ -v
    python run_dashboard.py --synthetic --month 2026-11 --ingestion

Expected: 30 new tests; 349 cumulative (if all prior 319 still pass).
Independently 30 new and 25 existing dashboard tests passed using unittest.
Without --ingestion the app remains read-only. Open http://127.0.0.1:8765/
in your own browser. New navigation: Partner registry and Report intake.

## Safe manual validation — keep November inputs unchanged

On Partner registry check Alpha, Beta, Gamma, the contract-specific rules,
5% tolerance, source alias mappings, configured files and file scope.
On Report intake select November 2026, DSP-GAMMA, DSP. Upload the existing
`data/synthetic/stage9/DSP_gamma_2026-11.csv` (not a revised file).
Expected validated revenue $36,000, 2 records, status
IDENTICAL_CURRENT_AT_UPLOAD. Upload the same file again; it should reuse the
same validation receipt with no duplicate revision. The report is already
current so the UI offers no activation button.

Try the same file with DSP-BETA/DSP; it should be rejected because the
configured schema and identity differ. No invalid upload is saved. Uploading
an Alpha file for staging is allowed, but activation of changed inputs for
Alpha is blocked. The original ledger remains authoritative.

The existing 30 isolated tests additionally exercise changed DSP reports,
shared reports, missing reports, new partners, HTTP form submissions, stale
uploads, tampering and Stage 9E reprocessing. In a fixture, changing just one
Gamma $18,000 line to $17,000 produces Gamma DSP $35,000, portfolio DSP
$144,500, and Alpha closed $45,000.

## Optional deliberately change the synthetic portfolio

Do NOT activate changes just to prove the safe smoke test. If you explicitly
want to change the synthetic Gamma numbers, upload a revised copy and inspect
its validation totals. Confirm input revision and activate. Activation switches
the registry's configured path to the archived revision and retains the old file.
Then stop the dashboard and run:

    python run_incremental.py --synthetic --action run --month 2026-11 --sync

Restart dashboard and view updated analysis. A registry change conservatively
invalidates the existing global fingerprint, so all eligible partners may
recompute. Gamma analytical case versions or review statuses may change.
If restoring original numbers, upload the preserved original report again,
activate it, and rerun with --sync. The path will point to a new immutable
revision of the original bytes, not back to the old path.

## Partner registration

Select a mapping template, explicitly enter a new ID, name, first month,
separate SSP and DSP aliases, contract reference, tolerance, billing basis,
invoice type and IVT liability, then confirm registration. This creates a
single-partner file scope on both sources, with manual delivery. The newly
registered period will be blocked until both reports are staged and activated.
Activate each report before staging the next one: a configuration change
invalidates unactivated uploads created against the previous registry hash.
New partner and report revisions never create ledger rows or financial approvals.
Do not register a dummy partner in your main November dataset unless you
intend to change that portfolio. Custom mapping editing, changing existing
contracts, disabling/deleting partners, and extending existing partners to
new months are not implemented in Stage 10B.

## Design and safety

- Only UTF-8/UTF-8-BOM CSV, up to 8 MiB, synthetic USD. No XLSX, IVT,
  invoices, publisher-level report ingestion or external email/API ingestion.
- Use the existing Stage 9A preflight and Stage 2 normalization in an isolated
  temporary directory. Exact shared dependency coverage required. No invalid
  upload is retained; validation failure is shown in the browser.
- Uploads are versioned by registry hash, scope, prior source hash and content
  hash. Original CSV bytes remain unchanged; revisions under
  data/synthetic/ingestion/uploads/<upload-id>/report.csv are append-only in
  this app. Receipt and content hash are checked at activation; activation
  validates again. Do not edit archived report or registry files manually.
- All affected periods must be NOT_REGISTERED in a readable finance ledger
  before any report activation. Both open and closed ledger periods are
  blocked; a missing or invalid ledger blocks changes. Every shared report
  dependent partner must be eligible.
- Registry updates preserve before/after snapshots and an intent plus a commit
  receipt under data/synthetic/ingestion/registry_events/<event-id>. The
  registry's atomic file replacement is the activation point. An interrupted
  intent without a receipt is flagged; inspect actual registry and history
  before retrying. No automatic rollback. The audit is not tamper-proof against
  someone with local filesystem access.
- Advisory ingestion and month-level locks protect cooperating jobs, not
  external editors, old full batch or financial scripts. Do not run other
  reconciliation/finance/configuration commands or activate other months
  concurrently. Read/validation and finance check are sequential, not a
  single transaction across databases and files.
- Only exact localhost origins, per-process form token, request limits,
  explicit confirmation, and escaped HTML. No external assets/service.
  Single-user local development workspace, not authenticated production
  server; do not expose it publicly or proxy it to other users.
- Dashboard has no write path to the finance or portfolio databases.
  Stage 9E and --sync remain a separate explicit command.
- If portal output is stale after activation/registration, rerun Stage 9E
  with --sync. A successful upload does not itself reconcile revenue.

Final checks (stop the dashboard first):

    python run_finance.py --synthetic --audit
    python run_billing.py --synthetic --action status

Original closed Alpha revenue $45,000, residual $0, invoice matched, billing
reconciled. No adjustment or closure ever changes from this module.
