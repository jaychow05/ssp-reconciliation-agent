
import argparse
import json

from pathlib import Path

from finance.ledger import FinancialLedger

from finance.verification import (
    create_revised_sample,
    verify_case,
    record_verification
)

from run_finance import DB_PATH, PERIOD_ID


BASE_DIR = Path(__file__).resolve().parent

VERIFICATION_DIR = (
    BASE_DIR
    / "data"
    / "processed"
    / "verification"
)


def print_report(report):

    print("\n" + "=" * 60)

    print(f"Case: {report['case_id']}")

    print(
        f"Adjustment: {report['adjustment_id']}"
    )

    print(
        f"Type: {report['adjustment_type']}"
    )

    print(
        f"Original claim: "
        f"{report['original_claim_ref']}"
    )

    print(
        f"Contract: {report['contract_ref']}"
    )

    print("\nROW-LEVEL VERIFICATION")
    print("-" * 60)

    for row in report["details"]["row_checks"]:

        print(json.dumps(row))

    print("\nVERIFICATION RESULTS")
    print("-" * 60)

    for key, value in report["details"].items():

        if key != "row_checks":

            print(f"{key}: {value}")

    print(
        f"\nVerification checks: "
        f"{report['verification_checks']}"
    )

    print(
        f"Financial approval: "
        f"{report['financial_approval']}"
    )

    print(
        "Source file fingerprints: "
        + str(len(report["source_hashes"]))
    )


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--synthetic",
        action="store_true"
    )

    parser.add_argument(
        "--create-revised",
        action="store_true"
    )

    parser.add_argument(
        "--case",
        choices=["REC-001", "REC-002"]
    )

    parser.add_argument(
        "--record-verification",
        action="store_true"
    )

    parser.add_argument("--reviewer")

    args = parser.parse_args()

    if not args.synthetic:

        raise ValueError(
            "Confirm synthetic data using --synthetic."
        )

    if args.create_revised:

        if args.record_verification or args.case:

            raise ValueError(
                "Create the revised report in a separate run."
            )

        path = create_revised_sample(BASE_DIR)

        print("\nSYNTHETIC REVISED DSP REPORT CREATED")

        print(f"Output: {path}")

        print(
            "Original DSP report remains unchanged."
        )

        return

    if args.record_verification:

        if not args.case or not args.reviewer:

            raise ValueError(
                "Recording verification requires "
                "a case and reviewer."
            )

    if not DB_PATH.exists():

        raise FileNotFoundError(
            "Run python run_finance.py --synthetic first."
        )

    ledger = FinancialLedger(DB_PATH)

    case_ids = (
        [args.case]
        if args.case
        else ["REC-001", "REC-002"]
    )

    print("\nFINANCIAL EVIDENCE VERIFICATION")
    print("=" * 60)

    print("Synthetic demonstration only")

    if args.record_verification:

        print("Mode: Record reviewer verification")

    else:

        print("Mode: Read-only verification checks")

    reports = []

    for case_id in case_ids:

        report = verify_case(
            ledger=ledger,
            period_id=PERIOD_ID,
            case_id=case_id,
            root=BASE_DIR
        )

        reports.append(report)

        print_report(report)

        if args.record_verification:

            reference = record_verification(
                ledger=ledger,
                report=report,
                reviewer=args.reviewer,
                output_dir=VERIFICATION_DIR
            )

            print("\nLedger verification recorded.")

            print(f"Reference: {reference}")

            print("Financial approval remains pending.")

        else:

            print(
                "\nChecks completed. "
                "Ledger has not been modified."
            )

    summary = ledger.get_period_summary(
        PERIOD_ID
    )

    print("\n" + "=" * 60)

    print(f"Cases checked: {len(reports)}")

    print(
        "Approved deductions: USD "
        + summary["approved_deductions_usd"]
    )

    print(
        "Approved DSP corrections: USD "
        + summary["approved_dsp_corrections_usd"]
    )

    print(
        "Remaining discrepancy: USD "
        + summary["remaining_discrepancy_usd"]
    )

    print(
        "Invoice ready: "
        + str(summary["invoice_ready"])
    )


if __name__ == "__main__":

    main()
