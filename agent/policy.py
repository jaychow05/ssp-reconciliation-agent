
from decimal import Decimal


def build_policy_investigation(context):

    case = context["case"]
    evidence = context["evidence"]

    findings = []
    hypotheses = []
    actions = []

    missing_evidence = list(
        dict.fromkeys(context["missing_evidence"])
    )

    def add_finding(statement, category, evidence_ids):

        findings.append({
            "statement": statement,
            "category": category,
            "evidence_ids": evidence_ids
        })

    def add_hypothesis(cause, reasoning, evidence_ids,
                       verification_required):

        hypotheses.append({
            "cause": cause,
            "reasoning": reasoning,
            "evidence_ids": evidence_ids,
            "verification_required": verification_required,
            "verified": False
        })

    def add_action(owner, priority, action):

        item = {
            "owner": owner,
            "priority": priority,
            "action": action
        }

        if item not in actions:
            actions.append(item)

    def add_missing(item):

        if item not in missing_evidence:
            missing_evidence.append(item)

    # -----------------------------------------
    # 1. Authoritative reconciliation facts
    # -----------------------------------------

    revenue_gap = Decimal(
        str(case["revenue_gap"])
    )

    if revenue_gap > 0:

        direction = (
            "SSP recorded revenue exceeds "
            "DSP reported revenue."
        )

    elif revenue_gap < 0:

        direction = (
            "DSP reported revenue exceeds "
            "SSP recorded revenue."
        )

    else:

        direction = (
            "Net revenue discrepancy is zero. "
            "Underlying discrepancies may still exist."
        )

    add_finding(
        direction,
        "Observed fact",
        ["CASE-DATA"]
    )

    # -----------------------------------------
    # 2. Classify available evidence
    # -----------------------------------------

    contracts = [
        item for item in evidence
        if item["evidence_type"] == "contract"
    ]

    ivt_reports = [
        item for item in evidence
        if item["evidence_type"] == "ivt_report"
    ]

    partner_responses = [
        item for item in evidence
        if item["evidence_type"] == "partner_response"
    ]

    deduction_responses = [
        item for item in partner_responses
        if str(
            item.get("adjustment_type", "")
        ).strip().casefold() == "deduction"
    ]

    correction_responses = [
        item for item in partner_responses
        if str(
            item.get("adjustment_type", "")
        ).strip().casefold() == "revenue correction"
    ]

    investigation_types = []

    # -----------------------------------------
    # 3. Investigate IVT claims
    # -----------------------------------------

    if ivt_reports:

        investigation_types.append("IVT claim")

        ivt_ids = [
            item["evidence_id"]
            for item in ivt_reports
        ]

        ivt_response_ids = [
            item["evidence_id"]
            for item in deduction_responses
            if any(
                term in str(
                    item.get("message", "")
                ).casefold()
                for term in [
                    "invalid traffic",
                    "invalid impression",
                    "invalid video",
                    "ivt"
                ]
            )
        ]

        supporting_ids = list(
            dict.fromkeys(
                ivt_ids + ivt_response_ids
            )
        )

        add_finding(
            "Available evidence contains an IVT claim. "
            "The deduction and its cause remain unverified.",
            "Partner claim",
            supporting_ids
        )

        add_hypothesis(
            "IVT filtering",
            "The supplied IVT evidence indicates "
            "that traffic filtering may contribute "
            "to the discrepancy.",
            supporting_ids,
            "Validate affected impressions, "
            "measurement methodology and deduction."
        )

        add_action(
            "DSP Partner",
            "High",
            "Provide IVT vendor, GIVT/SIVT breakdown, "
            "affected dates, ad formats and "
            "counting methodology."
        )

        add_action(
            "DSP Partner",
            "High",
            "Provide the detailed IVT deduction "
            "calculation and supporting report."
        )

        add_action(
            "IVT Team",
            "High",
            "Independently verify the claimed "
            "invalid impressions and deduction basis."
        )

        add_action(
            "SSP AdOps",
            "High",
            "Review contractual deduction conditions "
            "and determine liability."
        )

        add_missing(
            "Verified IVT deduction calculation"
        )

    # -----------------------------------------
    # 4. Investigate revenue corrections
    # -----------------------------------------

    if correction_responses:

        investigation_types.append(
            "Revenue correction claim"
        )

        response_ids = [
            item["evidence_id"]
            for item in correction_responses
        ]

        add_finding(
            "The partner has communicated "
            "a revenue correction claim. "
            "Recovery has not been verified.",
            "Partner claim",
            response_ids
        )

        reporting_issue_responses = [
            item for item in correction_responses
            if any(
                term in str(
                    item.get("message", "")
                ).casefold()
                for term in [
                    "reporting pipeline",
                    "processing issue",
                    "reporting error",
                    "reporting issue"
                ]
            )
        ]

        if reporting_issue_responses:

            add_hypothesis(
                "DSP reporting pipeline issue",
                "The partner attributes the "
                "correction to a reporting issue.",
                [
                    item["evidence_id"]
                    for item in reporting_issue_responses
                ],
                "Obtain and reconcile the revised "
                "DSP report."
            )

        else:

            add_hypothesis(
                "Partner revenue reporting correction",
                "The partner communicated a correction "
                "without a sufficiently established cause.",
                response_ids,
                "Obtain the revised report and "
                "the reason for the correction."
            )

        add_action(
            "DSP Partner",
            "High",
            "Provide the revised DSP report "
            "and affected reporting breakdown."
        )

        add_action(
            "SSP AdOps",
            "High",
            "Compare the original and revised DSP "
            "reports against internal SSP revenue."
        )

        add_action(
            "SSP AdOps",
            "High",
            "Verify the corrected revenue before "
            "recognizing any recovery."
        )

        add_missing("Revised DSP report")
        add_missing("Verification of corrected revenue")

    # -----------------------------------------
    # 5. Other deduction claims
    # -----------------------------------------

    if deduction_responses and not ivt_reports:

        investigation_types.append(
            "Unverified deduction claim"
        )

        response_ids = [
            item["evidence_id"]
            for item in deduction_responses
        ]

        add_finding(
            "The partner communicated a deduction "
            "without sufficient supporting evidence.",
            "Partner claim",
            response_ids
        )

        add_action(
            "DSP Partner",
            "High",
            "Provide the deduction reason, "
            "calculation and supporting evidence."
        )

        add_missing(
            "Supporting deduction evidence"
        )

    # -----------------------------------------
    # 6. Contract review
    # -----------------------------------------

    if not contracts:

        add_missing("Applicable partner contract")

        add_action(
            "SSP AdOps",
            "High",
            "Obtain the applicable partner contract "
            "and confirm the billing basis."
        )

    for contract in contracts:

        methodology = str(
            contract.get("counting_methodology", "")
        ).strip().casefold()

        if methodology in {
            "",
            "not specified",
            "not provided",
            "unknown"
        }:

            add_finding(
                "The supplied contract does not "
                "specify impression counting methodology.",
                "Contract condition",
                [contract["evidence_id"]]
            )

            add_missing(
                "Contractual impression counting methodology"
            )

            add_action(
                "SSP AdOps",
                "Medium",
                "Clarify the contractual impression "
                "counting methodology."
            )

    # -----------------------------------------
    # 7. Unknown discrepancy fallback
    # -----------------------------------------

    if not investigation_types:

        investigation_types.append(
            "Unexplained discrepancy"
        )

        add_hypothesis(
            "Root cause not established",
            "Available evidence does not support "
            "a specific underlying cause.",
            ["CASE-DATA"],
            "Obtain additional partner evidence."
        )

        add_action(
            "DSP Partner",
            "High",
            "Request a discrepancy explanation "
            "and detailed reporting breakdown."
        )

        add_missing(
            "Partner discrepancy explanation"
        )

    # -----------------------------------------
    # 8. Financial safeguards
    # -----------------------------------------

    add_action(
        "Finance",
        "High",
        "Hold financial approval until supporting "
        "evidence and proposed adjustments "
        "have been verified."
    )

    if len(investigation_types) > 1:

        recommendation = "Hold approval"

    elif correction_responses:

        recommendation = "Request revised report"

    else:

        recommendation = "Request supporting evidence"

    summary = (
        "; ".join(investigation_types)
        + ". Further verification is required. "
        "Financial approval remains pending."
    )

    return {
        "case_id": case["case_id"],
        "summary": summary,
        "investigation_types": investigation_types,
        "findings": findings,
        "hypotheses": hypotheses,
        "missing_evidence": missing_evidence,
        "recommended_actions": actions,
        "financial_recommendation": recommendation,
        "root_cause_verified": False,
        "financial_approval": False
    }
