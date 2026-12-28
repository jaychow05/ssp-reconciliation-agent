
from decimal import Decimal

import pandas as pd
import pytest

from engine.reconciliation import (
    build_reconciliation_reports,
    reconcile_reports,
    classify_discrepancy,
    safe_percentage,
    calculate_ecpm
)


def sample_report(
    revenue="100000",
    impressions=10000000,
    date="2026-11-01"
):

    return pd.DataFrame({
        "date": [pd.Timestamp(date)],
        "partner": ["dsp alpha"],
        "ad_format": ["Video"],
        "impressions": [impressions],
        "revenue_usd": [Decimal(revenue)]
    })


def test_revenue_discrepancy():

    ssp = sample_report("50000")
    dsp = sample_report("43000")

    result = reconcile_reports(ssp, dsp)

    assert result.iloc[0]["revenue_gap"] == Decimal("7000")
    assert result.iloc[0]["revenue_gap_pct"] == Decimal("14")


def test_impression_discrepancy():

    ssp = sample_report(
        impressions=12750000
    )

    dsp = sample_report(
        impressions=11710000
    )

    result = reconcile_reports(ssp, dsp)

    assert result.iloc[0]["impression_gap"] == 1040000


def test_ecpm_calculation():

    assert calculate_ecpm(
        Decimal("1000"),
        100000
    ) == Decimal("10")


def test_within_tolerance():

    status = classify_discrepancy(
        Decimal("4000"),
        Decimal("4"),
        0
    )

    assert status == "Within tolerance"


def test_exact_tolerance():

    status = classify_discrepancy(
        Decimal("5000"),
        Decimal("5"),
        0
    )

    assert status == "Within tolerance"


def test_above_tolerance():

    status = classify_discrepancy(
        Decimal("7000"),
        Decimal("7"),
        0
    )

    assert status == "Investigation required"


def test_negative_discrepancy():

    status = classify_discrepancy(
        Decimal("-7000"),
        Decimal("-7"),
        0
    )

    assert status == "Investigation required"


def test_missing_dsp_record():

    ssp = sample_report()
    dsp = sample_report().iloc[0:0]

    result = reconcile_reports(ssp, dsp)

    assert result.iloc[0]["status"] == "Missing data"
    assert result.iloc[0]["match_status"] == "Missing DSP record"


def test_missing_ssp_record():

    ssp = sample_report().iloc[0:0]
    dsp = sample_report()

    result = reconcile_reports(ssp, dsp)

    assert result.iloc[0]["status"] == "Missing data"
    assert result.iloc[0]["match_status"] == "Missing SSP record"


def test_zero_denominator():

    assert safe_percentage(
        Decimal("100"),
        Decimal("0")
    ) is None

    assert calculate_ecpm(
        Decimal("100"),
        0
    ) is None


def test_exact_match():

    ssp = sample_report()
    dsp = sample_report()

    result = reconcile_reports(ssp, dsp)

    assert result.iloc[0]["status"] == "Matched"


def test_offsetting_discrepancies():

    ssp = pd.concat([
        sample_report("1000", date="2026-11-01"),
        sample_report("1000", date="2026-11-02")
    ], ignore_index=True)

    dsp = pd.concat([
        sample_report("800", date="2026-11-01"),
        sample_report("1200", date="2026-11-02")
    ], ignore_index=True)

    reports = build_reconciliation_reports(
        ssp,
        dsp
    )

    monthly = reports["monthly"].iloc[0]

    assert monthly["revenue_gap"] == Decimal("0")
    assert monthly["absolute_revenue_gap"] == Decimal("400")
    assert monthly["revenue_shortfall"] == Decimal("200")
    assert monthly["revenue_excess"] == Decimal("200")


def test_duplicate_keys():

    ssp = sample_report()

    dsp = pd.concat([
        sample_report(),
        sample_report()
    ], ignore_index=True)

    with pytest.raises(pd.errors.MergeError):
        reconcile_reports(ssp, dsp)


def test_missing_data_in_monthly_summary():

    ssp = pd.concat([
        sample_report("1000", date="2026-11-01"),
        sample_report("1000", date="2026-11-02")
    ], ignore_index=True)

    dsp = sample_report(
        "2000",
        date="2026-11-01"
    )

    reports = build_reconciliation_reports(
        ssp,
        dsp
    )

    monthly = reports["monthly"].iloc[0]

    assert monthly["revenue_gap"] == Decimal("0")
    assert monthly["missing_records"] == 1
    assert monthly["status"] == "Missing data"


def test_multiple_months():

    ssp = pd.concat([
        sample_report(date="2026-11-01"),
        sample_report(date="2026-12-01")
    ], ignore_index=True)

    dsp = ssp.copy()

    reports = build_reconciliation_reports(
        ssp,
        dsp
    )

    assert len(reports["monthly"]) == 2
