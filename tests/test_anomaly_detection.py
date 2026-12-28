
from decimal import Decimal

import pandas as pd

from engine.reconciliation import (
    build_reconciliation_reports
)

from engine.decomposition import (
    decompose_revenue
)

from engine.anomaly_detection import (
    detect_anomalies,
    cluster_anomalies
)


def make_report(records):

    df = pd.DataFrame(
        records,
        columns=[
            "date",
            "partner",
            "ad_format",
            "impressions",
            "revenue_usd"
        ]
    )

    df["date"] = pd.to_datetime(df["date"])

    df["revenue_usd"] = (
        df["revenue_usd"]
        .apply(lambda x: Decimal(str(x)))
    )

    return df


def run_pipeline(ssp_records, dsp_records):

    ssp = make_report(ssp_records)
    dsp = make_report(dsp_records)

    reports = build_reconciliation_reports(
        ssp,
        dsp
    )

    decomposed = decompose_revenue(
        reports["detail"]
    )

    flagged = detect_anomalies(
        decomposed,
        reports["daily"]
    )

    return cluster_anomalies(flagged)


def test_consecutive_days_grouped():

    ssp = [
        ["2026-11-01", "alpha", "Video", 100000, 1000],
        ["2026-11-02", "alpha", "Video", 100000, 1000]
    ]

    dsp = [
        ["2026-11-01", "alpha", "Video", 80000, 800],
        ["2026-11-02", "alpha", "Video", 80000, 800]
    ]

    cases = run_pipeline(ssp, dsp)

    assert len(cases) == 1
    assert cases.iloc[0]["affected_days"] == 2
    assert cases.iloc[0]["revenue_gap"] == Decimal("400")


def test_nonconsecutive_days_separated():

    ssp = [
        ["2026-11-01", "alpha", "Video", 100000, 1000],
        ["2026-11-03", "alpha", "Video", 100000, 1000]
    ]

    dsp = [
        ["2026-11-01", "alpha", "Video", 80000, 800],
        ["2026-11-03", "alpha", "Video", 80000, 800]
    ]

    cases = run_pipeline(ssp, dsp)

    assert len(cases) == 2


def test_cross_format_anomaly():

    ssp = [
        ["2026-11-01", "alpha", "Video", 100000, 1000],
        ["2026-11-01", "alpha", "Display", 100000, 200]
    ]

    dsp = [
        ["2026-11-01", "alpha", "Video", 80000, 800],
        ["2026-11-01", "alpha", "Display", 80000, 160]
    ]

    cases = run_pipeline(ssp, dsp)

    assert len(cases) == 1

    assert (
        cases.iloc[0]["anomaly_type"]
        == "Cross-format anomaly"
    )


def test_within_tolerance_no_case():

    ssp = [
        ["2026-11-01", "alpha", "Video", 100000, 1000]
    ]

    dsp = [
        ["2026-11-01", "alpha", "Video", 98000, 980]
    ]

    cases = run_pipeline(ssp, dsp)

    assert cases.empty


def test_different_partners_separated():

    ssp = [
        ["2026-11-01", "alpha", "Video", 100000, 1000],
        ["2026-11-01", "beta", "Video", 100000, 1000]
    ]

    dsp = [
        ["2026-11-01", "alpha", "Video", 80000, 800],
        ["2026-11-01", "beta", "Video", 80000, 800]
    ]

    cases = run_pipeline(ssp, dsp)

    assert len(cases) == 2


def test_opposite_directions_separated():

    ssp = [
        ["2026-11-01", "alpha", "Video", 100000, 1000],
        ["2026-11-02", "alpha", "Video", 100000, 1000]
    ]

    dsp = [
        ["2026-11-01", "alpha", "Video", 80000, 800],
        ["2026-11-02", "alpha", "Video", 120000, 1200]
    ]

    cases = run_pipeline(ssp, dsp)

    assert len(cases) == 2


def test_root_cause_not_invented():

    ssp = [
        ["2026-11-01", "alpha", "Video", 100000, 1000]
    ]

    dsp = [
        ["2026-11-01", "alpha", "Video", 80000, 800]
    ]

    cases = run_pipeline(ssp, dsp)

    assert cases.iloc[0]["root_cause"] == "Unverified"

    assert (
        cases.iloc[0]["financial_status"]
        == "Pending review"
    )


def test_missing_record_creates_case():

    ssp = [
        ["2026-11-01", "alpha", "Video", 100000, 1000],
        ["2026-11-02", "alpha", "Video", 100000, 1000]
    ]

    dsp = [
        ["2026-11-01", "alpha", "Video", 100000, 1000]
    ]

    cases = run_pipeline(ssp, dsp)

    assert len(cases) == 1

    assert (
        cases.iloc[0]["anomaly_type"]
        == "Missing reporting data"
    )


def test_month_boundary():

    ssp = [
        ["2026-11-30", "alpha", "Video", 100000, 1000],
        ["2026-12-01", "alpha", "Video", 100000, 1000]
    ]

    dsp = [
        ["2026-11-30", "alpha", "Video", 80000, 800],
        ["2026-12-01", "alpha", "Video", 80000, 800]
    ]

    cases = run_pipeline(ssp, dsp)

    assert len(cases) == 2


def test_case_financial_coverage():

    ssp = [
        ["2026-11-01", "alpha", "Video", 100000, 1000],
        ["2026-11-02", "alpha", "Video", 100000, 1000]
    ]

    dsp = [
        ["2026-11-01", "alpha", "Video", 80000, 800],
        ["2026-11-02", "alpha", "Video", 99000, 990]
    ]

    cases = run_pipeline(ssp, dsp)

    assert cases["revenue_gap"].sum() == Decimal("200")

    total_gap = Decimal("210")

    assert (
        total_gap - cases["revenue_gap"].sum()
        == Decimal("10")
    )
