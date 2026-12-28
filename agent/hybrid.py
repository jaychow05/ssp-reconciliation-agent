
import time

from agent.policy import build_policy_investigation


class HybridInvestigationAgent:

    def __init__(self, ai_agent=None, use_ai=True):

        self.ai_agent = ai_agent
        self.use_ai = use_ai

    def investigate(self, context):

        start_time = time.perf_counter()

        # -----------------------------------------
        # 1. Validate synthetic data
        # -----------------------------------------

        if context.get("is_synthetic") is not True:

            raise ValueError(
                "Synthetic case confirmation required."
            )

        for evidence in context["evidence"]:

            if evidence.get("is_synthetic") is not True:

                raise ValueError(
                    "Non-synthetic evidence is blocked."
                )

        # -----------------------------------------
        # 2. Run deterministic investigation
        # -----------------------------------------

        policy = build_policy_investigation(
            context
        )

        case = context["case"]

        output = {
            "case_id": case["case_id"],

            "financial_metrics": {
                "revenue_gap_usd":
                    case["revenue_gap"],

                "impression_gap":
                    case.get("impression_gap"),

                "volume_effect_usd":
                    case.get("volume_effect"),

                "pricing_effect_usd":
                    case.get("pricing_effect")
            },

            "policy_investigation": policy,

            "financial_claims":
                context["financial_claims"],

            "approved_deduction_usd": "0.00",

            "verified_recovery_usd": "0.00",

            "root_cause_verified": False,

            "financial_approval": False,

            "case_status": "Open",

            "financial_status":
                "Pending verification",

            "is_synthetic": True,

            "execution_mode": "policy_only",

            "ai_status": "Not requested",

            "ai_draft": None,

            "ai_draft_requires_review": True,

            "ai_error": None
        }

        # -----------------------------------------
        # 3. Optional AI enhancement
        # -----------------------------------------

        if self.use_ai:

            try:

                if self.ai_agent is None:

                    from agent.investigator import (
                        InvestigationAgent
                    )

                    self.ai_agent = (
                        InvestigationAgent()
                    )

                ai_result = (
                    self.ai_agent.investigate(context)
                )

                # Keep AI output separate.
                # Never merge AI actions into
                # authoritative policy decisions.

                output["ai_draft"] = (
                    ai_result["ai_investigation"]
                )

                output["ai_status"] = (
                    "Generated - requires human review"
                )

                output["execution_mode"] = "hybrid"

                output["model"] = (
                    ai_result.get("model")
                )

                output["ai_response_time_seconds"] = (
                    ai_result.get(
                        "response_time_seconds"
                    )
                )

                output["model_diagnostics"] = (
                    ai_result.get(
                        "model_diagnostics", []
                    )
                )

            except Exception as error:

                # The deterministic investigation
                # remains available if AI fails.

                output["ai_status"] = "Failed"

                output["ai_error"] = str(error)

                output["execution_mode"] = (
                    "policy_fallback"
                )

        # -----------------------------------------
        # 4. Final authoritative safeguards
        # -----------------------------------------

        output["financial_approval"] = False
        output["root_cause_verified"] = False
        output["case_status"] = "Open"

        output["response_time_seconds"] = round(
            time.perf_counter() - start_time,
            4
        )

        return output
