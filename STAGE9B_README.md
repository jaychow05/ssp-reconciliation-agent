# Stage 9B — Multi-partner reconciliation batch

Install the complete new files in your existing Stage 9A project. No existing
source, report, database or approvals are replaced. No new dependencies.

## Windows PowerShell
Download the ZIP. From the project root, if the ZIP still exists in Downloads:

```powershell
Expand-Archive -Path "$env:USERPROFILE\Downloads\stage9b_batch_orchestration.zip" -DestinationPath "$env:USERPROFILE\Downloads\stage9b_batch_orchestration"
$source = "$env:USERPROFILE\Downloads\stage9b_batch_orchestration"
Copy-Item "$source\orchestration\batch.py" -Destination ".\orchestration\"
Copy-Item "$source\orchestration\financial_view.py" -Destination ".\orchestration\"
Copy-Item "$source\tests\test_batch_orchestration.py" -Destination ".\tests\"
Copy-Item "$source\run_batch.py" -Destination .
Copy-Item "$source\STAGE9B_README.md" -Destination .
```

If you already extracted the archive, omit Expand-Archive and use the actual
extracted directory for $source. Do not overwrite earlier Stage 9B work.

```powershell
python -m pytest tests/ -v
python run_batch.py --synthetic --month 2026-11
```

Expected 216 tests (192 previously reported + 24 new); the new tests can also
run using unittest:
`python -m unittest discover -s tests -p test_batch_orchestration.py -v`.

With last stage's synthetic reports and the existing Stage 8D ledger:
- Alpha: original gap $7,000, historical observations only, recorded closed
  revenue $45,000 and recorded billing RECONCILED; no new case candidates.
- Beta: $3,500 gap at exactly 5%, within tolerance, no anomaly case but
  FINANCE_REVIEW_REQUIRED.
- Gamma: $4,000 gap at 10%, two candidate cases and policy-only drafts assuming
  evidence files are available; no claim or root cause approved.
- Original totals $160,000 SSP, $145,500 DSP, $14,500 net gap. $7,500 net gap
  across analyzed unregistered Beta/Gamma is not approved financial exposure.

Every run has a new directory under data/processed/stage9/runs/2026-11/.
It contains portfolio_summary.json, portfolio_reconciliation.csv,
review_candidates.csv, artifact_manifest.json, and complete staged analytical
artifacts per completed partner. Inspect the printed run path. Run twice to
confirm prior folders remain. Missing/invalid report or engine exception is
isolated to the affected partner. Exit code 2 signals an incomplete run or
a financial/evidence caution; the artifact folder is still published.

Run `python run_finance.py --synthetic --audit` and optionally
`python run_billing.py --synthetic --action status` to independently recheck
the original ledger and invoice. Stage 9B never writes to the finance database.

## Scope
- Uses Stage 9A CSV mappings, normalization, original reconciliation,
  decomposition, clustering and deterministic policy investigation.
- Reads finance and billing tables using an SQLite mode=ro transaction and
  validates closure hash/metadata, original report hashes and recorded invoice
  match fields. This is a recorded-state view, not a re-verification of all
  underlying financial or communication evidence.
- Changed closed input triggers CLOSED_BASELINE_CHANGED for manual review;
  no reopening, new adjustment, or payment. Existing open ledger periods
  are held for manual linking rather than creating duplicate cases.
- Unknown database state is not treated as an empty ledger. New candidates
  only when a configured partner-period is absent in a readable existing
  finance database.
- Report inputs held in memory, partner computations sequential. Captured
  shared file hash disagreement blocks associated jobs.
- Original source totals count completed jobs only. Recorded closed amounts
  count verified closure snapshots for all configured partners for that month,
  including those with blocked analysis. Null partner values mean unknown.
  Unregistered source gaps are provisional, not authoritative finance balances.
- CASE IDs scoped per partner/month, but identity across revisions requires
  run ID. No persistent deduplication/revision workflow yet. Artifact hashes
  support later integrity checks, not a signed or tamper-proof audit record.
- No LLM calls, actual invoices, financial changes or automated email.
  Missing or malformed evidence yields no policy drafts, not invented proof.
- USD synthetic inputs only; no publisher allocation or legal invoice format.
  Existing operational anomaly threshold focuses on revenue; absolute impression
  differences remain visible even when net impressions cancel.
- Stage 9C will add persistent run and case storage plus controlled handoff
  to the financial ledger. Stage 9D will finalize actionable portfolio exposure.
