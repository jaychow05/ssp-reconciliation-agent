# Quick reconciliation — two-file upload (local analytical preview)

Install on top of Stage 10E (422 tests). Stop dashboard and copy complete files:
- orchestration/quick_reconciliation.py (new)
- orchestration/dashboard_quick.py (new)
- orchestration/dashboard.py (replacement)
- orchestration/dashboard.css (replacement)
- tests/test_quick_reconciliation.py (new)
- quick_examples/SSP_demo.csv and DSP_demo.csv (optional synthetic examples)
- this README

No paid API, new dependency, registry edits, original file replacement, database
change or Ollama call. Run:
    python -m pytest tests/test_quick_reconciliation.py -v
    python -m pytest tests/ -v
Expected 22 new, 444 cumulative tests if Stage 10E's 422 are unchanged.
22 new tests and 128 integration/regression tests were run here via unittest
(all 150 passed). Full pytest suite and Windows visual/browser review remain
for the user's machine. The actual HTTP test uses a temporary directory with
no registry/databases, submits both files, downloads ZIP and verifies no files
were created. Quick reconciliation uses existing deterministic engines.

Launch:
    python run_dashboard.py --synthetic --month 2026-11 --complete
Open http://127.0.0.1:8765/ and click Quick reconciliation.
The screen is also available with --ingestion. No different startup flag needed.

1. Choose your SSP and DSP CSV files and optionally adjust revenue tolerance.
2. Auto schema recognizes the original Stage 2 SSP/DSP sample headers or
   canonical headers: date,partner,ad_format,impressions,revenue_usd.
3. If different, expand Custom report columns and enter all five exact headers
   for the affected report. Choose date format separately for each source.
   Match normalized partner names (case-insensitive + trimmed). If both reports
   contain exactly one partner with different names and you know both are the
   same entity, explicitly enter a common partner name. It is never inferred.
4. Confirm anonymized comparable USD net/gross basis and click Reconcile reports.
5. Review totals, signed gap SSP minus DSP, percent against SSP, absolute row-level
   gap, impressions, missing rows, volume/pricing/unallocated effects and cases.
6. Download monthly_summary.csv or full reconciliation_reports.zip. ZIP includes
   monthly, daily, ad-format, detailed reconciliation, revenue decomposition,
   investigation cases, and summary.json with input hashes and totals.
   The monthly CSV includes decomposition columns and explicitly blank final
   reconciled revenue with financial status NOT_APPROVED.
7. Preview covers the dates/months in the files, not the dashboard navigation
   month. Full outer join matches normalized date, partner, ad format. Missing
   records are flagged, not treated as verified zero. Any impression difference
   flagged separately; the existing revenue case logic handles revenue anomalies.

Try the two included sample CSVs directly from the extracted folder:
SSP $10,000, DSP $9,000, net gap $1,000 (10%), 100,000 impression difference,
$1,000 volume effect, $0 pricing effect, 1 revenue investigation candidate
at 5% tolerance. All results are analytical, not paid or approved amounts.

Limits and intent:
- UTF-8 comma-separated CSV only; save XLSX as CSV UTF-8 first. Up to 8 MiB and
  25,000 data rows per file. Single date/partner/format key per source.
- Works with daily records; duplicate dimensions must be aggregated by date,
  partner and format before upload. Only Display/banner, Video and Native
  formats recognized by existing normalizer. No currency conversion,
  tax/fee adjustments or automatic schema guessing beyond supported headers.
- Inputs stay in local process memory; result CSV/ZIP cache retains up to four
  results, 96 MiB total, for up to 30 minutes on access. Download before leaving
  or restarting; new results may evict old ones. No persistent quick-run history.
- Financial approval remains separate. Quick cases are not transferred into
  centralized store and cannot approve/close periods. Recommended actions are
  deterministic, not AI-confirmed or verified root causes. For official
  workflow, use existing partner registry/intake, incremental run, case workspace,
  Finance and Billing. The app remains a local synthetic/anonymized MVP.
