
from decimal import Decimal

import pandas as pd


ZERO = Decimal("0")
HUNDRED = Decimal("100")
THOUSAND = Decimal("1000")

DEFAULT_TOLERANCE = Decimal("5")

MATCH_KEYS = [
    "date",
    "partner",
    "ad_format"
]


def safe_percentage(difference, base):

    if base == 0:
        return None

    return (
        Decimal(str(difference))
        / Decimal(str(base))
        * HUNDRED
    )


def calculate_ecpm(revenue, impressions):

    if impressions == 0:
        return None

    return (
        Decimal(str(revenue))
        / Decimal(str(impressions))
        * THOUSAND
    )


def classify_discrepancy(
    revenue_gap,
    revenue_gap_pct,
    missing_records,
    tolerance=DEFAULT_TOLERANCE
):

    if missing_records > 0:
        return "Missing data"

    if revenue_gap == ZERO:
        return "Matched"

    if revenue_gap_pct is None:
        return "Manual review"

    if abs(revenue_gap_pct) <= tolerance:
        return "Within tolerance"

    return "Investigation required"


def calculate_metrics(
    df,
    tolerance=DEFAULT_TOLERANCE
):

    df = df.copy()

    # Revenue discrepancy
    df["revenue_gap"] = (
        df["ssp_revenue"] - df["dsp_revenue"]
    )

    df["revenue_gap_pct"] = pd.Series(
        [
            safe_percentage(gap, base)
            for gap, base in zip(
                df["revenue_gap"],
                df["ssp_revenue"]
            )
        ],
        index=df.index,
        dtype=object
    )

    # Impression discrepancy
    df["impression_gap"] = (
        df["ssp_impressions"]
        - df["dsp_impressions"]
    )

    df["impression_gap_pct"] = pd.Series(
        [
            safe_percentage(gap, base)
            for gap, base in zip(
                df["impression_gap"],
                df["ssp_impressions"]
            )
        ],
        index=df.index,
        dtype=object
    )

    # SSP eCPM
    df["ssp_ecpm"] = pd.Series(
        [
            calculate_ecpm(revenue, impressions)
            for revenue, impressions in zip(
                df["ssp_revenue"],
                df["ssp_impressions"]
            )
        ],
        index=df.index,
        dtype=object
    )

    # DSP eCPM
    df["dsp_ecpm"] = pd.Series(
        [
            calculate_ecpm(revenue, impressions)
            for revenue, impressions in zip(
                df["dsp_revenue"],
                df["dsp_impressions"]
            )
        ],
        index=df.index,
        dtype=object
    )

    # eCPM difference
    df["ecpm_gap"] = pd.Series(
        [
            ssp - dsp
            if ssp is not None and dsp is not None
            else None
            for ssp, dsp in zip(
                df["ssp_ecpm"],
                df["dsp_ecpm"]
            )
        ],
        index=df.index,
        dtype=object
    )

    # Operational reconciliation status
    df["status"] = [
        classify_discrepancy(
            gap,
            pct,
            missing,
            tolerance
        )
        for gap, pct, missing in zip(
            df["revenue_gap"],
            df["revenue_gap_pct"],
            df["missing_records"]
        )
    ]

    return df


def reconcile_reports(
    ssp_df,
    dsp_df,
    tolerance=DEFAULT_TOLERANCE
):

    tolerance = Decimal(str(tolerance))

    if not tolerance.is_finite() or tolerance < 0:
        raise ValueError("Invalid tolerance.")

    # Select required SSP columns
    ssp = ssp_df[
        MATCH_KEYS + [
            "impressions",
            "revenue_usd"
        ]
    ].copy()

    # Select required DSP columns
    dsp = dsp_df[
        MATCH_KEYS + [
            "impressions",
            "revenue_usd"
        ]
    ].copy()

    # Rename metrics before joining
    ssp = ssp.rename(columns={
        "impressions": "ssp_impressions",
        "revenue_usd": "ssp_revenue"
    })

    dsp = dsp.rename(columns={
        "impressions": "dsp_impressions",
        "revenue_usd": "dsp_revenue"
    })

    # Retain matched and unmatched records
    merged = pd.merge(
        ssp,
        dsp,
        on=MATCH_KEYS,
        how="outer",
        indicator=True,
        validate="one_to_one"
    )

    # Preserve matching information
    merged["match_status"] = (
        merged["_merge"]
        .astype(str)
        .map({
            "both": "Matched record",
            "left_only": "Missing DSP record",
            "right_only": "Missing SSP record"
        })
    )

    merged["missing_records"] = (
        merged["_merge"] != "both"
    ).astype(int)

    merged = merged.drop(columns="_merge")

    # Use zero for missing-side arithmetic only.
    # Missing records remain explicitly flagged.
    for column in [
        "ssp_revenue",
        "dsp_revenue"
    ]:
        merged[column] = merged[column].apply(
            lambda value: ZERO
            if pd.isna(value)
            else Decimal(str(value))
        )

    for column in [
        "ssp_impressions",
        "dsp_impressions"
    ]:
        merged[column] = (
            merged[column]
            .fillna(0)
            .astype("int64")
        )

    # Keep each reporting month separate
    merged["month"] = (
        merged["date"]
        .dt.to_period("M")
        .astype(str)
    )

    # Calculate row-level metrics
    merged = calculate_metrics(
        merged,
        tolerance
    )

    # Preserve absolute row-level discrepancies
    merged["absolute_revenue_gap"] = (
        merged["revenue_gap"].abs()
    )

    merged["absolute_impression_gap"] = (
        merged["impression_gap"].abs()
    )

    # Track revenue shortfalls and excesses separately
    merged["revenue_shortfall"] = (
        merged["revenue_gap"]
        .apply(lambda gap: max(gap, ZERO))
    )

    merged["revenue_excess"] = (
        merged["revenue_gap"]
        .apply(lambda gap: max(-gap, ZERO))
    )

    return merged.sort_values(
        MATCH_KEYS
    ).reset_index(drop=True)


def aggregate_reconciliation(
    detail_df,
    group_columns,
    tolerance=DEFAULT_TOLERANCE
):

    tolerance = Decimal(str(tolerance))

    summary = (
        detail_df
        .groupby(group_columns, as_index=False)
        .agg({
            "ssp_revenue": "sum",
            "dsp_revenue": "sum",
            "ssp_impressions": "sum",
            "dsp_impressions": "sum",
            "absolute_revenue_gap": "sum",
            "absolute_impression_gap": "sum",
            "revenue_shortfall": "sum",
            "revenue_excess": "sum",
            "missing_records": "sum"
        })
    )

    # Recalculate percentages using aggregated totals.
    # Never average row-level discrepancy percentages.
    summary = calculate_metrics(
        summary,
        tolerance
    )

    return summary


def build_reconciliation_reports(
    ssp_df,
    dsp_df,
    tolerance=DEFAULT_TOLERANCE
):

    detail = reconcile_reports(
        ssp_df,
        dsp_df,
        tolerance
    )

    monthly = aggregate_reconciliation(
        detail,
        ["month", "partner"],
        tolerance
    )

    daily = aggregate_reconciliation(
        detail,
        ["date", "partner"],
        tolerance
    )

    ad_format = aggregate_reconciliation(
        detail,
        ["month", "partner", "ad_format"],
        tolerance
    )

    return {
        "monthly": monthly,
        "daily": daily,
        "ad_format": ad_format,
        "detail": detail
    }
