# Stage 9D — Portfolio reporting and prioritization

Additive reporting layer for the Stage 9C project. No existing files are
replaced and no additional Python dependencies are required.

## Install
Download the ZIP into Downloads. In PowerShell from the project root:

```powershell
$zip = "$env:USERPROFILE\Downloads\stage9d_portfolio_reporting.zip"
$source = "$env:USERPROFILE\Downloads\stage9d_portfolio_reporting"
Expand-Archive -LiteralPath $zip -DestinationPath $source
Copy-Item "$source\orchestration\portfolio_reporting.py" -Destination ".\orchestration\"
Copy-Item "$source\tests\test_portfolio_reporting.py" -Destination ".\tests\"
Copy-Item "$source\run_reporting.py" -Destination .
Copy-Item "$source\STAGE9D_README.md" -Destination .
```

If already extracted, skip Expand-Archive and point $source to the actual
extraction directory. Copy only the new individual files.

```powershell
python -m pytest tests/ -v
python run_reporting.py --synthetic --month 2026-11
```

Expected 266 tests (242 previously reported + 24 new). The new tests were
independently executed using unittest and can also be run with:
`python -m unittest discover -s tests -p test_portfolio_reporting.py -v`.

## Expected synthetic numbers
With the existing unchanged Stage 9C database and Stage 8D ledger:
- Original SSP $160,000; original DSP $145,500; original net discrepancy $14,500
  across latest completed stored analyses.
- Alpha: recorded financially closed $45,000, remaining ledger gap zero,
  billing RECONCILED, no current action.
- Beta: $3,500 provisional gap, at 5% tolerance, P2 Finance/AdOps review.
- Gamma: $4,000 provisional gap, P1 investigation, two active candidates.
  Any Stage 9C manual review states are retained.
- Provisional unregistered net gap $7,500; recorded open ledger gap $0
  across zero registered open periods. This is not approved or recoverable
  revenue. Do not add case gap to its parent partner gap.
- Unknown exposure periods 0 when reports and financial state are available.

## Output
Every export has an independent folder under
data/processed/stage9/portfolio_reports/2026-11/.
- portfolio_report.json (full structured data and coverage)
- partner_summary.csv (all partner-periods)
- partner_action_queue.csv (prioritized partners requiring action)
- case_priority_queue.csv (current actionable analytical cases)
- evidence_requirements.csv (one requirement per case; delivery unknown)

CSV files have UTF-8 BOM for Excel, explicit amounts and headers. The JSON
is the canonical exported report. CSV text cells that look like formulas
are escaped. The system generates no email or invoice.

## Priority policy
P0: unavailable/conflicting finance data, stale configuration or analytical
snapshot, missing/invalid/failed analysis, changed closed baseline or open
ledger baseline conflict.
P1: open ledger review, invoice mismatch or billing pending, or investigation
required (including missing records).
P2: source gap within tolerance or impression discrepancy requiring review.
P3: matched original source reports pending Finance review.
NONE: verified recorded closed period with reconciled billing and matching
analysis/configuration.
Within each priority use known absolute discrepancy for sorting, then
period ID. Cases use absolute discrepancy then stable case key.
Exit 2 indicates at least one P0 or no configured/stored periods; report
folder is still written. P1-P3 are normal operational work, not CLI errors.

## Source and coverage rules
- Store and finance databases open SQLite mode=ro; no initialization,
  approvals, adjustments, closures, invoice or review writes.
- Latest period observation by published run ID, not sum of historical runs.
  Registry jobs missing from the store appear explicitly; stale configuration
  is flagged and candidates are held. Previously stored periods absent from
  the current registry remain visible for configuration review.
- Live synthetic finance read reuses Stage 9B closure/billing metadata check;
  for registered periods, approved amounts alone affect recorded balances.
  Pending entries never reduce recorded remaining gap. A closed snapshot
  must agree with approved live ledger amounts and residuals.
- Original totals include completed stored analyses, including historical
  closed periods. Provisional gaps include only current-config completed
  unregistered periods in both the imported view and live finance.
  Open ledger remaining net amounts and absolute case + unallocated residuals
  are separate metrics with different coverage/bases. Not estimates of cash
  recovery, liabilities, or full row-level gross exposure.
- Unknown periods do not contribute fabricated zero values. Where no known
  amount exists in an incomplete scope, total is null. A partial subtotal
  is labeled by coverage.
- Store snapshot and live finance are read independently, not an atomic
  cross-database snapshot. Raw input/evidence is not reread or reverified here.
  Run a fresh batch, sync, then report to incorporate changed source files:
  python run_batch.py --synthetic --month 2026-11
  python run_storage.py --synthetic --action sync --month 2026-11
  python run_reporting.py --synthetic --month 2026-11
- Policy draft gaps are stored analytical requirements, not proof that
  requests were sent or that evidence has been independently verified.
  Missing policy drafts are labeled unavailable, not zero evidence gaps.
- Rules are deterministic operational triage defaults, not contractual
  approval or automatic communication. P0 is a workflow blocker, not a
  quantified financial loss.
