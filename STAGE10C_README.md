# Stage 10C — Investigation and evidence workspace

Requires Stage 10B plus its upload hotfix. No new paid API, package or
cloud service. Existing Ollama and qwen2.5:3b are used only when expressly
requested; deterministic investigation works without Ollama.

Copy the full files (keep their folders):
- orchestration/dashboard.py (replacement)
- orchestration/dashboard.css (replacement)
- orchestration/dashboard_ingestion.py (replacement; previous upload behavior retained)
- orchestration/dashboard_investigations.py (new)
- orchestration/investigation_workspace.py (new)
- tests/test_investigation_workspace.py (new)
- run_dashboard.py (replacement)
- STAGE10C_README.md

No registry configuration, raw report, finance database or portfolio database
is packaged.

## Start

Stop any running dashboard with Ctrl+C. In PowerShell:

    python -m pytest tests/test_investigation_workspace.py -v
    python -m pytest tests/ -v
    python run_dashboard.py --synthetic --month 2026-11 --ingestion --investigations

Expected: 30 new tests, 379 total if prior 349 pass.
Independently 30 new, 30 Stage 10B and 25 Stage 10A tests passed using
unittest. Live Ollama wasn't installed in this test environment; tests use
mock success and offline fallback. Actual browser rendering and Qwen
execution need local verification.

Open http://127.0.0.1:8765/ in a new tab. Use the new **Case workspace**
navigation section. The original Investigations and Evidence pages remain
read-only Stage 9D views. Their displayed evidence requirements and actual
request status do not incorporate Stage 10C receipt records; see the Case
workspace for manual communications and evidence activity.

## Safe manual smoke test

1. Select an active DSP Gamma case (REC-001 or REC-002). Confirm version,
   observed discrepancy, policy findings, hypotheses, evidence IDs, required
   evidence and actions. Do not expect held or closed Alpha cases in this queue.
2. If the selected case is OPEN, choose IN_REVIEW, actor "AdOps Demo",
   notes "Synthetic workspace validation; reviewing source discrepancy",
   check confirmation, and save. If already IN_REVIEW, leave it unchanged
   or explicitly choose an allowed next state. Review transitions use Stage
   9C; they do not constitute a financial approval.
3. Generate a request draft. Copy or read it; no message is sent. Generate
   again and confirm only one identical draft remains. The external-send
   action is for recording an actual external send reference; do not mark
   sent merely to simulate a real email. The isolated tests cover that action.
4. Record synthetic evidence. Type PARTNER_RESPONSE, actor "AdOps Demo",
   reference "SYN-RECEIPT-10C-001", notes "Synthetic workspace test only;
   no actual DSP claim or financial support." Optionally attach a synthetic
   TXT, CSV or PDF (8 MiB limit). Confirm and save. The receipt remains
   RECEIVED_UNVERIFIED. Repeating exactly the same receipt is idempotent.
   Download an attachment if provided; verify the receipt hash and contents.
5. Record an assessment such as NEEDS_MORE_INFORMATION with notes
   "Synthetic receipt is not supporting financial evidence." This does not
   mark evidence verified, remove missing-evidence requirements, or approve
   anything. Confirm that activity is saved across page refresh/restart.
6. Optional AI: ensure Ollama is running with qwen2.5:3b installed. Click
   Generate AI draft and confirm. The job runs in the background, one at a
   time. Refresh using the status link; do not start a second job while it
   runs. It may take several minutes. A saved success is advisory and requires
   human review. If unavailable, policy fallback is saved. If the case/input
   changes while AI executes, results are not saved for the stale case.
7. Stop the dashboard and run:
       python run_finance.py --synthetic --audit
       python run_billing.py --synthetic --action status
   Alpha closed revenue $45,000, residual $0, invoice MATCHED and billing
   RECONCILED. Portfolio totals remain $160,000 SSP and $145,500 DSP if
   unchanged from the demo. Gamma case review state may change by design.

## Design and safety

- The case workspace is separately enabled by --investigations. Same-origin
  policy from Stage 10B hotfix, loopback host, exact Origin and rotating
  process token required for POST; no external access or automatic sends.
- Latest imported version and run ID must match. Reject stale case forms,
  inactive/held cases, stale registry, unavailable/registered financial
  periods, newer unsynced published runs and changed report/evidence hashes.
  Do not run financial, ingestion or storage modification commands while
  submitting workspace actions. Validation across stores is sequential,
  not a cross-database transaction. Cooperative month locks are used.
- Only operational review actions are written to the existing Stage 9C
  case_actions and storage_audit tables. Existing transition rules remain
  unchanged. No write access to the financial ledger or billing state.
- A separate data/database/investigation_workspace.db is lazily created on
  the first saved receipt/draft/AI/etc. Append-only event rows, payload
  fingerprints and attachment SHA-256 checked when read; no application edit
  or delete. Same exact event for a case version is idempotent. Events
  for other versions are historical; identical case-version history can
  persist across unchanged runs or exact-version reappearances; timestamps
  remain visible. Review state is still governed independently by Stage 9C.
  This is not tamper-proof against users with filesystem access.
- Evidence attachment type, size and hash are checked, not factual content or
  malware. PDF signature only; files download as attachments, never rendered
  inline. Do not open untrusted attachments. Download is scoped to the current
  active case version; historical receipts remain recorded. Receipts do not
  automatically merge into Stage 9 evidence sources or change policy gaps.
  Human assessment is relevance triage, not independent financial verification.
- A request draft is deterministic using scoped analytical facts and evidence
  requirements. External-send activity is only a user-recorded assertion
  with reference; no email integration and no proof of delivery. The actor is
  self-reported, not authenticated. Request drafting does not change case state.
- Optional AI uses the already imported synthetic policy context only, not
  new attachments or free-text receipts. The local model is pinned to
  qwen2.5:3b and prior local-host restrictions. Existing validation/hybrid
  agent and policy fallback are reused. AI output is never merged into the
  authoritative result. Background tasks are in-process, not durable jobs;
  if stopped/restarted before saving, run again after checking history.
- Single-user synthetic workspace, no production login, permissions, mail
  integrations or verified financial adjustments. Do not expose publicly.
