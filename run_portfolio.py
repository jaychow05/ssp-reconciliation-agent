"""Stage 9A command line interface. No financial ledger writes."""
import argparse
from pathlib import Path
from orchestration.registry import PartnerRegistry
from orchestration.preflight import preflight, export_preflight
from orchestration.demo import create_demo_reports

BASE_DIR = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description="SSP multi-partner registry and report preflight")
    parser.add_argument("--synthetic", action="store_true")
    parser.add_argument("--action", choices=["validate", "create-demo", "preflight"], default="preflight")
    parser.add_argument("--month", default="2026-11")
    parser.add_argument("--config", type=Path, default=BASE_DIR / "config" / "partners.synthetic.json")
    parser.add_argument("--include-gamma", action="store_true", help="Generate missing Gamma demo DSP report")
    args = parser.parse_args()
    if not args.synthetic:
        parser.error("Stage 9A requires --synthetic")
    try:
        registry = PartnerRegistry.load(args.config)
        if args.action == "validate":
            print(f"Registry validated: {len(registry.partners)} partners")
            for p in registry.partners.values():
                print(f"{p.partner_id} | {p.canonical_partner} | {p.rules.invoice_type} | tolerance {p.rules.tolerance_pct}%")
            return 0
        if args.action == "create-demo":
            for path in create_demo_reports(BASE_DIR, args.include_gamma):
                print(f"Synthetic report available: {path}")
            print("Original Alpha reports and finance database were not changed.")
            return 0
        result = preflight(BASE_DIR, registry, args.month)
        print("\nMULTI-PARTNER PREFLIGHT")
        print("=" * 60)
        print(f"Period: {result['month']}")
        for row in result["partners"]:
            print(f"\n{row['period_id']} | {row['status']}")
            for source, check in row["report_checks"].items():
                if check["status"] == "VALIDATED":
                    print(f"  {source}: {check['records']} rows | USD {check['revenue_usd']} | {check['impressions']} impressions")
                else:
                    print(f"  {source}: {check['status']} | {check['error']}")
        print(f"\nReady: {result['ready']} | Blocked: {result['blocked']} | No job: {result['no_job']} | Disabled: {result['disabled']}")
        print("Financial approvals performed: False")
        print(f"Saved: {export_preflight(BASE_DIR, result)}")
        return 2 if result["blocked"] or result["no_job"] or not result["ready"] else 0
    except (ValueError, TypeError, OSError, ArithmeticError) as exc:
        print(f"Portfolio action blocked: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
