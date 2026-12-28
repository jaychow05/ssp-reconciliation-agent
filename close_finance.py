
import argparse

from finance.ledger import FinancialLedger
from finance.closure import ClosureService

from run_finance import (
    BASE_DIR,
    DB_PATH,
    PERIOD_ID,
    print_summary
)


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument(
        "--synthetic",
        action="store_true"
    )

    parser.add_argument(
        "--action",
        choices=[
            "status",
            "approve",
            "close"
        ],
        default="status"
    )

    parser.add_argument(
        "--adjustment",
        choices=[
            "ADJ-001",
            "ADJ-002"
        ]
    )

    parser.add_argument(
        "--decision",
        choices=[
            "SSP_ABSORBS_IVT",
            "DSP_CORRECTION_CONFIRMED"
        ]
    )

    parser.add_argument("--reviewer")
    parser.add_argument("--notes")

    args = parser.parse_args()

    if not args.synthetic:

        raise ValueError(
            "Confirm synthetic data using --synthetic."
        )

    if not DB_PATH.exists():

        raise FileNotFoundError(
            "Existing financial database not found. "
            "Complete Stage 8A and 8B first."
        )

    if args.action == "approve":

        if not all([
            args.adjustment,
            args.decision,
            args.reviewer,
            args.notes
        ]):

            parser.error(
                "Approval requires --adjustment, "
                "--decision, --reviewer and --notes."
            )

    if args.action == "close":

        if not args.reviewer or not args.notes:

            parser.error(
                "Closure requires --reviewer "
                "and --notes."
            )

    ledger = FinancialLedger(DB_PATH)

    service = ClosureService(
        ledger,
        BASE_DIR
    )

    print("\nFINANCIAL APPROVAL AND CLOSURE")
    print("=" * 60)

    print("Synthetic demonstration only")

    print(f"Action: {args.action}")

    if args.action == "approve":

        service.approve(
            period_id=PERIOD_ID,
            adjustment_id=args.adjustment,
            decision=args.decision,
            reviewer=args.reviewer,
            notes=args.notes
        )

        print("\nAPPROVAL SUCCESSFUL")

        print(
            f"Adjustment: {args.adjustment}"
        )

        print(
            f"Decision: {args.decision}"
        )

        print(
            f"Approved by: {args.reviewer}"
        )

    elif args.action == "close":

        snapshot, created = service.close(
            period_id=PERIOD_ID,
            reviewer=args.reviewer,
            notes=args.notes
        )

        if created:

            print("\nFINANCIAL CLOSURE SUCCESSFUL")

        else:

            print(
                "\nPeriod is already closed. "
                "No new closure was created."
            )

        print(
            "Final reconciled revenue: USD "
            + snapshot[
                "final_reconciled_revenue_usd"
            ]
        )

        print("Reporting period is locked.")

        path = service.export_closure(
            PERIOD_ID
        )

        print(f"Closure export: {path}")

        print(
            "Invoice readiness remains pending."
        )

    print_summary(ledger)


if __name__ == "__main__":

    main()
