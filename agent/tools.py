
from decimal import Decimal

from agent.evidence import parse_date


def get_case_evidence(case, evidence_store):

    formats = [
        value.strip()
        for value in case["ad_formats"].split(",")
    ]

    return evidence_store.search(
        partner=case["partner"],
        start_date=case["start_date"],
        end_date=case["end_date"],
        ad_formats=formats
    )


def check_evidence_gaps(case, evidence):

    missing = []

    contracts = [
        record for record in evidence
        if record["evidence_type"] == "contract"
    ]

    ivt_reports = [
        record for record in evidence
        if record["evidence_type"] == "ivt_report"
    ]

    responses = [
        record for record in evidence
        if record["evidence_type"] == "partner_response"
    ]

    # Contract verification
    if not contracts:

        missing.append(
            "Applicable partner contract"
        )

    else:

        full_period_contracts = [
            record for record in contracts
            if (
                parse_date(record["effective_from"])
                <= parse_date(case["start_date"])
                and parse_date(record["effective_to"])
                >= parse_date(case["end_date"])
            )
        ]

        if len(contracts) != 1 or not full_period_contracts:

            missing.append(
                "Resolve contract applicability for case period"
            )

        if any(
            record.get("counting_methodology")
            in (None, "", "Not specified", "Not provided")
            for record in contracts
        ):

            missing.append(
                "Contractual impression counting methodology"
            )

    # Partner communication
    if not responses:

        missing.append(
            "Partner response explaining the discrepancy"
        )

    # IVT verification
    if ivt_reports:

        for record in ivt_reports:

            if record.get("measurement_vendor") in (
                None, "", "Not provided"
            ):

                missing.append(
                    "IVT measurement vendor"
                )

            if record.get("counting_methodology") in (
                None, "", "Not provided"
            ):

                missing.append(
                    "IVT counting methodology"
                )

            if not record.get(
                "independently_verified", False
            ):

                missing.append(
                    "Independent IVT verification"
                )

    # Check claims in partner responses
    for record in responses:

        adjustment_type = record.get(
            "adjustment_type"
        )

        if adjustment_type == "Deduction":

            if not ivt_reports:

                missing.append(
                    "Supporting IVT or deduction evidence"
                )

            missing.append(
                "Approved deduction and liability determination"
            )

        elif adjustment_type == "Revenue correction":

            missing.append(
                "Revised DSP report"
            )

            missing.append(
                "Verification of corrected revenue"
            )

    return list(dict.fromkeys(missing))


def compare_financial_claims(case, evidence):

    case_gap = Decimal(
        str(case["revenue_gap"])
    )

    comparisons = []

    for record in evidence:

        claim = record.get(
            "claimed_deduction_usd"
        )

        if claim is None:

            claim = record.get(
                "claimed_adjustment_usd"
            )

        if claim is None:

            continue

        claim = Decimal(str(claim))

        if not claim.is_finite() or claim < 0:

            raise ValueError(
                "Invalid financial claim."
            )

        difference = abs(case_gap) - claim

        comparisons.append({
            "evidence_id": record["evidence_id"],
            "case_gap_usd": str(case_gap),
            "claimed_amount_usd": str(claim),
            "difference_usd": str(difference),
            "amount_matches": difference == 0,
            "financially_approved": False
        })

    return comparisons


def build_investigation_context(
    case,
    evidence_store
):

    evidence = get_case_evidence(
        case,
        evidence_store
    )

    return {
        "case": case,
        "evidence": evidence,
        "missing_evidence": check_evidence_gaps(
            case,
            evidence
        ),
        "financial_claims": compare_financial_claims(
            case,
            evidence
        ),
        "root_cause_verified": False,
        "financial_approval": False,
        "investigation_status": "Evidence review required"
    }
