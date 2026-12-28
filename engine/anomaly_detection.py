
from decimal import Decimal

import pandas as pd


ZERO = Decimal("0")

REVIEW_STATUSES = {
    "Investigation required",
    "Missing data",
    "Manual review"
}


def discrepancy_direction(row):

    if row["missing_records"] > 0:

        return row["match_status"]

    if row["revenue_gap"] > ZERO:

        return "SSP higher"

    if row["revenue_gap"] < ZERO:

        return "DSP higher"

    return "No revenue gap"


def detect_anomalies(detail_df, daily_df):

    detail = detail_df.copy()

    detail["anomaly_reason"] = detail["status"].apply(
        lambda status: status
        if status in REVIEW_STATUSES
        else ""
    )

    # Identify individually flagged rows
    flagged = detail[
        detail["status"].isin(REVIEW_STATUSES)
    ].copy()

    # Identify flagged partner-days
    flagged_days = daily_df[
        daily_df["status"].isin(REVIEW_STATUSES)
    ][["date", "partner"]]

    # Find partner-days already represented
    covered_days = flagged[
        ["date", "partner"]
    ].drop_duplicates()

    uncovered_days = flagged_days.merge(
        covered_days,
        on=["date", "partner"],
        how="left",
        indicator=True
    )

    uncovered_days = uncovered_days[
        uncovered_days["_merge"] == "left_only"
    ][["date", "partner"]]

    # Include contributing rows when a partner-day
    # is flagged but no individual row is flagged
    additional = detail.merge(
        uncovered_days,
        on=["date", "partner"],
        how="inner"
    )

    additional = additional[
        additional["revenue_gap"] != ZERO
    ].copy()

    additional["anomaly_reason"] = (
        "Partner-day discrepancy"
    )

    
    flagged = pd.concat(
        [flagged, additional],
        ignore_index=True
    )

    # Handle scenarios with no anomalies
    if flagged.empty:

        flagged["direction"] = pd.Series(
            dtype="object"
        )

        return flagged.reset_index(drop=True)

    flagged["direction"] = flagged.apply(
        discrepancy_direction,
        axis=1
    )


    return flagged.sort_values(
        ["partner", "date", "ad_format"]
    ).reset_index(drop=True)


def create_case(rows):

    formats = sorted(
        rows["ad_format"].unique()
    )

    start_date = rows["date"].min()
    end_date = rows["date"].max()

    revenue_gap = rows["revenue_gap"].sum()

    volume_effect = rows["volume_effect"].sum()
    pricing_effect = rows["pricing_effect"].sum()

    unallocated_effect = (
        rows["unallocated_effect"].sum()
    )

    missing_records = int(
        rows["missing_records"].sum()
    )

    if missing_records > 0:

        anomaly_type = "Missing reporting data"

    elif len(formats) > 1:

        anomaly_type = "Cross-format anomaly"

    elif (
        abs(volume_effect)
        > abs(pricing_effect)
        and unallocated_effect == ZERO
    ):

        anomaly_type = (
            f"{formats[0]} impression volume anomaly"
        )

    elif (
        abs(pricing_effect)
        > abs(volume_effect)
        and unallocated_effect == ZERO
    ):

        anomaly_type = (
            f"{formats[0]} effective CPM anomaly"
        )

    else:

        anomaly_type = (
            f"{formats[0]} revenue anomaly"
        )

    return {
        "partner": rows["partner"].iloc[0],
        "month": rows["month"].iloc[0],
        "start_date": start_date,
        "end_date": end_date,
        "ad_formats": ", ".join(formats),
        "affected_days": rows["date"].nunique(),
        "affected_records": len(rows),
        "anomaly_type": anomaly_type,
        "direction": rows["direction"].iloc[0],
        "ssp_revenue": rows["ssp_revenue"].sum(),
        "dsp_revenue": rows["dsp_revenue"].sum(),
        "revenue_gap": revenue_gap,
        "absolute_revenue_gap": (
            rows["absolute_revenue_gap"].sum()
        ),
        "impression_gap": (
            rows["impression_gap"].sum()
        ),
        "volume_effect": volume_effect,
        "pricing_effect": pricing_effect,
        "unallocated_effect": unallocated_effect,
        "missing_records": missing_records,
        "root_cause": "Unverified",
        "case_status": "Open",
        "financial_status": "Pending review"
    }


CASE_COLUMNS = [
    "case_id",
    "partner",
    "month",
    "start_date",
    "end_date",
    "ad_formats",
    "affected_days",
    "affected_records",
    "anomaly_type",
    "direction",
    "ssp_revenue",
    "dsp_revenue",
    "revenue_gap",
    "absolute_revenue_gap",
    "impression_gap",
    "volume_effect",
    "pricing_effect",
    "unallocated_effect",
    "missing_records",
    "root_cause",
    "case_status",
    "financial_status"
]


def cluster_anomalies(flagged_df):

    if flagged_df.empty:

        return pd.DataFrame(
            columns=CASE_COLUMNS
        )

    cases = []

    grouped = flagged_df.groupby(
        ["partner", "month", "direction"]
    )

    for _, partner_rows in grouped:

        current_cluster = []

        previous_date = None
        previous_formats = None

        for date, day_rows in partner_rows.groupby(
            "date",
            sort=True
        ):

            formats = tuple(
                sorted(
                    day_rows["ad_format"].unique()
                )
            )

            consecutive = (
                previous_date is not None
                and (date - previous_date).days == 1
            )

            same_formats = (
                formats == previous_formats
            )

            # Start a new case when the pattern changes
            if current_cluster and not (
                consecutive and same_formats
            ):

                cases.append(
                    create_case(
                        pd.concat(
                            current_cluster,
                            ignore_index=True
                        )
                    )
                )

                current_cluster = []

            current_cluster.append(day_rows)

            previous_date = date
            previous_formats = formats

        # Save the final cluster
        if current_cluster:

            cases.append(
                create_case(
                    pd.concat(
                        current_cluster,
                        ignore_index=True
                    )
                )
            )

    result = pd.DataFrame(cases)

    # Prioritize cases by absolute financial impact
    result = result.sort_values(
        [
            "absolute_revenue_gap",
            "partner",
            "start_date"
        ],
        ascending=[False, True, True]
    ).reset_index(drop=True)

    result["case_id"] = [
        f"REC-{i:03d}"
        for i in range(1, len(result) + 1)
    ]

    return result[CASE_COLUMNS]
