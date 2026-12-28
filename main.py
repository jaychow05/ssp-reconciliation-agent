
from pathlib import Path

from engine.ingestion import (
    load_ssp_report,
    load_dsp_report
)

from engine.normalization import (
    normalize_ssp_report,
    normalize_dsp_report
)

from engine.reconciliation import (
    build_reconciliation_reports
)

from engine.decomposition import (
    decompose_revenue,
    summarize_decomposition
)

from engine.anomaly_detection import (
    detect_anomalies,
    cluster_anomalies
)


BASE_DIR = Path(__file__).resolve().parent

RAW_DIR = BASE_DIR / "data" / "raw"
PROCESSED_DIR = BASE_DIR / "data" / "processed"

TOLERANCE = 5


def format_percentage(value):

    if value is None:
        return "N/A"

    return f"{value:.2f}%"


def main():

    print("\nSSP RECONCILIATION AGENT")
    print("=" * 60)

    # STEP 1: Ingestion
    ssp_raw = load_ssp_report(
        RAW_DIR / "SSP_sample_Nov2026.csv"
    )

    dsp_raw = load_dsp_report(
        RAW_DIR / "DSP_sample_Nov2026.csv"
    )

    # STEP 2: Normalization
    ssp_df = normalize_ssp_report(ssp_raw)
    dsp_df = normalize_dsp_report(dsp_raw)

    # STEP 3: Reconciliation
    reports = build_reconciliation_reports(
        ssp_df,
        dsp_df,
        tolerance=TOLERANCE
    )

    monthly = reports["monthly"]
    daily = reports["daily"]
    ad_format = reports["ad_format"]
    detail = reports["detail"]

    # STEP 3A: Revenue decomposition

    decomposed = decompose_revenue(detail)

    monthly_decomposition = summarize_decomposition(
        decomposed,
        ["month", "partner"]
    )

    format_decomposition = summarize_decomposition(
        decomposed,
        ["month", "partner", "ad_format"]
    )

    # STEP 3B: Anomaly detection

    flagged_anomalies = detect_anomalies(
        decomposed,
        daily
    )

    # STEP 3C: Case clustering

    cases = cluster_anomalies(
        flagged_anomalies
    )

    # STEP 3D: Calculate case coverage

    total_gap = detail["revenue_gap"].sum()

    case_gap = (
        cases["revenue_gap"].sum()
        if not cases.empty
        else 0
    )

    outside_case_gap = total_gap - case_gap

    # Display decomposition

    print("\nREVENUE DECOMPOSITION")
    print("=" * 60)

    print(
        monthly_decomposition.to_string(
            index=False
        )
    )

    print("\nAD FORMAT DECOMPOSITION")
    print("=" * 60)

    print(
        format_decomposition.to_string(
            index=False
        )
    )

    # Display investigation cases

    print("\nINVESTIGATION CASES")
    print("=" * 60)

    print(f"Total cases: {len(cases)}")

    for _, case in cases.iterrows():

        print(f"\nCase ID: {case['case_id']}")
        print(f"Partner: {case['partner']}")

        print(
            f"Period: "
            f"{case['start_date']:%Y-%m-%d}"
            f" to "
            f"{case['end_date']:%Y-%m-%d}"
        )

        print(f"Formats: {case['ad_formats']}")
        print(f"Type: {case['anomaly_type']}")

        print(
            f"Revenue Gap: "
            f"${case['revenue_gap']:,.2f}"
        )

        print(
            f"Impression Gap: "
            f"{case['impression_gap']:,}"
        )

        print(
            f"Volume Effect: "
            f"${case['volume_effect']:,.2f}"
        )

        print(
            f"Pricing Effect: "
            f"${case['pricing_effect']:,.2f}"
        )

        print(
            f"Root Cause: "
            f"{case['root_cause']}"
        )

        print(
            f"Status: "
            f"{case['case_status']}"
        )

    print("\nCASE COVERAGE")
    print("=" * 60)

    print(f"Total Net Gap: ${total_gap:,.2f}")
    print(f"Net Gap in Cases: ${case_gap:,.2f}")

    print(
        f"Net Gap Outside Cases: "
        f"${outside_case_gap:,.2f}"
    )

    print(
        "Root cause verification: Pending"
    )


    # STEP 4: Monthly reconciliation summary
    print("\nMONTHLY RECONCILIATION")
    print("=" * 60)

    for _, row in monthly.iterrows():

        print(f"\nPartner: {row['partner']}")
        print(f"Month: {row['month']}")

        print(
            f"SSP Revenue: "
            f"${row['ssp_revenue']:,.2f}"
        )

        print(
            f"DSP Revenue: "
            f"${row['dsp_revenue']:,.2f}"
        )

        print(
            f"Revenue Gap: "
            f"${row['revenue_gap']:,.2f}"
        )

        print(
            "Revenue Gap %: "
            f"{format_percentage(row['revenue_gap_pct'])}"
        )

        print(
            f"Absolute Revenue Gap: "
            f"${row['absolute_revenue_gap']:,.2f}"
        )

        print(
            f"SSP Impressions: "
            f"{row['ssp_impressions']:,}"
        )

        print(
            f"DSP Impressions: "
            f"{row['dsp_impressions']:,}"
        )

        print(
            f"Impression Gap: "
            f"{row['impression_gap']:,}"
        )

        print(
            "Impression Gap %: "
            f"{format_percentage(row['impression_gap_pct'])}"
        )

        print(f"Tolerance: {TOLERANCE}%")
        print(f"Missing Records: {row['missing_records']}")
        print(f"Status: {row['status']}")

    # STEP 5: Ad format summary
    print("\nAD FORMAT RECONCILIATION")
    print("=" * 60)

    display_columns = [
        "partner",
        "ad_format",
        "ssp_revenue",
        "dsp_revenue",
        "revenue_gap",
        "revenue_gap_pct",
        "status"
    ]

    print(
        ad_format[display_columns]
        .to_string(index=False)
    )

    # STEP 6: Daily discrepancies requiring review
    flagged_days = daily[
        daily["status"].isin([
            "Investigation required",
            "Missing data",
            "Manual review"
        ])
    ]

    print("\nDAILY DISCREPANCIES REQUIRING REVIEW")
    print("=" * 60)

    print(
        flagged_days[[
            "date",
            "partner",
            "ssp_revenue",
            "dsp_revenue",
            "revenue_gap",
            "revenue_gap_pct",
            "status"
        ]].to_string(index=False)
    )

    print(
        f"\nFlagged partner-days: "
        f"{len(flagged_days)}"
    )

    # STEP 7: Save all reports
    PROCESSED_DIR.mkdir(
        parents=True,
        exist_ok=True
    )

    ssp_df.to_csv(
        PROCESSED_DIR / "ssp_normalized.csv",
        index=False
    )

    dsp_df.to_csv(
        PROCESSED_DIR / "dsp_normalized.csv",
        index=False
    )

    for name, report in reports.items():

        output_path = (
            PROCESSED_DIR
            / f"reconciliation_{name}.csv"
        )

        report.to_csv(
            output_path,
            index=False
        )

        print(f"Saved: {output_path.name}")

    
    # Save decomposition and investigation reports

    new_reports = {
        "revenue_decomposition_detail": decomposed,
        "revenue_decomposition_monthly": monthly_decomposition,
        "revenue_decomposition_ad_format": format_decomposition,
        "flagged_anomalies": flagged_anomalies,
        "investigation_cases": cases
    }

    for name, report in new_reports.items():

        output_path = (
            PROCESSED_DIR / f"{name}.csv"
        )

        report.to_csv(
            output_path,
            index=False
        )

        print(f"Saved: {output_path.name}")

    print("\nReconciliation completed successfully.")


if __name__ == "__main__":
    main()
