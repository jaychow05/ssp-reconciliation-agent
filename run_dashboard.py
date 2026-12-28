"""Start Stage 10A on loopback only; no new dependencies."""
import argparse
from pathlib import Path

from orchestration.dashboard import DashboardSource, create_server
from orchestration.registry import validate_month
from run_finance import BASE_DIR, DB_PATH as FINANCE_DB
from run_storage import DB_PATH as PORTFOLIO_DB


def main():
    parser = argparse.ArgumentParser(description="Local read-only synthetic reconciliation dashboard")
    parser.add_argument("--synthetic", action="store_true")
    parser.add_argument("--month", default="2026-11")
    parser.add_argument("--ingestion", action="store_true", help="Enable synthetic report staging and registry changes")
    parser.add_argument("--investigations", action="store_true", help="Enable case review, synthetic evidence intake and optional local AI")
    parser.add_argument("--finance", action="store_true", help="Enable synthetic Finance workflow")
    parser.add_argument("--complete", action="store_true", help="Enable all synthetic workspaces")
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if args.complete:
        args.ingestion = args.investigations = args.finance = True
    if not args.synthetic:
        parser.error("Stage 10A requires --synthetic")
    try:
        validate_month(args.month)
        if not 1 <= args.port <= 65535:
            raise ValueError("Port must be 1–65535")
        source = DashboardSource(BASE_DIR, BASE_DIR/"config/partners.synthetic.json", PORTFOLIO_DB, FINANCE_DB)
        with create_server(source,args.month,args.port,args.ingestion,args.investigations,args.finance) as server:
            print("SSP RECONCILIATION DASHBOARD — "+("COMPLETE WORKSPACE" if args.complete else "FINANCE AND BILLING WORKSPACE" if args.finance else "INVESTIGATION WORKSPACE" if args.investigations else "CONTROLLED INTAKE" if args.ingestion else "READ ONLY"),flush=True)
            print(f"Open http://127.0.0.1:{args.port}/ in your browser",flush=True)
            print("Synthetic data only. Press Ctrl+C to stop.",flush=True)
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                print("\nDashboard stopped.",flush=True)
        return 0
    except (ValueError,OSError) as exc:
        print(f"Dashboard could not start: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
