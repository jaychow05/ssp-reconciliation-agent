# Stage 9A — Partner registry and report preflight

An additive update for the SSP reconciliation project. It contains complete
new files only; none of the existing Stage 1–8D source, evidence, or financial
database is replaced.

## Install (Windows PowerShell)
1. Download the ZIP to the Windows Downloads folder.
2. Open the project root in VS Code.
3. Extract the ZIP into the project root (do not extract into an extra nested directory):

   `Expand-Archive -Path "$env:USERPROFILE\Downloads\stage9a_partner_registry.zip" -DestinationPath .`

   Do not use -Force if you already have Stage 9 files; review any conflict first.

4. In your existing virtual environment run:
   `python -m pytest tests/ -v`
   
   Expected total: 192 (166 previously reported passing + 26 new). The new tests
   also run without pytest via:
   `python -m unittest discover -s tests -p test_partner_registry.py -v`

## Validate and run the synthetic preflight

```powershell
python run_portfolio.py --synthetic --action validate
python run_portfolio.py --synthetic --action create-demo
python run_portfolio.py --synthetic --action preflight --month 2026-11
```

If the original Alpha reports are in data/raw and inputs match the registry,
the initial result is Alpha READY, Beta READY, Gamma BLOCKED (missing DSP
report deliberately). Exit code 2 indicates a blocked/incomplete portfolio;
the result is still saved. A previously generated Gamma DSP report will make
Gamma READY already. Do not delete real inputs to recreate the demo.

Add the missing Gamma input and rerun:

```powershell
python run_portfolio.py --synthetic --action create-demo --include-gamma
python run_portfolio.py --synthetic --action preflight --month 2026-11
```

Expected all three ready when their report files are available and valid.
Output: data/processed/stage9/preflight_2026-11.json

Check the previous financial closure separately:
`python run_finance.py --synthetic --audit`

## Scope and constraints

- New CSV sources must declare exact columns, aliases, date format, delivery
  channel, file scope, and an explicit per-month path. File scope PORTFOLIO
  permits a shared report and isolates records by registered source alias;
  unknown aliases are blocked rather than silently ignored.
- Supported data is synthetic UTF-8 CSV and USD. Dates are explicit formats;
  use display, video or native (or declared synonyms). No email/dashboard
  fetching, currency conversion or automatic reconciliation here.
- Contract references and financial rules are configuration metadata, not
  verified contracts or authorizations. No approval, ledger or invoice writes.
- The Alpha identifier matches the existing DSP-ALPHA-2026-11 period. The
  scoped_case_id helper provides a namespace for future cases; it does not
  migrate existing REC-001/REC-002 or define identity across changed reports.
- Beta/Gamma demo amounts are artificial: SSP 70,000/40,000; DSP 66,500/36,000.
  These are source totals, not reconciled or financially approved revenue.
- A READY result means both files passed validation. It does not establish
  full day coverage, valid contract, reconciled revenue, or financial closure.
- Preflight outputs are replaceable derived summaries. The runner to execute
  actual reconciliation and versioned artifacts belongs to Stage 9B.

## Files

- config/partners.synthetic.json
- orchestration/__init__.py
- orchestration/registry.py
- orchestration/preflight.py
- orchestration/demo.py
- run_portfolio.py
- tests/test_partner_registry.py

The ZIP includes these files and this README, without the previous source or data.
