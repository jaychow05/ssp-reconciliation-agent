"""Stage 9D portfolio reporting and prioritization."""
import argparse
from pathlib import Path
import sqlite3

from orchestration.registry import PartnerRegistry
from orchestration.portfolio_reporting import build_portfolio, export_portfolio
from run_finance import BASE_DIR, DB_PATH as FINANCE_DB
from run_storage import DB_PATH as PORTFOLIO_DB


def main():
    parser = argparse.ArgumentParser(description="Read-only synthetic portfolio reports")
    parser.add_argument("--synthetic", action="store_true")
    parser.add_argument("--month", default="2026-11")
    parser.add_argument("--config", type=Path, default=BASE_DIR / "config/partners.synthetic.json")
    args = parser.parse_args()
    if not args.synthetic:
        parser.error("Stage 9D requires --synthetic")
    try:
        registry = PartnerRegistry.load(args.config)
        report = build_portfolio(PORTFOLIO_DB, FINANCE_DB, registry, args.month)
        folder = export_portfolio(BASE_DIR, report)
        print("PORTFOLIO REPORTING & PRIORITIZATION")
        print("=" * 65)
        print(f"Month: {report['month']}")
        print("Amounts are USD; no financial approvals are performed.")
        for key, value in report["totals"].items():
            print(f"{key}: {value}")
        print("\nCOVERAGE")
        for key, value in report["coverage"].items():
            print(f"{key}: {value}")
        print("\nPARTNER ACTION QUEUE")
        for row in report["partners"]:
            print(f"{row['priority']} | {row['period_id']} | {row['finance_status']} | {row['next_action']}")
        print(f"Reports saved: {folder}")
        return 2 if report["priorities"]["P0"] or not report["coverage"]["periods"] else 0
    except (ValueError, KeyError, TypeError, OSError, ArithmeticError, sqlite3.Error) as exc:
        print(f"Reporting blocked: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
