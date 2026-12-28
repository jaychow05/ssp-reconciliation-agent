
import argparse
import json

from pathlib import Path
from datetime import datetime, timezone

from agent.hybrid import HybridInvestigationAgent


BASE_DIR = Path(__file__).resolve().parent

PROCESSED_DIR = BASE_DIR / "data" / "processed"


def print_investigation(result):

    policy = result["policy_investigation"]

    metrics = result["financial_metrics"]

    print("\nFINANCIAL METRICS")
    print("-" * 60)

    print(
        f"Revenue discrepancy: "
        f"USD {metrics['revenue_gap_usd']}"
    )

    print(
        f"Impression discrepancy: "
        f"{metrics['impression_gap']}"
    )

    print(
        f"Volume effect: "
        f"USD {metrics['volume_effect_usd']}"
    )

    print(
        f"Pricing effect: "
        f"USD {metrics['pricing_effect_usd']}"
    )

    print("\nINVESTIGATION SUMMARY")
    print("-" * 60)

    print(policy["summary"])

    print("\nFINDINGS")

    for finding in policy["findings"]:

        print(
            f"- {finding['category']}: "
            f"{finding['statement']}"
        )

        print(
            f"  Evidence: "
            f"{finding['evidence_ids']}"
        )

    print("\nROOT CAUSE HYPOTHESES")

    for hypothesis in policy["hypotheses"]:

        print(
            f"- {hypothesis['cause']}"
        )

        print(
            f"  Reasoning: "
            f"{hypothesis['reasoning']}"
        )

        print(
            f"  Evidence: "
            f"{hypothesis['evidence_ids']}"
        )

        print(
            f"  Verification required: "
            f"{hypothesis['verification_required']}"
        )

    print("\nMISSING EVIDENCE")

    for item in policy["missing_evidence"]:

        print(f"- {item}")

    print("\nMANDATORY INVESTIGATION ACTIONS")

    for action in policy["recommended_actions"]:

        print(
            f"- [{action['priority']}] "
            f"{action['owner']}: "
            f"{action['action']}"
        )

    print("\nFINANCIAL STATUS")
    print("-" * 60)

    print(
        f"Recommendation: "
        f"{policy['financial_recommendation']}"
    )

    print(
        f"Approved deduction: "
        f"USD {result['approved_deduction_usd']}"
    )

    print(
        f"Verified recovery: "
        f"USD {result['verified_recovery_usd']}"
    )

    print(
        f"Root cause verified: "
        f"{result['root_cause_verified']}"
    )

    print(
        f"Financial approval: "
        f"{result['financial_approval']}"
    )

    print(
        f"Case status: "
        f"{result['case_status']}"
    )

    print("\nAI STATUS")
    print("-" * 60)

    print(
        f"Execution mode: "
        f"{result['execution_mode']}"
    )

    print(
        f"AI status: "
        f"{result['ai_status']}"
    )

    if result["ai_error"]:

        print(
            f"AI error: "
            f"{result['ai_error']}"
        )

        print(
            "Policy investigation remains available."
        )

    if result["ai_draft"]:

        print(
            "AI draft saved separately in JSON. "
            "Human review is required."
        )

    print(
        f"\nTotal response time: "
        f"{result['response_time_seconds']} seconds"
    )


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument("--case")

    parser.add_argument(
        "--synthetic",
        action="store_true"
    )

    parser.add_argument(
        "--mode",
        choices=["hybrid", "policy"],
        default="policy"
    )

    args = parser.parse_args()

    if not args.synthetic:

        raise ValueError(
            "Confirm synthetic data using --synthetic."
        )

    context_file = (
        PROCESSED_DIR
        / "investigation_context.json"
    )

    if not context_file.exists():

        raise FileNotFoundError(
            "Run python investigate.py first."
        )

    with open(
        context_file,
        "r",
        encoding="utf-8"
    ) as file:

        contexts = json.load(file)

    if args.case:

        contexts = [
            context for context in contexts
            if context["case"]["case_id"] == args.case
        ]

    if not contexts:

        raise ValueError(
            "No matching cases found."
        )

    agent = HybridInvestigationAgent(
        use_ai=(args.mode == "hybrid")
    )

    results = []
    failures = []

    print("\nSSP HYBRID INVESTIGATION AGENT")
    print("=" * 60)

    print(f"Requested mode: {args.mode}")
    print(f"Cases: {len(contexts)}")

    for context in contexts:

        # Manual confirmation that these
        # are our synthetic sample cases.

        context["is_synthetic"] = True

        case_id = context["case"]["case_id"]

        print("\n" + "=" * 60)
        print(f"Investigating: {case_id}")

        try:

            result = agent.investigate(context)

            results.append(result)

            print_investigation(result)

        except Exception as error:

            failures.append({
                "case_id": case_id,
                "error": str(error)
            })

            print(
                f"Investigation failed: {error}"
            )

    timestamp = datetime.now(
        timezone.utc
    ).strftime("%Y%m%dT%H%M%S%fZ")

    output_path = (
        PROCESSED_DIR
        / f"hybrid_investigations_{timestamp}.json"
    )

    fallback_count = sum(
        result["execution_mode"] == "policy_fallback"
        for result in results
    )

    with open(
        output_path,
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            {
                "requested_mode": args.mode,
                "successful_cases": results,
                "failed_cases": failures,
                "ai_fallback_cases": fallback_count
            },
            file,
            indent=4
        )

    print("\n" + "=" * 60)

    print(
        f"Successful cases: {len(results)}"
    )

    print(
        f"Failed cases: {len(failures)}"
    )

    print(
        f"AI fallback cases: {fallback_count}"
    )

    print(
        f"Output saved: {output_path}"
    )

    if failures:

        raise SystemExit(1)


if __name__ == "__main__":

    main()
