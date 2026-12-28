
import pandas as pd
import pytest

from decimal import Decimal

from engine.normalization import (
    normalize_dsp_report
)


def sample_dsp_report():

    return pd.DataFrame({
        "report_date": ["2026-11-01"],
        "buyer_name": [" DSP Alpha "],
        "media_type": ["BANNER"],
        "billable_imps": ["1000"],
        "spend_usd": ["10.50"]
    })


def test_column_mapping():

    result = normalize_dsp_report(
        sample_dsp_report()
    )

    assert "revenue_usd" in result.columns
    assert "impressions" in result.columns


def test_ad_format_mapping():

    result = normalize_dsp_report(
        sample_dsp_report()
    )

    assert result.iloc[0]["ad_format"] == "Display"


def test_partner_normalization():

    result = normalize_dsp_report(
        sample_dsp_report()
    )

    assert result.iloc[0]["partner"] == "dsp alpha"


def test_revenue_preservation():

    result = normalize_dsp_report(
        sample_dsp_report()
    )

    assert result.iloc[0]["revenue_usd"] == Decimal("10.50")


def test_duplicate_detection():

    df = sample_dsp_report()
    df = pd.concat([df, df], ignore_index=True)

    with pytest.raises(ValueError):
        normalize_dsp_report(df)


def test_negative_impressions():

    df = sample_dsp_report()
    df["billable_imps"] = "-100"

    with pytest.raises(ValueError):
        normalize_dsp_report(df)


def test_unknown_ad_format():

    df = sample_dsp_report()
    df["media_type"] = "UNKNOWN"

    with pytest.raises(ValueError):
        normalize_dsp_report(df)


def test_missing_values():

    df = sample_dsp_report()
    df["spend_usd"] = None

    with pytest.raises(ValueError):
        normalize_dsp_report(df)
