
from pathlib import Path
import pandas as pd


def load_report(file_path, required_columns):

    file_path = Path(file_path)

    if not file_path.exists():
        raise FileNotFoundError(
            f"Report not found: {file_path}"
        )

    df = pd.read_csv(file_path, dtype=str)

    if df.empty:
        raise ValueError("Report is empty.")

    missing_columns = [
        col for col in required_columns
        if col not in df.columns
    ]

    if missing_columns:
        raise ValueError(
            f"Missing columns: {missing_columns}"
        )

    print(f"Successfully loaded: {file_path.name}")
    print(f"Total records: {len(df)}")

    return df


def load_ssp_report(file_path):

    required_columns = [
        "Date",
        "Partner",
        "Ad Format",
        "Impressions",
        "Gross Revenue (USD)"
    ]

    return load_report(file_path, required_columns)


def load_dsp_report(file_path):

    required_columns = [
        "report_date",
        "buyer_name",
        "media_type",
        "billable_imps",
        "spend_usd"
    ]

    return load_report(file_path, required_columns)
