
from agent.policy import build_policy_investigation


def sample_context(evidence=None):

    return {
        "case": {
            "case_id": "TEST-001",
            "partner": "test partner",
            "revenue_gap": "5000.00",
            "impression_gap": "500000",
            "volume_effect": "5000.00",
            "pricing_effect": "0.00"
        },
        "evidence": (
            evidence if evidence is not None else []
        ),
        "missing_evidence": [],
        "financial_claims": [],
        "is_synthetic": True
    }


def ivt_evidence():

    return {
        "evidence_id": "IVT-TEST",
        "evidence_type": "ivt_report",
        "is_synthetic": True,
        "independently_verified": False
    }


def correction_evidence():

    return {
        "evidence_id": "EMAIL-TEST",
        "evidence_type": "partner_response",
        "adjustment_type": "Revenue correction",
        "message": (
            "Our reporting pipeline experienced "
            "a processing issue. "
            "A revised report will be issued."
        ),
        "is_synthetic": True
    }


def test_ivt_investigation_classification():

    result = build_policy_investigation(
        sample_context([ivt_evidence()])
    )

    assert "IVT claim" in (
        result["investigation_types"]
    )

    assert result["hypotheses"][0]["cause"] == (
        "IVT filtering"
    )


def test_ivt_not_automatically_verified():

    result = build_policy_investigation(
        sample_context([ivt_evidence()])
    )

    assert result["root_cause_verified"] is False

    assert result["hypotheses"][0]["verified"] is False


def test_ivt_independent_verification_required():

    result = build_policy_investigation(
        sample_context([ivt_evidence()])
    )

    assert any(
        action["owner"] == "IVT Team"
        for action in result["recommended_actions"]
    )


def test_reporting_issue_classification():

    result = build_policy_investigation(
        sample_context([correction_evidence()])
    )

    assert result["hypotheses"][0]["cause"] == (
        "DSP reporting pipeline issue"
    )


def test_revised_report_required():

    result = build_policy_investigation(
        sample_context([correction_evidence()])
    )

    assert "Revised DSP report" in (
        result["missing_evidence"]
    )

    assert result["financial_recommendation"] == (
        "Request revised report"
    )


def test_unknown_root_cause():

    result = build_policy_investigation(
        sample_context()
    )

    assert result["hypotheses"][0]["cause"] == (
        "Root cause not established"
    )


def test_missing_contract():

    result = build_policy_investigation(
        sample_context()
    )

    assert "Applicable partner contract" in (
        result["missing_evidence"]
    )


def test_existing_missing_evidence_preserved():

    context = sample_context()

    context["missing_evidence"] = [
        "Existing evidence gap"
    ]

    result = build_policy_investigation(context)

    assert "Existing evidence gap" in (
        result["missing_evidence"]
    )


def test_multiple_investigation_types():

    result = build_policy_investigation(
        sample_context([
            ivt_evidence(),
            correction_evidence()
        ])
    )

    assert len(
        result["investigation_types"]
    ) == 2

    assert result["financial_recommendation"] == (
        "Hold approval"
    )


def test_financial_approval_always_pending():

    result = build_policy_investigation(
        sample_context([correction_evidence()])
    )

    assert result["financial_approval"] is False

    finance_actions = [
        action["action"]
        for action in result["recommended_actions"]
        if action["owner"] == "Finance"
    ]

    assert finance_actions

    assert all(
        "Hold financial approval" in action
        for action in finance_actions
    )


def test_negative_revenue_discrepancy():

    context = sample_context()

    context["case"]["revenue_gap"] = "-5000.00"

    result = build_policy_investigation(context)

    assert (
        "DSP reported revenue exceeds"
        in result["findings"][0]["statement"]
    )


def test_evidence_ids_not_invented():

    context = sample_context([
        ivt_evidence(),
        correction_evidence()
    ])

    result = build_policy_investigation(context)

    allowed_ids = {
        "CASE-DATA",
        "IVT-TEST",
        "EMAIL-TEST"
    }

    for item in (
        result["findings"]
        + result["hypotheses"]
    ):

        assert set(
            item["evidence_ids"]
        ).issubset(allowed_ids)
