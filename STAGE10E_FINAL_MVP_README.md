# Reconcile — Stage 10E / local synthetic MVP

This release finishes the core synthetic workflow: report intake, reconciliation,
investigation, scoped financial approval/closure, deduction notice drafting and
confirmation, invoice reconciliation, and one partner-level month-end CSV export.
No paid APIs or dependencies are added.

## Install on top of working Stage 10D (399 tests)
Stop the local dashboard (Ctrl+C), back up the project including data, and copy
the complete Python files in their respective folders. This update does not
replace any financial DB, portfolio DB, registry, or original report.
Files:
- orchestration/billing_workspace.py (new)
- orchestration/dashboard_billing.py (new)
- orchestration/dashboard.py (replacement)
- run_dashboard.py (replacement)
- tests/test_billing_workspace.py (new)
- this README

Run:
    python -m pytest tests/test_billing_workspace.py -v
    python -m pytest tests/ -v

Expected 23 new tests and 422 cumulative tests if the prior 399 are unchanged.
23 new tests passed via unittest here; dashboard (25), finance workspace (20),
ingestion (30), investigation (30), portfolio reporting (24) regression tests
also passed. Full pytest suite and native Windows browser have not been run
here. Tests use temporary SQLite files and do not change the main ledger.

Launch the complete dashboard with one command:
    python run_dashboard.py --synthetic --month 2026-11 --complete
Open http://127.0.0.1:8765/ and click Billing workspace.
--complete enables intake, investigations, finance, and billing. The existing
--finance flag also enables billing. Default remains read-only.

## Safest acceptance check
Select Alpha (original historical synthetic closure). Expected: $45,000 closed
and billing reconciled if prior Stage 8D billing events remain intact. There
should be no billing mutation controls. Select Beta/Gamma if unclosed: blocked.
Click Download month-end reconciliation CSV. Every partner appears on a separate
row, and unregistered ledger/closed amounts are blank (not zero). Financial
status and billing status are distinct. Original figures are from the latest
imported analysis; closed values remain the immutable ledger figures.

To test the FULL workflow without changing your working ledger:
    python -m pytest tests/test_billing_workspace.py -k full_mvp -v
This fixture registers Gamma, verifies each of two $2,000 revised-report
corrections, approves them, closes at $40,000, records explicit synthetic
self-billing terms, detects a $39,000 invoice as a $1,000 shortage, then matches a
corrected $40,000 invoice. It checks Alpha remains unchanged and portfolio
billing updates. Separate tests cover the legacy IVT notice and invoice sequence.

## Optional manual demonstration (only in an isolated synthetic project copy)
Follow Stage 10D instructions with the original Gamma demonstration reports.
After the two corrections have been verified, approved and closed, open Billing.
Record the invoice type based on the synthetic contract decision (Gamma registry
is CONTRACT_SPECIFIC, so the system cannot infer issuer). Review the actual
contract reference displayed. For a simulated DSP self-billing scenario choose
SELF_BILLING; issuer dsp gamma, recipient SSP. Use synthetic invoice references
and actual entered amounts for the demonstration. Mismatch leaves billing open,
a matched invoice closes billing. No approved deductions in this Gamma scenario:
notice NOT_REQUIRED. For a closed legacy period with an approved deduction,
generate notice, review it and explicitly confirm SIMULATED_SENT with a reference
before invoice reconciliation. Never falsely confirm send or create demo evidence
for a real partner. Alpha is already billed and must not be reprocessed.

The structured JSON upload schema uses exact keys:
{
  "is_synthetic": true,
  "period_id": "DSP-GAMMA-2026-11",
  "partner": "dsp gamma",
  "month": "2026-11",
  "currency": "USD",
  "invoice_type": "SELF_BILLING",
  "issuer": "dsp gamma",
  "recipient": "SSP",
  "invoice_reference": "SYNTHETIC-DEMO-001",
  "net_media_revenue_usd": "40000.00"
}
Illustrative only; not genuine partner invoice. Manual entry is available instead.
The expected amount is not automatically inserted into actual invoice fields.

## Normal monthly operation
1. Register partner rules / configure report mappings and upload validated CSVs.
2. Activate reports only where allowed. Stop dashboard and run:
   python run_incremental.py --synthetic --action run --month 2026-11 --sync
3. Launch --complete again. Review case workspace, request evidence, optional
   Ollama/policy fallback. No automatic approval or actual email.
4. Finance: register only eligible positive fully covered scoped cases, propose
   corrected report, verify, approve, close using named humans.
5. Billing: closed periods only, explicit contract terms for scoped closures,
   deduction communication if required, compare invoice type, issuer, recipient,
   amount. Resolve mismatches with revised invoice. No payment tracking.
6. Export month-end reconciliation CSV; verify every open partner remains open.
   Use run_reporting.py --synthetic --month 2026-11 for additional reports.
7. Backup project and all data/evidence/verification artifacts together.

## Boundaries / production readiness
- Synthetic-only local MVP, not a production accounting platform. Names are
  reviewer labels, not authenticated roles. No external sends, mailbox or
  dashboard/API ingestion, PDF OCR, invoice issuance, payment processing or ERP.
- Stage 10D scoped closure supports full positive DSP corrections only. New
  case-specific IVT deductions, partial/negative adjustments and within-tolerance
  residual/no-case closures still require additional policies and independent
  evidence. Beta's within-tolerance $3,500 gap is NOT silently written off.
- Existing Stage 8D deduction workflow is retained, including verified historic
  Alpha deductions. Legacy contracts still require original approved hash.
- Scoped billing terms are explicit human attestations, immutable and bound to
  frozen closure/baseline; not proof of authentic legal terms. Registry hash must
  match registration when recording terms; no repair/reopening workflow.
- Billing events use Stage 8D append-only schema. A finalized match is read-only.
  Local cooperating month lock and stale-form checks prevent overlapping workspace
  actions. Do not run other write commands directly while dashboard is operating.
  DB and artifact filesystem are not a single transaction; a failed action can
  leave unreferenced proof files. No financial closure edits are performed.
- Input invoices are manual transcription or structured synthetic JSON (1 MiB
  maximum), not automatic PDF extraction. Identity mismatches are rejected, price
  and billing-rule mismatches recorded. Only USD net media revenue is compared.
- A real pilot still needs actual anonymized partner reports, contracts, invoice
  documents and verified adjustments, time-savings measurement and human review.
