
import json

from types import SimpleNamespace

import pytest

from agent.schemas import InvestigationResult
from agent.validation import (
    validate_investigation,
    build_safe_output
)
from agent.investigator import InvestigationAgent


def sample_context():

    return {
        "case": {
            "case_id": "REC-001",
            "revenue_gap": "5000.00",
            "impression_gap": "500000",
            "volume_effect": "5000.00",
            "pricing_effect": "0.00"
        },
        "evidence": [
            {
                "evidence_id": "IVT-001",
                "evidence_type": "ivt_report",
                "is_synthetic": True
            }
        ],
        "missing_evidence": [
            "Independent IVT verification"
        ],
        "financial_claims": [],
        "is_synthetic": True
    }


def sample_result():

    return InvestigationResult(
        case_id="REC-001",

        summary="Additional verification required.",

        findings=[
            {
                "statement": "Partner claims IVT.",
                "category": "Partner claim",
                "evidence_ids": ["IVT-001"]
            }
        ],

        hypotheses=[
            {
                "cause": "IVT filtering",
                "reasoning": "Partner supplied a claim.",
                "evidence_ids": ["IVT-001"],
                "verification_required":
                    "Independent IVT evidence"
            }
        ],

        missing_evidence=[],

        recommended_actions=[
            {
                "owner": "IVT Team",
                "priority": "High",
                "action": "Verify invalid traffic."
            }
        ],

        financial_recommendation="Hold approval"
    )


def test_valid_investigation():

    result = validate_investigation(
        sample_result(),
        sample_context()
    )

    assert result.case_id == "REC-001"


def test_incorrect_case_id():

    result = sample_result()
    result.case_id = "REC-999"

    with pytest.raises(
        ValueError,
        match="Incorrect case ID"
    ):

        validate_investigation(
            result,
            sample_context()
        )


def test_unknown_evidence():

    result = sample_result()

    result.findings[0].evidence_ids = [
        "FAKE-001"
    ]

    with pytest.raises(
        ValueError,
        match="Unknown evidence IDs"
    ):

        validate_investigation(
            result,
            sample_context()
        )


def test_missing_evidence_preserved():

    result = validate_investigation(
        sample_result(),
        sample_context()
    )

    assert (
        "Independent IVT verification"
        in result.missing_evidence
    )


def test_financial_figures_rejected():

    result = sample_result()
    result.summary = "Deduction is $9000."

    with pytest.raises(
        ValueError,
        match="financial figures"
    ):

        validate_investigation(
            result,
            sample_context()
        )


def test_incorrect_ivt_definition():

    result = sample_result()

    result.summary = (
        "IVT means Incremental Viewed Time."
    )

    with pytest.raises(
        ValueError,
        match="Incorrect IVT terminology"
    ):

        validate_investigation(
            result,
            sample_context()
        )


def test_authoritative_financial_metrics():

    output = build_safe_output(
        sample_result(),
        sample_context()
    )

    assert (
        output["financial_metrics"]["revenue_gap_usd"]
        == "5000.00"
    )


def test_financial_approval_blocked():

    output = build_safe_output(
        sample_result(),
        sample_context()
    )

    assert output["financial_approval"] is False
    assert output["root_cause_verified"] is False
    assert output["case_status"] == "Open"


def test_non_synthetic_evidence_blocked():

    context = sample_context()

    context["evidence"][0]["is_synthetic"] = False

    agent = InvestigationAgent(
        client=object(),
        model="test-model"
    )

    with pytest.raises(
        ValueError,
        match="Non-synthetic evidence"
    ):

        agent.investigate(context)


def test_unmarked_case_blocked():

    context = sample_context()
    context["is_synthetic"] = False

    agent = InvestigationAgent(
        client=object(),
        model="test-model"
    )

    with pytest.raises(
        ValueError,
        match="Synthetic case confirmation"
    ):

        agent.investigate(context)


class MockOllamaClient:

    def __init__(self, responses):

        self.responses = iter(responses)
        self.calls = 0

    def chat(self, **kwargs):

        self.calls += 1

        return SimpleNamespace(
            message=SimpleNamespace(
                content=next(self.responses)
            )
        )


def test_mocked_local_investigation():

    client = MockOllamaClient([
        sample_result().model_dump_json()
    ])

    agent = InvestigationAgent(
        client=client,
        model="test-model"
    )

    output = agent.investigate(
        sample_context()
    )

    assert output["provider"] == "ollama"
    assert output["financial_approval"] is False
    assert output["attempts"] == 1


def test_invalid_json_retry():

    client = MockOllamaClient([
        "Invalid JSON",
        sample_result().model_dump_json()
    ])

    agent = InvestigationAgent(
        client=client,
        model="test-model"
    )

    output = agent.investigate(
        sample_context()
    )

    assert output["attempts"] == 2
    assert client.calls == 2


def test_retry_limit():

    client = MockOllamaClient([
        "Invalid JSON",
        "Still invalid JSON"
    ])

    agent = InvestigationAgent(
        client=client,
        model="test-model"
    )

    with pytest.raises(
        RuntimeError,
        match="validation failed"
    ):

        agent.investigate(
            sample_context()
        )

    assert client.calls == 2

def test_dynamic_evidence_schema():

    from agent.schemas import build_investigation_schema

    schema = build_investigation_schema(
        sample_context()
    )

    for definition in ["Finding", "Hypothesis"]:

        allowed = schema["$defs"][definition][
            "properties"
        ]["evidence_ids"]["items"]["enum"]

        assert set(allowed) == {
            "CASE-DATA",
            "IVT-001"
        }


def test_missing_evidence_cannot_be_cited():

    from agent.schemas import build_investigation_schema

    schema = build_investigation_schema(
        sample_context()
    )

    allowed = schema["$defs"]["Finding"][
        "properties"
    ]["evidence_ids"]["items"]["enum"]

    assert (
        "Independent IVT verification"
        not in allowed
    )

    result = sample_result()

    result.findings[0].evidence_ids = [
        "MISSING-IMPRESSION-COUNTING-METHODOLOGY"
    ]

    with pytest.raises(
        ValueError,
        match="Unknown evidence IDs"
    ):

        validate_investigation(
            result,
            sample_context()
        )
