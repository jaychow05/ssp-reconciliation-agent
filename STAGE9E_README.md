# Stage 9E — Failure recovery and incremental reconciliation

Additive module for the Stage 9D project. Complete new files, no replacement
of existing engines, no new Python dependencies.

## Install

Download the ZIP to Downloads. From PowerShell in the existing project root:

```powershell
$zip = "$env:USERPROFILE\Downloads\stage9e_incremental_processing.zip"
$source = "$env:USERPROFILE\Downloads\stage9e_incremental_processing"
Expand-Archive -LiteralPath $zip -DestinationPath $source
Copy-Item "$source\orchestration\incremental.py" -Destination ".\orchestration\"
Copy-Item "$source\tests\test_incremental_processing.py" -Destination ".\tests\"
Copy-Item "$source\run_incremental.py" -Destination .
Copy-Item "$source\STAGE9E_README.md" -Destination .
```

If already extracted, skip Expand-Archive and use the actual source folder.

```powershell
python -m pytest tests/ -v
python run_incremental.py --synthetic --action plan --month 2026-11
python run_incremental.py --synthetic --month 2026-11 --sync
python run_incremental.py --synthetic --action plan --month 2026-11
python run_incremental.py --synthetic --month 2026-11 --sync
python run_incremental.py --synthetic --month 2026-11 --force-partner DSP-GAMMA --sync
python run_reporting.py --synthetic --month 2026-11
```

Expected 294 tests (266 previously reported + 28 new). The 28 new tests
can also run independently with:
`python -m unittest discover -s tests -p test_incremental_processing.py -v`

First run: three calculations, zero reused. Previous Stage 9B runs lack the
new engine fingerprint, so a full validated baseline is intentional.
Second unchanged run: zero calculations, three reused. Forced Gamma run:
one calculation, two reused, assuming no other changes or warnings.
The --force-partner option may repeat. Other changed, failed or incomplete
partners still process normally; force does not skip required recovery.
Use --full to explicitly recompute all eligible partners.

--sync imports the newly published run into Stage 9C; if sync fails,
artifacts remain and run_storage.py --synthetic --action sync --month 2026-11
can retry. Existing full batch CLI still works, but the next incremental run
must establish a new fingerprint baseline if the latest published run was
the old full runner. --action plan creates no output files or financial
actions. Exit 2 means a blocked/failed/no-job period, unavailable finance
or evidence, changed closed baseline or sync failure; outputs may exist.
Check the printed reason.

## Safety and semantics

- Cache only the latest published run, after verification through the
  existing Stage 9C manifest and semantic validator. Corrupt or incompatible
  previous artifacts trigger complete recalculation, not reuse.
- Reuse only successful jobs with identical validated source paths/hashes
  and normalized metadata, registry hash, evidence hashes, read-only
  finance snapshot, Python/pandas/numpy versions and engine source hashes.
  Unavailable evidence/finance or changed closed input prevents reuse.
- The full registry/evidence set is conservatively hashed; a registry or
  evidence-only change may cause all partners to recompute. A shared SSP
  raw report revision causes all partners depending on that file to refresh.
- Every job is preflight-normalized and hashed even on a reuse run. Heavy
  reconciliation/decomposition/clustering/policy calculations are skipped,
  not input checks. This is partner-period incremental processing, not a
  row-difference engine.
- Reused artifacts are independent byte-verified copies, not links. Policy
  drafts and their diagnostics are retained from their previous calculation.
  Every new run has a complete compatible view, so Stage 9C can import it
  and Stage 9D never treats skipped partners as missing.
- A failed job is retried on the next run. Immediate in-run retries (default
  2 attempts, allowed 1–3 via --max-attempts) only for OSError, not deterministic
  validation/business-rule failures. Partial attempt artifacts are removed.
  No synthetic report is deleted to demonstrate failure; use the isolated
  tests for late reports, corrupt artifacts, transient errors and revisions.
- Incremental executions for one month use an OS advisory lock, released
  when the process exits. Do not run the old batch executable concurrently
  with an incremental run; it does not share this lock. Unpublished temp
  folders from a crash are ignored, not blindly deleted.
- All run folders are validated before atomic publication. Hashes protect
  consistency, not against privileged forgery. The latest run is selected
  by its run-ID timestamp; assumes reliable local clock.
- Finance snapshots and inputs are captured sequentially, not a cross-system
  transaction. No automatic financial approval, adjustments, invoice changes,
  external email, or ledger initialization performed. The optional sync
  only writes the separate centralized portfolio store.
- Synthetic CSV/USD only. No background scheduler or real partner ingestion
  is introduced in Stage 9E.

Independent final checks:
`python run_finance.py --synthetic --audit`
`python run_billing.py --synthetic --action status`

Expected recorded closed revenue $45,000, invoice MATCHED and billing
RECONCILED. Expected current source net discrepancy $14,500 and provisional
unregistered gap $7,500 if reports remain unchanged. Existing review status
persists across unchanged runs.
