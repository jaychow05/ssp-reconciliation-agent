"""Stage 9E: preview, incremental execution and optional Stage 9C sync."""
import argparse
import json
from pathlib import Path
import sqlite3

from orchestration.registry import PartnerRegistry
from orchestration.incremental import preview_incremental, run_incremental
from orchestration.storage import PortfolioStore
from run_finance import BASE_DIR, DB_PATH as FINANCE_DB
from run_storage import DB_PATH as STORE_DB


def main():
    parser = argparse.ArgumentParser(description="Synthetic incremental reconciliation")
    parser.add_argument("--synthetic", action="store_true")
    parser.add_argument("--month", default="2026-11")
    parser.add_argument("--config", type=Path, default=BASE_DIR / "config/partners.synthetic.json")
    parser.add_argument("--action", choices=["plan","run"], default="run")
    parser.add_argument("--force-partner", action="append", default=[])
    parser.add_argument("--full", action="store_true")
    parser.add_argument("--max-attempts", type=int, choices=[1,2,3], default=2)
    parser.add_argument("--sync", action="store_true", help="Import the newly published run into Stage 9C")
    args = parser.parse_args()
    if not args.synthetic:
        parser.error("Stage 9E requires --synthetic")
    if args.action == "plan" and args.sync:
        parser.error("--sync requires --action run")
    try:
        registry = PartnerRegistry.load(args.config)
        if args.action == "plan":
            report = preview_incremental(BASE_DIR, registry, args.month, FINANCE_DB, args.force_partner, args.full)
            print(json.dumps(report, indent=2))
            return 2 if any(p["action"] in ("BLOCKED","NO_JOB") for p in report["plan"].values()) else 0
        summary, folder = run_incremental(BASE_DIR, registry, args.month, FINANCE_DB,
                                            args.force_partner, args.full, args.max_attempts)
        print("INCREMENTAL RECONCILIATION")
        print("="*65)
        print(f"Run: {summary['run_id']} | Month: {summary['month']}")
        print(f"Cache: {summary['incremental']['cache_status']}")
        for row in summary["partners"]:
            print(f"{row['period_id']} | {row['status']} | {row['processing_mode']} | {row['processing_reason']} | attempts: {row['attempt_count']}")
            if row["status"] == "FAILED":
                print(f"  Error: {row['error']}")
        print(json.dumps(summary["incremental"]["execution_counts"], indent=2))
        print(f"Calculation attempts: {summary['incremental']['total_calculation_attempts']}")
        print(f"Original net discrepancy USD: {summary['original_net_gap_usd']}")
        print(f"Recorded closed revenue USD: {summary['recorded_closed_revenue_usd']}")
        print(f"Published artifacts: {folder}")
        if args.sync:
            try:
                imported = PortfolioStore(STORE_DB).import_run(folder)
                print("Centralized store:", "IMPORTED" if imported else "ALREADY_IMPORTED")
            except (OSError, ValueError, TypeError, KeyError, ArithmeticError, sqlite3.Error) as exc:
                print(f"Centralized sync failed; artifacts preserved. Retry run_storage.py --synthetic --action sync --month {args.month}")
                print(f"Error: {exc}")
                return 2
        print("Financial approvals performed: False")
        counts = summary["job_counts"]
        caution = any(r["finance"]["status"] == "UNAVAILABLE" or r.get("review_state") == "CLOSED_BASELINE_CHANGED"
                      or r.get("investigation_status") == "EVIDENCE_UNAVAILABLE" for r in summary["partners"])
        return 2 if counts["BLOCKED"] or counts["FAILED"] or counts["NO_JOB"] or not counts["COMPLETED"] or caution else 0
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, sqlite3.Error) as exc:
        print(f"Incremental run blocked: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
