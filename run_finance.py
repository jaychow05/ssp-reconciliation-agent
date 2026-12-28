
import argparse
import json

from pathlib import Path

from finance.ledger import FinancialLedger
from finance.closure import ClosureService


BASE_DIR = Path(__file__).resolve().parent

DB_PATH = (
    BASE_DIR
    / "data"
    / "database"
    / "synthetic_finance_demo.db"
)

PERIOD_ID = "DSP-ALPHA-2026-11"


def seed_demo(ledger):

    ledger.create_period(
        period_id=PERIOD_ID,
        partner="dsp alpha",
        month="2026-11",
        ssp_revenue="50000.00",
        dsp_revenue="43000.00",
        actor="demo_setup",
        is_synthetic=True
    )

    ledger.create_case(
        case_id="REC-001",
        period_id=PERIOD_ID,
        original_gap="5000.00",
        description=(
            "Unverified video IVT deduction claim."
        ),
        actor="demo_setup"
    )

    ledger.create_case(
        case_id="REC-002",
        period_id=PERIOD_ID,
        original_gap="2000.00",
        description=(
            "Pending DSP revenue correction."
        ),
        actor="demo_setup"
    )

    ledger.propose_adjustment(
        adjustment_id="ADJ-001",
        case_id="REC-001",
        adjustment_type="IVT_DEDUCTION",
        amount="5000.00",
        evidence_ref="IVT-001",
        description=(
            "Partner claims an IVT deduction. "
            "Independent verification is pending."
        ),
        actor="demo_analyst"
    )

    ledger.propose_adjustment(
        adjustment_id="ADJ-002",
        case_id="REC-002",
        adjustment_type="DSP_REVENUE_CORRECTION",
        amount="2000.00",
        evidence_ref="EMAIL-002",
        description=(
            "Partner promised a revenue correction. "
            "Revised report is pending."
        ),
        actor="demo_analyst"
    )


def print_summary(ledger):

    service = ClosureService(
        ledger,
        BASE_DIR
    )

    summary = service.get_summary(
        PERIOD_ID
    )

    print("\nFINANCIAL RECONCILIATION LEDGER")
    print("=" * 60)

    print("SYNTHETIC DEMONSTRATION ONLY")

    print(f"Partner: {summary['partner']}")
    print(f"Month: {summary['month']}")

    print("\nORIGINAL REVENUE")
    print("-" * 60)

    print(
        "SSP revenue: USD "
        + summary["original_ssp_revenue_usd"]
    )

    print(
        "DSP revenue: USD "
        + summary["original_dsp_revenue_usd"]
    )

    print(
        "Original discrepancy: USD "
        + summary["original_discrepancy_usd"]
    )

    print("\nFINANCIAL ADJUSTMENTS")
    print("-" * 60)

    for item in ledger.list_adjustments(PERIOD_ID):

        print(
            f"{item['adjustment_id']} | "
            f"{item['case_id']} | "
            f"{item['adjustment_type']} | "
            f"USD {item['amount_usd']} | "
            f"{item['status']}"
        )

        if item.get("approved_by"):

            print(
                f"  Approved by: "
                f"{item['approved_by']}"
            )

    print("\nFINANCIAL POSITION")
    print("-" * 60)

    fields = {
        "Pending deductions":
            "pending_deductions_usd",

        "Pending corrections":
            "pending_corrections_usd",

        "Approved deductions":
            "approved_deductions_usd",

        "Approved DSP corrections":
            "approved_dsp_corrections_usd",

        "Adjusted SSP revenue":
            "adjusted_ssp_revenue_usd",

        "Adjusted DSP revenue":
            "adjusted_dsp_revenue_usd",

        "Remaining discrepancy":
            "remaining_discrepancy_usd",

        "Unallocated discrepancy":
            "unallocated_discrepancy_usd"
    }

    for label, field in fields.items():

        print(
            f"{label}: USD {summary[field]}"
        )

    print("\nCASE BALANCES")
    print("-" * 60)

    for case in summary["cases"]:

        print(
            f"{case['case_id']}: "
            f"USD {case['remaining_gap_usd']} "
            "remaining"
        )

    print("\nCLOSURE STATUS")
    print("-" * 60)

    print(
        "Financially balanced: "
        + str(summary["financially_balanced"])
    )

    print(
        "Reconciled revenue candidate: "
        + str(
            summary[
                "reconciled_revenue_candidate_usd"
            ]
        )
    )

    print(
        "Final reconciled revenue: "
        + str(
            summary[
                "final_reconciled_revenue_usd"
            ]
        )
    )

    print(
        "Closure status: "
        + summary["closure_status"]
    )

    if summary.get("closed_by"):

        print(
            f"Closed by: {summary['closed_by']}"
        )

        print(
            f"Closed at: {summary['closed_at']}"
        )

    print(
        "Deduction communication: "
        + summary["deduction_communication_status"]
    )

    print(
        "Invoice ready: "
        + str(summary["invoice_ready"])
    )

    output_path = (
        BASE_DIR
        / "data"
        / "processed"
        / "financial_summary.json"
    )

    output_path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    with output_path.open(
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            summary,
            file,
            indent=4
        )

    print("\n" + "=" * 60)

    print(f"Database: {DB_PATH}")

    print(f"Financial summary: {output_path}")

    print(
        f"Audit events: "
        f"{len(ledger.get_audit_log())}"
    )


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--synthetic",
        action="store_true"
    )

    parser.add_argument(
        "--audit",
        action="store_true"
    )

    args = parser.parse_args()

    if not args.synthetic:

        raise ValueError(
            "Use --synthetic to confirm "
            "the demonstration dataset."
        )

    ledger = FinancialLedger(DB_PATH)

    seed_demo(ledger)

    print_summary(ledger)

    if args.audit:

        print("\nAUDIT TRAIL")
        print("=" * 60)

        for event in ledger.get_audit_log():

            print(
                json.dumps(
                    event,
                    indent=2
                )
            )


if __name__ == "__main__":

    main()
