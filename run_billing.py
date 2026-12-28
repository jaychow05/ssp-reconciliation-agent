import argparse
import json

from run_finance import BASE_DIR, DB_PATH, PERIOD_ID

from finance.billing import (
    BillingService,
    write_immutable_json,
    money,
    money_text
)


def create_demo_documents(service):
    context = service.get_context(PERIOD_ID)

    destination = (
        BASE_DIR
        / "data"
        / "synthetic"
        / "billing"
    )

    destination.mkdir(
        parents=True,
        exist_ok=True
    )

    notice_result = service.draft_notice(
        PERIOD_ID,
        "demo_adops"
    )

    communication = {
        "period_id": PERIOD_ID,
        "partner": context["partner"],
        "notice_sha256":
            notice_result["notice_sha256"],
        "delivery_reference":
            "SYNTHETIC-COMMUNICATION-001",
        "status": "SIMULATED_SENT",
        "is_synthetic": True
    }

    communication_path = write_immutable_json(
        destination / "communication_confirmation.json",
        communication
    )

    correct_invoice = {
        "invoice_reference": "SYN-INV-002",
        "period_id": PERIOD_ID,
        "partner": context["partner"],
        "month": context["month"],
        "currency": context["currency"],
        "invoice_type": context["invoice_type"],
        "issuer": context["expected_issuer"],
        "recipient": context["expected_recipient"],
        "net_media_revenue_usd":
            context["expected_revenue_usd"],
        "is_synthetic": True
    }

    incorrect_invoice = dict(correct_invoice)

    incorrect_invoice["invoice_reference"] = (
        "SYN-INV-001"
    )

    incorrect_invoice["net_media_revenue_usd"] = (
        money_text(
            money(context["expected_revenue_usd"])
            + money("1000.00")
        )
    )

    incorrect_path = write_immutable_json(
        destination / "incorrect_invoice.json",
        incorrect_invoice
    )

    correct_path = write_immutable_json(
        destination / "correct_invoice.json",
        correct_invoice
    )

    print("Synthetic documents generated:")
    print(f"- {communication_path}")
    print(f"- {incorrect_path}")
    print(f"- {correct_path}")
    print()
    print("No actual email or invoice was sent.")


def print_summary(service):
    summary = service.get_summary(PERIOD_ID)

    print()
    print("BILLING SUMMARY")
    print("=" * 65)

    for key, value in summary.items():
        label = key.replace("_", " ").title()
        print(f"{label}: {value}")

    path = service.export_summary(PERIOD_ID)

    print()
    print(f"Summary saved: {path}")


def main():
    parser = argparse.ArgumentParser(
        description=(
            "SSP deduction communication "
            "and invoice reconciliation"
        )
    )

    parser.add_argument(
        "--synthetic",
        action="store_true"
    )

    parser.add_argument(
        "--action",
        choices=[
            "status",
            "draft-notice",
            "create-demo",
            "confirm-notice",
            "reconcile-invoice",
            "audit"
        ],
        default="status"
    )

    parser.add_argument("--file")
    parser.add_argument("--actor")

    args = parser.parse_args()

    if not args.synthetic:
        parser.error(
            "Stage 8D requires --synthetic."
        )

    if args.action in (
        "draft-notice",
        "confirm-notice",
        "reconcile-invoice"
    ) and not args.actor:
        parser.error(
            "--actor is required for this action."
        )

    if args.action in (
        "confirm-notice",
        "reconcile-invoice"
    ) and not args.file:
        parser.error(
            "--file is required for this action."
        )

    service = BillingService(
        DB_PATH,
        BASE_DIR
    )

    print("SSP BILLING & INVOICE RECONCILIATION")
    print("=" * 65)
    print(f"Period: {PERIOD_ID}")
    print("Mode: Synthetic simulation")
    print()

    try:
        if args.action == "draft-notice":

            result = service.draft_notice(
                PERIOD_ID,
                args.actor
            )

            print("Deduction notice generated.")
            print(f'Path: {result["path"]}')
            print(
                "Notice SHA256: "
                f'{result["notice_sha256"]}'
            )
            print("Communication sent: False")

        elif args.action == "create-demo":

            create_demo_documents(service)

        elif args.action == "confirm-notice":

            result = service.confirm_notice(
                PERIOD_ID,
                args.file,
                args.actor
            )

            print(
                "Synthetic communication "
                "confirmation recorded."
            )

            print(json.dumps(
                result,
                indent=4
            ))

        elif args.action == "reconcile-invoice":

            result = service.reconcile_invoice(
                PERIOD_ID,
                args.file,
                args.actor
            )

            print("INVOICE RECONCILIATION RESULT")
            print("-" * 65)

            print(
                "Invoice reference: "
                f'{result["invoice_reference"]}'
            )

            print(
                "Expected revenue: USD "
                f'{result["expected_revenue_usd"]}'
            )

            print(
                "Invoice revenue: USD "
                f'{result["invoice_revenue_usd"]}'
            )

            print(
                "Invoice discrepancy: USD "
                f'{result["invoice_discrepancy_usd"]}'
            )

            print(f'Status: {result["status"]}')

            for mismatch in result["mismatches"]:
                print(f"- {mismatch}")

            print("Financial closure changed: False")

        elif args.action == "audit":

            events = service.get_audit_log(
                PERIOD_ID
            )

            for event in events:
                print(json.dumps(
                    event,
                    indent=4
                ))

            print(
                f"Total billing events: {len(events)}"
            )

        print_summary(service)

    except (
        ValueError,
        FileNotFoundError
    ) as error:

        print(f"Billing action blocked: {error}")
        raise SystemExit(1)


if __name__ == "__main__":
    main()