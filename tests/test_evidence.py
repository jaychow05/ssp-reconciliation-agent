
import json
from pathlib import Path

import pytest

from agent.evidence import EvidenceStore

from agent.tools import (
    get_case_evidence,
    check_evidence_gaps,
    compare_financial_claims,
    build_investigation_context
)


BASE_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture
def store():

    return EvidenceStore(
        BASE_DIR / "data" / "synthetic"
    )


def video_case():

    return {
        "case_id": "REC-001",
        "partner": "dsp alpha",
        "start_date": "2026-11-12",
        "end_date": "2026-11-16",
        "ad_formats": "Video",
        "revenue_gap": "5000"
    }


def cross_format_case():

    return {
        "case_id": "REC-002",
        "partner": "dsp alpha",
        "start_date": "2026-11-21",
        "end_date": "2026-11-22",
        "ad_formats": "Display, Native, Video",
        "revenue_gap": "2000"
    }


def test_evidence_loading(store):

    assert len(store.records) == 4


def test_video_case_evidence(store):

    evidence = get_case_evidence(
        video_case(),
        store
    )

    ids = {
        record["evidence_id"]
        for record in evidence
    }

    assert ids == {
        "CONTRACT-001",
        "IVT-001",
        "EMAIL-001"
    }


def test_cross_format_evidence(store):

    evidence = get_case_evidence(
        cross_format_case(),
        store
    )

    ids = {
        record["evidence_id"]
        for record in evidence
    }

    assert ids == {
        "CONTRACT-001",
        "EMAIL-002"
    }


def test_partner_isolation(store):

    case = video_case()
    case["partner"] = "dsp beta"

    evidence = get_case_evidence(
        case,
        store
    )

    assert evidence == []


def test_date_filtering(store):

    case = video_case()

    case["start_date"] = "2026-11-01"
    case["end_date"] = "2026-11-02"

    evidence = get_case_evidence(
        case,
        store
    )

    assert len(evidence) == 1

    assert (
        evidence[0]["evidence_type"]
        == "contract"
    )


def test_format_filtering(store):

    case = video_case()
    case["ad_formats"] = "Display"

    evidence = get_case_evidence(
        case,
        store
    )

    assert len(evidence) == 1

    assert (
        evidence[0]["evidence_type"]
        == "contract"
    )


def test_missing_ivt_verification(store):

    case = video_case()

    evidence = get_case_evidence(
        case,
        store
    )

    missing = check_evidence_gaps(
        case,
        evidence
    )

    assert (
        "Independent IVT verification"
        in missing
    )


def test_missing_revised_report(store):

    case = cross_format_case()

    evidence = get_case_evidence(
        case,
        store
    )

    missing = check_evidence_gaps(
        case,
        evidence
    )

    assert "Revised DSP report" in missing


def test_matching_claim_not_approved(store):

    case = video_case()

    evidence = get_case_evidence(
        case,
        store
    )

    claims = compare_financial_claims(
        case,
        evidence
    )

    assert len(claims) == 2

    for claim in claims:

        assert claim["amount_matches"] is True

        assert (
            claim["financially_approved"]
            is False
        )


def test_no_automatic_resolution(store):

    context = build_investigation_context(
        video_case(),
        store
    )

    assert context["root_cause_verified"] is False

    assert context["financial_approval"] is False


def test_missing_evidence(store):

    case = video_case()
    case["partner"] = "unknown partner"

    context = build_investigation_context(
        case,
        store
    )

    assert context["evidence"] == []

    assert (
        "Applicable partner contract"
        in context["missing_evidence"]
    )


def test_duplicate_evidence_id(tmp_path):

    source = BASE_DIR / "data" / "synthetic"

    for filename in [
        "partner_contracts.json",
        "ivt_evidence.json",
        "partner_responses.json"
    ]:

        data = json.loads(
            (source / filename).read_text(
                encoding="utf-8"
            )
        )

        if filename == "ivt_evidence.json":

            data.append(data[0].copy())

        (tmp_path / filename).write_text(
            json.dumps(data),
            encoding="utf-8"
        )

    with pytest.raises(
        ValueError,
        match="Duplicate evidence ID"
    ):

        EvidenceStore(tmp_path)
