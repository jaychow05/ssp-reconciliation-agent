
import pytest

from agent.hybrid import HybridInvestigationAgent


def sample_context():

    return {
        "case": {
            "case_id": "TEST-001",
            "partner": "test partner",
            "revenue_gap": "2000.00",
            "impression_gap": "540000",
            "volume_effect": "2000.00",
            "pricing_effect": "0.00"
        },
        "evidence": [
            {
                "evidence_id": "EMAIL-TEST",
                "evidence_type": "partner_response",
                "adjustment_type": "Revenue correction",
                "message": (
                    "Reporting pipeline issue."
                ),
                "is_synthetic": True
            }
        ],
        "missing_evidence": [
            "Revised DSP report"
        ],
        "financial_claims": [],
        "is_synthetic": True
    }


class SuccessfulAI:

    def investigate(self, context):

        return {
            "ai_investigation": {
                "summary": "AI investigation draft.",
                "recommended_actions": []
            },
            "model": "test-model",
            "response_time_seconds": 0.1
        }


class FailingAI:

    def investigate(self, context):

        raise RuntimeError(
            "Simulated Ollama failure"
        )


class ContradictoryAI:

    def investigate(self, context):

        return {
            "ai_investigation": {
                "summary": (
                    "Incorrect AI recommendation."
                ),
                "recommended_actions": [
                    {
                        "owner": "Finance",
                        "priority": "High",
                        "action": (
                            "Approve financial claims."
                        )
                    }
                ]
            },
            "financial_approval": True,
            "root_cause_verified": True,
            "model": "test-model"
        }


def test_policy_only_mode():

    agent = HybridInvestigationAgent(
        use_ai=False
    )

    result = agent.investigate(
        sample_context()
    )

    assert result["execution_mode"] == (
        "policy_only"
    )

    assert result["ai_draft"] is None


def test_hybrid_mode():

    agent = HybridInvestigationAgent(
        ai_agent=SuccessfulAI(),
        use_ai=True
    )

    result = agent.investigate(
        sample_context()
    )

    assert result["execution_mode"] == "hybrid"

    assert result["ai_draft"] is not None

    assert result["ai_draft_requires_review"] is True


def test_ai_failure_fallback():

    agent = HybridInvestigationAgent(
        ai_agent=FailingAI(),
        use_ai=True
    )

    result = agent.investigate(
        sample_context()
    )

    assert result["execution_mode"] == (
        "policy_fallback"
    )

    assert result["ai_status"] == "Failed"

    assert result["policy_investigation"]


def test_policy_actions_survive_ai_failure():

    agent = HybridInvestigationAgent(
        ai_agent=FailingAI(),
        use_ai=True
    )

    result = agent.investigate(
        sample_context()
    )

    assert result["policy_investigation"][
        "financial_recommendation"
    ] == "Request revised report"


def test_ai_cannot_override_financial_approval():

    agent = HybridInvestigationAgent(
        ai_agent=ContradictoryAI(),
        use_ai=True
    )

    result = agent.investigate(
        sample_context()
    )

    assert result["financial_approval"] is False

    assert result["root_cause_verified"] is False

    assert result["case_status"] == "Open"


def test_contradictory_ai_actions_isolated():

    agent = HybridInvestigationAgent(
        ai_agent=ContradictoryAI(),
        use_ai=True
    )

    result = agent.investigate(
        sample_context()
    )

    actions = result["policy_investigation"][
        "recommended_actions"
    ]

    assert not any(
        action["action"] == "Approve financial claims."
        for action in actions
    )


def test_financial_metrics_preserved():

    agent = HybridInvestigationAgent(
        use_ai=False
    )

    result = agent.investigate(
        sample_context()
    )

    assert result["financial_metrics"][
        "revenue_gap_usd"
    ] == "2000.00"


def test_no_unverified_recovery():

    agent = HybridInvestigationAgent(
        use_ai=False
    )

    result = agent.investigate(
        sample_context()
    )

    assert result["verified_recovery_usd"] == "0.00"

    assert result["approved_deduction_usd"] == "0.00"


def test_non_synthetic_case_blocked():

    context = sample_context()

    context["is_synthetic"] = False

    agent = HybridInvestigationAgent(
        use_ai=False
    )

    with pytest.raises(
        ValueError,
        match="Synthetic case confirmation"
    ):

        agent.investigate(context)


def test_non_synthetic_evidence_blocked():

    context = sample_context()

    context["evidence"][0]["is_synthetic"] = False

    agent = HybridInvestigationAgent(
        use_ai=False
    )

    with pytest.raises(
        ValueError,
        match="Non-synthetic evidence"
    ):

        agent.investigate(context)
