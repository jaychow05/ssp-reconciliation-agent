
import json
from pathlib import Path

import pandas as pd

from agent.evidence import EvidenceStore

from agent.tools import (
    build_investigation_context
)


BASE_DIR = Path(__file__).resolve().parent

PROCESSED_DIR = BASE_DIR / "data" / "processed"

EVIDENCE_DIR = BASE_DIR / "data" / "synthetic"


def main():

    print("\nSSP INVESTIGATION ENGINE")
    print("=" * 60)

    case_file = (
        PROCESSED_DIR / "investigation_cases.csv"
    )

    if not case_file.exists():

        raise FileNotFoundError(
            "Run python main.py first."
        )

    cases = pd.read_csv(
        case_file,
        dtype=str,
        keep_default_na=False
    )

    store = EvidenceStore(
        EVIDENCE_DIR
    )

    print(
        f"Evidence records loaded: "
        f"{len(store.records)}"
    )

    print(
        f"Investigation cases loaded: "
        f"{len(cases)}"
    )

    investigations = []

    for _, row in cases.iterrows():

        case = row.to_dict()

        context = build_investigation_context(
            case,
            store
        )

        investigations.append(context)

        print("\n" + "=" * 60)

        print(f"Case: {case['case_id']}")
        print(f"Partner: {case['partner']}")
        print(f"Revenue gap: ${case['revenue_gap']}")
        print(f"Type: {case['anomaly_type']}")

        print("\nRELEVANT EVIDENCE")

        for record in context["evidence"]:

            print(
                f"- {record['evidence_id']}: "
                f"{record['evidence_type']}"
            )

        print("\nMISSING EVIDENCE")

        for item in context["missing_evidence"]:

            print(f"- {item}")

        print("\nFINANCIAL CLAIMS")

        for claim in context["financial_claims"]:

            print(
                f"- {claim['evidence_id']}: "
                f"${claim['claimed_amount_usd']}"
            )

            print(
                f"  Amount matches discrepancy: "
                f"{claim['amount_matches']}"
            )

            print(
                f"  Financially approved: "
                f"{claim['financially_approved']}"
            )

        print("\nINVESTIGATION STATUS")

        print(context["investigation_status"])

        print("Root cause verified: No")
        print("Financial approval: Pending")

    output_path = (
        PROCESSED_DIR
        / "investigation_context.json"
    )

    with open(
        output_path,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            investigations,
            file,
            indent=4
        )

    print("\nInvestigation context saved.")
    print(f"Output: {output_path}")


if __name__ == "__main__":

    main()
