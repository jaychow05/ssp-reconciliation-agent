
from decimal import Decimal, ROUND_HALF_UP

import pandas as pd


ZERO = Decimal("0")
CENT = Decimal("0.01")


def to_decimal(value):

    return Decimal(str(value))


def round_money(value):

    return value.quantize(
        CENT,
        rounding=ROUND_HALF_UP
    )


def decompose_row(row):

    ssp_revenue = to_decimal(row["ssp_revenue"])
    dsp_revenue = to_decimal(row["dsp_revenue"])

    ssp_impressions = to_decimal(
        row["ssp_impressions"]
    )

    dsp_impressions = to_decimal(
        row["dsp_impressions"]
    )

    revenue_gap = ssp_revenue - dsp_revenue

    # Missing data cannot be reliably decomposed
    if row["missing_records"] > 0:

        return {
            "volume_effect": ZERO,
            "pricing_effect": ZERO,
            "unallocated_effect": revenue_gap,
            "decomposition_status": "Missing data"
        }

    # CPM comparison requires positive impressions
    if (
        ssp_impressions == 0
        or dsp_impressions == 0
    ):

        return {
            "volume_effect": ZERO,
            "pricing_effect": ZERO,
            "unallocated_effect": revenue_gap,
            "decomposition_status": "Insufficient impressions"
        }

    # Revenue per impression
    ssp_rate = ssp_revenue / ssp_impressions

    # Calculate volume effect
    volume_effect = (
        ssp_impressions - dsp_impressions
    ) * ssp_rate

    volume_effect = round_money(volume_effect)

    # Calculate pricing effect as the remainder
    # to preserve the exact financial identity
    pricing_effect = revenue_gap - volume_effect

    return {
        "volume_effect": volume_effect,
        "pricing_effect": pricing_effect,
        "unallocated_effect": ZERO,
        "decomposition_status": "Decomposed"
    }


def decompose_revenue(detail_df):

    result = detail_df.copy()

    columns = [
        "volume_effect",
        "pricing_effect",
        "unallocated_effect",
        "decomposition_status"
    ]

    decomposition = pd.DataFrame(
        [
            decompose_row(row)
            for _, row in result.iterrows()
        ],
        index=result.index,
        columns=columns
    )

    result = pd.concat(
        [result, decomposition],
        axis=1
    )

    # Verify that all financial effects balance
    for _, row in result.iterrows():

        total_effect = (
            row["volume_effect"]
            + row["pricing_effect"]
            + row["unallocated_effect"]
        )

        if total_effect != row["revenue_gap"]:

            raise ValueError(
                "Revenue decomposition does not balance."
            )

    return result


def summarize_decomposition(
    detail_df,
    group_columns
):

    summary = (
        detail_df
        .groupby(group_columns, as_index=False)
        .agg({
            "ssp_revenue": "sum",
            "dsp_revenue": "sum",
            "revenue_gap": "sum",
            "volume_effect": "sum",
            "pricing_effect": "sum",
            "unallocated_effect": "sum"
        })
    )

    return summary
