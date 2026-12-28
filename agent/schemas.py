
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):

    model_config = ConfigDict(extra="forbid")


class Finding(StrictModel):

    statement: str = Field(max_length=250)

    category: Literal[
        "Observed fact",
        "Partner claim",
        "Contract condition"
    ]

    evidence_ids: list[str] = Field(
        min_length=1,
        max_length=3
    )


class Hypothesis(StrictModel):

    cause: str = Field(max_length=100)

    reasoning: str = Field(max_length=250)

    evidence_ids: list[str] = Field(
        min_length=1,
        max_length=3
    )

    verification_required: str = Field(
        max_length=200
    )


class Action(StrictModel):

    owner: Literal[
        "SSP AdOps",
        "DSP Partner",
        "IVT Team",
        "Finance"
    ]

    priority: Literal[
        "High",
        "Medium",
        "Low"
    ]

    action: str = Field(max_length=250)


class InvestigationResult(StrictModel):

    case_id: str

    summary: str = Field(max_length=400)

    findings: list[Finding] = Field(
        min_length=1,
        max_length=3
    )

    hypotheses: list[Hypothesis] = Field(
        max_length=2
    )

    missing_evidence: list[str] = Field(
        max_length=10
    )

    recommended_actions: list[Action] = Field(
        min_length=1,
        max_length=4
    )

    financial_recommendation: Literal[
        "Hold approval",
        "Request supporting evidence",
        "Request revised report",
        "Submit for human review"
    ]


def build_investigation_schema(context):

    schema = InvestigationResult.model_json_schema()

    allowed_ids = sorted({
        "CASE-DATA",
        *[
            record["evidence_id"]
            for record in context["evidence"]
        ]
    })

    for definition in ["Finding", "Hypothesis"]:

        schema["$defs"][definition]["properties"][
            "evidence_ids"
        ]["items"] = {
            "type": "string",
            "enum": allowed_ids
        }

    schema["properties"]["case_id"]["enum"] = [
        context["case"]["case_id"]
    ]

    return schema
