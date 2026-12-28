
import re

from agent.schemas import InvestigationResult


def validate_investigation(result, context):

    if result.case_id != context["case"]["case_id"]:

        raise ValueError("Incorrect case ID.")

    valid_ids = {
        record["evidence_id"]
        for record in context["evidence"]
    }

    valid_ids.add("CASE-DATA")

    for item in result.findings + result.hypotheses:

        unknown_ids = (
            set(item.evidence_ids) - valid_ids
        )

        if unknown_ids:

            raise ValueError(
                f"Unknown evidence IDs: {unknown_ids}"
            )

    # Preserve all deterministic evidence gaps
    result.missing_evidence = list(
        dict.fromkeys(
            context["missing_evidence"]
            + result.missing_evidence
        )
    )

    narratives = [
        result.summary,
        *result.missing_evidence
    ]

    for finding in result.findings:

        narratives.append(finding.statement)

    for hypothesis in result.hypotheses:

        narratives.extend([
            hypothesis.cause,
            hypothesis.reasoning,
            hypothesis.verification_required
        ])

    for action in result.recommended_actions:

        narratives.append(action.action)

    money_pattern = re.compile(
        r"[$€£₹]\s*\d|"
        r"\bUSD\s*\d|"
        r"\d[\d,.]*\s*(?:USD|dollars|%)",
        re.IGNORECASE
    )

    for text in narratives:

        if money_pattern.search(text):

            raise ValueError(
                "Unsupported financial figures."
            )

        if "incremental viewed time" in text.lower():

            raise ValueError(
                "Incorrect IVT terminology."
            )

    return result


def build_safe_output(result, context):

    result = validate_investigation(
        result,
        context
    )

    return {
        "case_id": context["case"]["case_id"],

        "financial_metrics": {
            "revenue_gap_usd":
                context["case"]["revenue_gap"],

            "impression_gap":
                context["case"].get("impression_gap"),

            "volume_effect_usd":
                context["case"].get("volume_effect"),

            "pricing_effect_usd":
                context["case"].get("pricing_effect")
        },

        "ai_investigation": result.model_dump(),

        "financial_claims":
            context["financial_claims"],

        "root_cause_verified": False,

        "financial_approval": False,

        "case_status": "Open",

        "financial_status": "Pending verification",

        "is_synthetic": True
    }
