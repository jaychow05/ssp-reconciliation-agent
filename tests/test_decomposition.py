
from decimal import Decimal

import pandas as pd

from engine.decomposition import (
    decompose_revenue
)


def sample_row(
    ssp_revenue="50000",
    dsp_revenue="42000",
    ssp_impressions=10000000,
    dsp_impressions=9000000,
    missing_records=0
):

    return pd.DataFrame({
        "ssp_revenue": [
            Decimal(ssp_revenue)
        ],
        "dsp_revenue": [
            Decimal(dsp_revenue)
        ],
        "ssp_impressions": [
            ssp_impressions
        ],
        "dsp_impressions": [
            dsp_impressions
        ],
        "revenue_gap": [
            Decimal(ssp_revenue)
            - Decimal(dsp_revenue)
        ],
        "missing_records": [
            missing_records
        ]
    })


def test_combined_effect():

    result = decompose_revenue(
        sample_row()
    ).iloc[0]

    assert result["volume_effect"] == Decimal("5000")
    assert result["pricing_effect"] == Decimal("3000")


def test_volume_only():

    result = decompose_revenue(
        sample_row(dsp_revenue="45000")
    ).iloc[0]

    assert result["volume_effect"] == Decimal("5000")
    assert result["pricing_effect"] == Decimal("0")


def test_pricing_only():

    result = decompose_revenue(
        sample_row(
            dsp_impressions=10000000
        )
    ).iloc[0]

    assert result["volume_effect"] == Decimal("0")
    assert result["pricing_effect"] == Decimal("8000")


def test_missing_records():

    result = decompose_revenue(
        sample_row(missing_records=1)
    ).iloc[0]

    assert result["unallocated_effect"] == Decimal("8000")
    assert result["volume_effect"] == Decimal("0")


def test_zero_impressions():

    result = decompose_revenue(
        sample_row(dsp_impressions=0)
    ).iloc[0]

    assert result["unallocated_effect"] == Decimal("8000")


def test_financial_identity():

    result = decompose_revenue(
        sample_row(
            ssp_revenue="123.45",
            dsp_revenue="101.23",
            ssp_impressions=12345,
            dsp_impressions=10111
        )
    ).iloc[0]

    total = (
        result["volume_effect"]
        + result["pricing_effect"]
        + result["unallocated_effect"]
    )

    assert total == result["revenue_gap"]


def test_negative_revenue_gap():

    result = decompose_revenue(
        sample_row(
            dsp_revenue="55000",
            dsp_impressions=11000000
        )
    ).iloc[0]

    assert result["volume_effect"] == Decimal("-5000")
    assert result["pricing_effect"] == Decimal("0")


def test_exact_match():

    result = decompose_revenue(
        sample_row(
            dsp_revenue="50000",
            dsp_impressions=10000000
        )
    ).iloc[0]

    assert result["volume_effect"] == Decimal("0")
    assert result["pricing_effect"] == Decimal("0")
