"""Stage 9C: import, inspect and review centralized analytical records."""
import argparse
import csv
import json
from pathlib import Path
import sqlite3

from orchestration.registry import validate_month
from orchestration.storage import PortfolioStore, RUN_PATTERN, TRANSITIONS

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = BASE_DIR / "data" / "database" / "portfolio_store.db"


def main():
    parser = argparse.ArgumentParser(description="Centralized synthetic reconciliation storage")
    parser.add_argument("--synthetic", action="store_true")
    parser.add_argument("--month", default="2026-11")
    parser.add_argument("--action", choices=["sync", "status", "cases", "history", "audit", "review", "case-history"], default="status")
    parser.add_argument("--all-cases", action="store_true")
    parser.add_argument("--case")
    parser.add_argument("--version")
    parser.add_argument("--state", choices=list(TRANSITIONS))
    parser.add_argument("--actor")
    parser.add_argument("--notes")
    args = parser.parse_args()
    if not args.synthetic:
        parser.error("Stage 9C requires --synthetic")
    if args.action == "case-history" and not args.case:
        parser.error("Case history requires --case")
    if args.action == "review" and not all((args.case, args.version, args.state, args.actor, args.notes)):
        parser.error("Review requires --case, --version, --state, --actor and --notes")
    try:
        month = validate_month(args.month)
        store = PortfolioStore(DB_PATH)
        print("CENTRALIZED RECONCILIATION STORAGE")
        print("=" * 65)
        print(f"Database: {DB_PATH}")
        if args.action == "sync":
            parent = BASE_DIR / "data/processed/stage9/runs" / month
            folders = sorted(p for p in parent.iterdir() if p.is_dir() and RUN_PATTERN.fullmatch(p.name)) if parent.is_dir() else []
            if not folders:
                print("No published batch runs found. Run run_batch.py first.")
                return 2
            counts = {"IMPORTED": 0, "ALREADY_IMPORTED": 0, "REJECTED": 0}
            for folder in folders:
                try:
                    result = "IMPORTED" if store.import_run(folder) else "ALREADY_IMPORTED"
                    print(f"{folder.name} | {result}")
                except (ValueError, TypeError, KeyError, OSError, ArithmeticError, sqlite3.Error, csv.Error) as exc:
                    result = "REJECTED"
                    print(f"{folder.name} | REJECTED | {exc}")
                counts[result] += 1
            print(json.dumps(counts, indent=2))
            return 2 if counts["REJECTED"] else 0
        if args.action == "status":
            result = store.status(month)
            for key, val in result["counts"].items():
                print(f"{key}: {val}")
            print(f"current_review_candidates: {result['current_review_candidates']}")
            for p in result["periods"]:
                print(f"{p['period_id']} | {p['status']} | {p.get('review_state', 'NO_ANALYSIS')} | "
                      f"recorded finance: {p['finance']['status']} | recorded billing: {p['finance']['billing_status']}")
        elif args.action == "cases":
            print(json.dumps(store.get_cases(month, active_only=not args.all_cases), indent=2))
        elif args.action == "case-history":
            print(json.dumps(store.case_history(args.case), indent=2))
        elif args.action == "history":
            print(json.dumps(store.history(month), indent=2))
        elif args.action == "audit":
            print(json.dumps(store.audit(), indent=2))
        elif args.action == "review":
            print(json.dumps(store.record_action(args.case, args.version, args.state, args.actor, args.notes), indent=2))
        print("Financial approvals performed: False")
        return 0
    except (ValueError, TypeError, KeyError, OSError, ArithmeticError, sqlite3.Error, csv.Error) as exc:
        print(f"Storage action blocked: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
