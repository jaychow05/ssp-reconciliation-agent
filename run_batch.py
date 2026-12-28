"""Stage 9B: run the complete analytical pipeline for every configured partner."""
import argparse
from pathlib import Path

from orchestration.registry import PartnerRegistry
from orchestration.batch import run_batch
from run_finance import BASE_DIR, DB_PATH


def main():
    parser = argparse.ArgumentParser(description="Multi-partner reconciliation batch (synthetic)")
    parser.add_argument("--synthetic", action="store_true")
    parser.add_argument("--month", default="2026-11")
    parser.add_argument("--config", type=Path, default=BASE_DIR / "config" / "partners.synthetic.json")
    parser.add_argument("--db", type=Path, default=DB_PATH, help="Read-only synthetic financial database")
    args = parser.parse_args()
    if not args.synthetic:
        parser.error("Stage 9B requires --synthetic")
    try:
        registry = PartnerRegistry.load(args.config)
        summary, folder = run_batch(BASE_DIR, registry, args.month, args.db)
        print("\nMULTI-PARTNER RECONCILIATION BATCH")
        print("=" * 64)
        print(f"Month: {summary['month']} | Run: {summary['run_id']}")
        for partner in summary["partners"]:
            print(f"\n{partner['period_id']} | {partner['status']}")
            if partner["status"] == "COMPLETED":
                print(f"  SSP: USD {partner['ssp_revenue_usd']} | DSP: USD {partner['dsp_revenue_usd']}")
                print(f"  Original gap: USD {partner['original_gap_usd']} | {partner['operational_status']}")
                print(f"  Cases (analytical): {partner['analysis_case_count']} | New review candidates: {partner['review_candidate_count']}")
                print(f"  Review: {partner['review_state']}")
            else:
                print(f"  Report checks: {partner['report_checks']}")
                if "error" in partner:
                    print(f"  Error: {partner['error']}")
            finance = partner["finance"]
            print(f"  Financial state: {finance['status']} | Billing: {finance['billing_status']}")
            if finance["final_reconciled_revenue_usd"] is not None:
                print(f"  Recorded final revenue: USD {finance['final_reconciled_revenue_usd']}")
        print("\nPORTFOLIO SUMMARY (completed jobs only for original amounts)")
        print("-" * 64)
        for key in ("job_counts", "original_ssp_revenue_usd", "original_dsp_revenue_usd",
                    "original_net_gap_usd", "recorded_closed_revenue_usd", "unregistered_analyzed_net_gap_usd",
                    "original_case_count", "review_candidate_count", "financial_approval_performed"):
            print(f"{key}: {summary[key]}")
        print(f"Artifacts: {folder}")
        counts = summary["job_counts"]
        caution = any(p["finance"]["status"] == "UNAVAILABLE" or
                      p.get("review_state") == "CLOSED_BASELINE_CHANGED" or
                      p.get("investigation_status") == "EVIDENCE_UNAVAILABLE" for p in summary["partners"])
        return 2 if counts["BLOCKED"] or counts["FAILED"] or counts["NO_JOB"] or not counts["COMPLETED"] or caution else 0
    except (ValueError, TypeError, OSError, ArithmeticError) as exc:
        print(f"Batch could not be completed: {exc}")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
