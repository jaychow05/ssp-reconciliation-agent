# Stage 9C — Centralized reconciliation storage

Complete additive files for the existing Stage 9B project. The financial
ledger and billing tables are not modified. A separate portfolio_store.db
stores analytical run history and review activity.

## Install

Download the ZIP. From PowerShell in the project root:

```powershell
$zip = "$env:USERPROFILE\Downloads\stage9c_centralized_storage.zip"
$source = "$env:USERPROFILE\Downloads\stage9c_centralized_storage"
Expand-Archive -LiteralPath $zip -DestinationPath $source
Copy-Item "$source\orchestration\storage.py" -Destination ".\orchestration\"
Copy-Item "$source\tests\test_portfolio_storage.py" -Destination ".\tests\"
Copy-Item "$source\run_storage.py" -Destination .
Copy-Item "$source\STAGE9C_README.md" -Destination .
```

If already extracted, omit Expand-Archive; confirm $source is the exact
extracted directory. Files are copied individually to avoid directory
conflicts. No existing project files should be replaced.

```powershell
python -m pytest tests/ -v
python run_storage.py --synthetic --action sync --month 2026-11
python run_storage.py --synthetic --action status --month 2026-11
python run_storage.py --synthetic --action cases --month 2026-11
python run_storage.py --synthetic --action history --month 2026-11
```

Expected 242 tests (216 previously reported + 26 new). Stage 9C tests
also run independently:
`python -m unittest discover -s tests -p test_portfolio_storage.py -v`.

The sync command scans published Stage 9B run folders for the selected
month. Existing files must remain present and unchanged. Each valid run is
imported atomically after manifest and semantic checks. Repeating sync
reports ALREADY_IMPORTED; no duplicate run, versions, observations, or audit
event. A rejected run is not copied into the store and other runs continue.
Exit code 2 means at least one rejected run or no published runs.

With two identical successful Stage 9B runs and original Stage 8D state:
- runs: 2
- periods: 3
- report_versions: 6 (one per partner-period-source, even when a shared file
  holds two partners)
- case_entities: 4 (two historical Alpha observations, two Gamma candidates)
- case_versions: 4 (assuming unchanged source/config/evidence)
- case_observations: 8 (4 per run)
- current_review_candidates: 2

Counts depend on actual run history and report/evidence changes. Alpha
historical observations are not new financial cases. Beta has no anomaly
case but its $3,500 discrepancy remains in its period observation.

## Review workflow

```powershell
python run_storage.py --synthetic --action cases --month 2026-11
```

Copy a candidate's full case_key and version_sha256, then use:

```powershell
python run_storage.py --synthetic --action review --case "<case_key>" --version "<version_sha256>" --state IN_REVIEW --actor "demo_adops" --notes "Started synthetic discrepancy review"
python run_storage.py --synthetic --action case-history --case "<case_key>"
```

Replace placeholders; do not paste them unchanged. Allowed transitions:
OPEN -> IN_REVIEW;
IN_REVIEW -> EVIDENCE_REQUESTED or FINANCE_REVIEW_REQUESTED;
either requested state -> IN_REVIEW.
These are manually recorded workflow states only. No email is delivered,
financial adjustment created, or finance approval performed.

Run `python run_storage.py --synthetic --action cases --all-cases --month 2026-11`
for historical/held/missing observations and
`python run_storage.py --synthetic --action audit` for the storage audit.

## Safety and limits

- Latest = greatest published run ID timestamp for a period, not import time.
  Imported older runs cannot supersede newer ones. This assumes accurate
  run clocks and preserves the last known period if no later run includes it.
- Stable analytical case identity is a fingerprint of partner-period, date
  range, formats and direction. Same-scope changes create versions; split,
  merged or differently scoped cases get new identities and require human
  linking rather than assuming equivalence.
- Version includes overall config/evidence hashes and partner report hashes.
  Thus even an unrelated shared-file/evidence change may conservatively reset
  review. Changed cases, missing/held latest observations and reappearances
  do not automatically inherit past review state.
- Source bytes remain in original files; the database retains report hashes
  and observed values, case payloads and policy drafts, run manifests and
  audit events. It does not duplicate every CSV row.
- A locally rehashed forged artifact is not cryptographically authenticated.
  Manifest and consistency checks protect accidental corruption, not
  malicious control of all files. Database append-only triggers protect
  ordinary updates/deletes, not a privileged database administrator.
- Financial and billing states are recorded snapshots from Stage 9B,
  not live status. Run a new batch then sync to refresh. No automatic
  reopening, adjustment, closure, tax invoice, or payment.
- Financial amounts remain exact decimal strings, not binary floats.
  Report versions are scoped by period and source; shared file bytes do not
  imply the same partner data.
- No real data, user authentication, direct communication or ledger handoff.
  FINANCE_REVIEW_REQUESTED is a queue marker, not a financial decision.

Independent check:
`python run_finance.py --synthetic --audit`
`python run_billing.py --synthetic --action status`

Stage 9D will turn current period snapshots and case priorities into an
actionable portfolio report.
