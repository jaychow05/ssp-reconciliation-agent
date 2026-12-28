
import csv
import json
import shutil

from pathlib import Path

import pytest

from finance.ledger import FinancialLedger

from finance.verification import (
    create_revised_sample,
    verify_case,
    record_verification,
    REVISED_FILENAME
)

from run_finance import (
    seed_demo,
    PERIOD_ID
)


BASE_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture
def workspace(tmp_path):

    root = tmp_path / "workspace"

    raw = root / "data" / "raw"
    processed = root / "data" / "processed"
    synthetic = root / "data" / "synthetic"

    for folder in [raw, processed, synthetic]:

        folder.mkdir(
            parents=True,
            exist_ok=True
        )

    for filename in [
        "SSP_sample_Nov2026.csv",
        "DSP_sample_Nov2026.csv"
    ]:

        shutil.copy2(
            BASE_DIR / "data" / "raw" / filename,
            raw / filename
        )

    shutil.copy2(
        BASE_DIR
        / "data"
        / "processed"
        / "investigation_cases.csv",
        processed / "investigation_cases.csv"
    )

    for filename in [
        "partner_contracts.json",
        "ivt_evidence.json",
        "partner_responses.json",
        "ivt_verification.json"
    ]:

        shutil.copy2(
            BASE_DIR / "data" / "synthetic" / filename,
            synthetic / filename
        )

    ledger = FinancialLedger(
        tmp_path / "test_verification.db"
    )

    seed_demo(ledger)

    create_revised_sample(root)

    return root, ledger


def check_case(workspace, case_id):

    root, ledger = workspace

    return verify_case(
        ledger,
        PERIOD_ID,
        case_id,
        root
    )


def read_csv_rows(path):

    with path.open(
        "r",
        encoding="utf-8-sig",
        newline=""
    ) as file:

        reader = csv.DictReader(file)

        return reader.fieldnames, list(reader)


def write_csv_rows(path, fields, rows):

    with path.open(
        "w",
        encoding="utf-8",
        newline=""
    ) as file:

        writer = csv.DictWriter(
            file,
            fieldnames=fields
        )

        writer.writeheader()
        writer.writerows(rows)


def test_ivt_amount_verified(workspace):

    report = check_case(
        workspace, "REC-001"
    )

    assert report["verification_checks"] == "PASSED"

    assert (
        report["details"]["verified_amount_usd"]
        == "5000.00"
    )

    assert (
        report["details"]["verified_invalid_impressions"]
        == 500000
    )


def test_revised_correction_verified(workspace):

    report = check_case(
        workspace, "REC-002"
    )

    assert (
        report["details"]["verified_amount_usd"]
        == "2000.00"
    )

    assert (
        report["details"]["revised_dsp_total_usd"]
        == "45000.00"
    )

    assert (
        report["details"]["corrected_impressions"]
        == 540000
    )


def test_checks_do_not_modify_ledger(workspace):

    _, ledger = workspace

    check_case(workspace, "REC-001")
    check_case(workspace, "REC-002")

    assert all(
        item["status"] == "PROPOSED"
        for item in ledger.list_adjustments(PERIOD_ID)
    )

    summary = ledger.get_period_summary(PERIOD_ID)

    assert (
        summary["remaining_discrepancy_usd"]
        == "7000.00"
    )


def test_record_verification_no_financial_impact(workspace):

    root, ledger = workspace

    report = check_case(
        workspace, "REC-001"
    )

    reference = record_verification(
        ledger,
        report,
        "ivt_reviewer",
        root / "verification"
    )

    adjustment = next(
        item
        for item in ledger.list_adjustments(PERIOD_ID)
        if item["adjustment_id"] == "ADJ-001"
    )

    assert adjustment["status"] == "VERIFIED"

    assert adjustment["verification_ref"] == reference

    assert (
        root
        / "verification"
        / f"{reference}.json"
    ).exists()

    summary = ledger.get_period_summary(PERIOD_ID)

    assert (
        summary["approved_deductions_usd"]
        == "0.00"
    )

    assert (
        summary["remaining_discrepancy_usd"]
        == "7000.00"
    )


def test_repeat_verification_no_duplicate(workspace):

    root, ledger = workspace

    report = check_case(
        workspace, "REC-001"
    )

    reference_1 = record_verification(
        ledger,
        report,
        "ivt_reviewer",
        root / "verification"
    )

    event_count = len(
        ledger.get_audit_log()
    )

    reference_2 = record_verification(
        ledger,
        report,
        "ivt_reviewer",
        root / "verification"
    )

    assert reference_1 == reference_2

    assert len(
        ledger.get_audit_log()
    ) == event_count


def test_incorrect_ivt_count_rejected(workspace):

    root, _ = workspace

    path = (
        root
        / "data"
        / "synthetic"
        / "ivt_verification.json"
    )

    proof = json.loads(
        path.read_text(encoding="utf-8")
    )

    proof["records"][0]["invalid_impressions"] += 100

    path.write_text(
        json.dumps(proof),
        encoding="utf-8"
    )

    with pytest.raises(
        ValueError,
        match="IVT count does not match"
    ):

        check_case(workspace, "REC-001")


def test_missing_ivt_vendor_rejected(workspace):

    root, _ = workspace

    path = (
        root
        / "data"
        / "synthetic"
        / "ivt_verification.json"
    )

    proof = json.loads(
        path.read_text(encoding="utf-8")
    )

    proof["measurement_vendor"] = ""

    path.write_text(
        json.dumps(proof),
        encoding="utf-8"
    )

    with pytest.raises(
        ValueError,
        match="measurement vendor is missing"
    ):

        check_case(workspace, "REC-001")


def test_unexpected_revised_change_rejected(workspace):

    root, _ = workspace

    path = (
        root
        / "data"
        / "synthetic"
        / REVISED_FILENAME
    )

    fields, rows = read_csv_rows(path)

    # November 1 is outside REC-002's scope.
    rows[0]["spend_usd"] = "9999.00"

    write_csv_rows(
        path,
        fields,
        rows
    )

    with pytest.raises(
        ValueError,
        match="Unexpected change outside case scope"
    ):

        check_case(workspace, "REC-002")


def test_missing_revised_row_rejected(workspace):

    root, _ = workspace

    path = (
        root
        / "data"
        / "synthetic"
        / REVISED_FILENAME
    )

    fields, rows = read_csv_rows(path)

    write_csv_rows(
        path,
        fields,
        rows[1:]
    )

    with pytest.raises(
        ValueError,
        match="missing or unexpected rows"
    ):

        check_case(workspace, "REC-002")


def test_original_baseline_change_rejected(workspace):

    root, _ = workspace

    path = (
        root
        / "data"
        / "raw"
        / "SSP_sample_Nov2026.csv"
    )

    fields, rows = read_csv_rows(path)

    rows[0]["Gross Revenue (USD)"] = "9999.00"

    write_csv_rows(
        path,
        fields,
        rows
    )

    with pytest.raises(
        ValueError,
        match="Original SSP total does not match ledger"
    ):

        check_case(workspace, "REC-001")
