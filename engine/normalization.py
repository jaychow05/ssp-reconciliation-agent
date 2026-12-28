
import pandas as pd
from decimal import Decimal, InvalidOperation


# Standard column mappings

SSP_COLUMN_MAP = {
    "Date": "date",
    "Partner": "partner",
    "Ad Format": "ad_format",
    "Impressions": "impressions",
    "Gross Revenue (USD)": "revenue_usd"
}

DSP_COLUMN_MAP = {
    "report_date": "date",
    "buyer_name": "partner",
    "media_type": "ad_format",
    "billable_imps": "impressions",
    "spend_usd": "revenue_usd"
}


# Standard ad format mappings

AD_FORMAT_MAP = {
    "display": "Display",
    "banner": "Display",
    "video": "Video",
    "native": "Native"
}


STANDARD_COLUMNS = [
    "date",
    "partner",
    "ad_format",
    "impressions",
    "revenue_usd"
]


def parse_revenue(value):

    try:
        amount = Decimal(str(value))

        if not amount.is_finite():
            raise ValueError("Revenue must be finite.")

        if amount < 0:
            raise ValueError(
                "Negative revenue requires review."
            )

        return amount

    except InvalidOperation:
        raise ValueError(
            f"Invalid revenue value: {value}"
        )


def normalize_report(df, column_map, source):

    # Preserve the original report
    df = df.copy()

    # Standardize column names
    df = df.rename(columns=column_map)

    # Select required columns
    df = df[STANDARD_COLUMNS].copy()

    # Validate missing values
    if df.isna().any().any():
        raise ValueError(
            f"{source}: Missing values detected."
        )

    # Normalize dates
    df["date"] = pd.to_datetime(
        df["date"],
        format="%Y-%m-%d",
        errors="raise"
    ).dt.normalize()

    # Normalize partner names
    df["partner"] = (
        df["partner"]
        .astype(str)
        .str.strip()
        .str.casefold()
    )

    if df["partner"].eq("").any():
        raise ValueError("Empty partner name detected.")

    # Normalize ad formats
    df["ad_format"] = (
        df["ad_format"]
        .astype(str)
        .str.strip()
        .str.lower()
        .map(AD_FORMAT_MAP)
    )

    if df["ad_format"].isna().any():
        raise ValueError(
            f"{source}: Unknown ad format detected."
        )

    # Validate impressions
    impressions = pd.to_numeric(
        df["impressions"],
        errors="raise"
    )

    if (
        impressions.isna().any()
        or (impressions < 0).any()
        or (impressions % 1 != 0).any()
    ):
        raise ValueError(
            f"{source}: Invalid impressions detected."
        )

    df["impressions"] = impressions.astype("int64")

    # Validate revenue using decimal precision
    df["revenue_usd"] = (
        df["revenue_usd"].apply(parse_revenue)
    )

    # Check for duplicate reporting keys
    key_columns = [
        "date",
        "partner",
        "ad_format"
    ]

    duplicates = df.duplicated(
        subset=key_columns,
        keep=False
    )

    if duplicates.any():
        raise ValueError(
            f"{source}: Duplicate reporting keys detected."
        )

    # Preserve source information
    df["source"] = source
    df["currency"] = "USD"

    if source == "SSP":
        df["impression_type"] = "SSP reported"
        df["revenue_type"] = "Gross revenue"

    elif source == "DSP":
        df["impression_type"] = "Billable"
        df["revenue_type"] = "DSP spend"

    else:
        raise ValueError(f"Unknown source: {source}")

    # Sort normalized records
    df = df.sort_values(
        key_columns
    ).reset_index(drop=True)

    print(f"\n{source} normalization successful.")
    print(f"Normalized records: {len(df)}")

    return df


def normalize_ssp_report(df):

    return normalize_report(
        df,
        SSP_COLUMN_MAP,
        "SSP"
    )


def normalize_dsp_report(df):

    return normalize_report(
        df,
        DSP_COLUMN_MAP,
        "DSP"
    )
