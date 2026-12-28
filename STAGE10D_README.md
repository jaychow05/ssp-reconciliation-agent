# Stage 10D — Finance approval and month-end closure workspace

## Scope
Synthetic-only, opt-in, local Finance workspace. No new dependencies, API costs,
external calls, or Ollama required. Existing financial ledger, immutable audit,
approval and closure engine remain authoritative. Stage 10D adds scoped registration
and evidence-driven, full positive DSP revenue corrections. It does not enable
new IVT deductions, partial/negative adjustments, tolerance write-offs, no-case
closure or new invoice processing. The historical Alpha closure is read-only.

## Install
Copy the complete Python files into their respective folders in the existing project.
Do not replace or copy any database or report inputs. The zip contains:
- orchestration/finance_workspace.py (new)
- orchestration/dashboard_finance.py (new)
- orchestration/dashboard.py (replacement)
- orchestration/dashboard_ingestion.py (replacement)
- orchestration/dashboard_investigations.py (replacement)
- run_dashboard.py (replacement)
- tests/test_finance_workspace.py (new)
- this README
- stage10d_examples/ (optional synthetic examples, NOT actual evidence)

Stop dashboard before copying. Back up current source files and the full project
including data before any intentional ledger write. Do not overwrite an active
SQLite database. Run tests:
    python -m pytest tests/test_finance_workspace.py -v
    python -m pytest tests/ -v

Expected: 20 new tests; 399 cumulative if the prior 379 tests are unchanged.
The new tests were executed with unittest in an isolated Linux environment, plus
25 dashboard, 30 intake and 30 investigation tests. All 105 passed. The full
pytest suite and Windows browser were not run here.

Start:
    python run_dashboard.py --synthetic --month 2026-11 --ingestion --investigations --finance

Open http://127.0.0.1:8765/ and click Finance workspace. Select Alpha:
closed at $45,000 in the original synthetic dataset, no mutation forms.
Select Beta: within tolerance does not mean financially settled, no case
registration. Select Gamma: original $40,000 SSP and $36,000 DSP (if your
active reports still match the original Stage 9 synthetic fixture).

## Safest functional test
The end-to-end test test_full_closure uses temporary databases: registers Gamma,
proposes two $2,000 corrections, verifies and approves each, then closes Gamma at
$40,000 and compares all Alpha financial state and audit rows with their original
values. test_receipt_bridge uses a Stage 10C evidence receipt. No main database
changes are required to test Stage 10D.

## Optional manual synthetic workflow
Only perform on an isolated project copy, or if intentionally changing synthetic
Gamma's ledger. Registration and closure are immutable. If your current Gamma
report differs from the original fixture, do not use these sample revised CSVs.

1. For Gamma's Display and Video cases, go to Case workspace, move both cases to
   IN_REVIEW and FINANCE_REVIEW_REQUESTED. Optionally receive matching
   REVISED_REPORT CSVs using the synthetic examples from this zip, marked as
   simulated partner evidence, with reference and notes. Evidence must match
   the case version and run frozen during registration.
2. Finance workspace: select Gamma. Register immutable baseline with an actor
   and registration notes. This copies exact analytical gap and case scope into
   the existing financial ledger in one transaction, with provenance. It does
   not approve money. The analytical investigation queue may now hide registered
   cases; use Finance instead.
3. For each financial case, choose a matching receipt OR upload its full
   case-specific revised DSP CSV with a correction claim reference, name and
   notes. The amount is fixed to the full original case gap. Propose only.
4. Verify as a different named reviewer. The entire normalized DSP revision
   must match the SSP on scoped rows and preserve every outside row.
5. Approve with a third named reviewer, explicit contract review and decision
   notes. Approval rechecks the stored deterministic report and source hashes.
6. Close with a named Finance reviewer and explicit notes after all cases are
   approved. The existing closure service rechecks all approvals, source
   evidence, pending adjustments and balances. Expected Gamma final $40,000,
   remaining $0; Alpha remains $45,000. No invoices are generated or sent.
7. Stop the dashboard. If you intentionally changed the ledger, synchronize
   fresh analytical observations with:
       python run_incremental.py --synthetic --action run --month 2026-11 --sync
   Start the dashboard again to see updated portfolio state.
   This does not rewrite original reports or closure snapshots.

## Safeguards and limitations
- Explicit --finance flag, local loopback only, existing exact Origin and CSRF
  checks; writes are guarded by the cooperating Stage 9 month lock and
  ledger-state fingerprint. Review names are not authenticated user accounts.
- No other process should write the ledger or edit registry/report files while
  running the workspace. SQLite transactions protect ledger transitions, not
  an atomic transaction spanning the filesystem and portfolio database.
- Registration requires an imported current analysis, positive case gaps,
  no missing rows, no offsetting negative row changes and full discrepancy
  coverage. The registry hash is frozen conservatively; registry edits while
  a newly registered period is open block actions. No repair/migration flow
  for such periods is included in this increment.
- The correction CSV is preserved as a separate proof, never activated as
  the original DSP report. Claim/CSV and baseline manifest are content-addressed.
  Verification uses the Stage 8 deterministic revised-report comparison.
  A human must confirm the genuine partner claim and contract; file consistency
  alone does not authenticate the sender or establish financial liability.
- Receipt import copies an exact matching archived attachment and its source
  reference into proof storage. It does not change the original receipt status.
- Approval/rejection and closure use the existing ledger. Stage 8 CLI verifier
  is still intended for the original Alpha fixture, not the new scoped proof.
- New artifacts: data/synthetic/finance_workspace/baselines and proofs;
  data/processed/verification; original finance database and audit records.
  A failed action can leave unreferenced immutable artifacts but not an approved
  amount. Keep all referenced artifacts together with the ledger backup.
- No production use until authentication/authorization, contracts, independent
  IVT evidence verification, broader adjustment policies, operational security
  and end-to-end real-world pilot validation are implemented.
