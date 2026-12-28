
import shutil
import sqlite3

from pathlib import Path

import pytest

from finance.database import connect

from finance.ledger import FinancialLedger

from finance.closure import ClosureService

from finance.verification import (
    create_revised_sample,
    verify_case,
    record_verification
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
            BASE_DIR
            / "data"
            / "synthetic"
            / filename,
            synthetic / filename
        )

    ledger = FinancialLedger(
        tmp_path / "test_closure.db"
    )

    seed_demo(ledger)

    create_revised_sample(root)

    for case_id, reviewer in [
        ("REC-001", "ivt_reviewer"),
        ("REC-002", "report_reviewer")
    ]:

        report = verify_case(
            ledger,
            PERIOD_ID,
            case_id,
            root
        )

        record_verification(
            ledger,
            report,
            reviewer,
            processed / "verification"
        )

    service = ClosureService(
        ledger,
        root
    )

    return root, ledger, service


def approve_ivt(service):

    return service.approve(
        PERIOD_ID,
        "ADJ-001",
        "SSP_ABSORBS_IVT",
        "finance_reviewer",
        "Synthetic SSP liability accepted."
    )


def approve_correction(service):

    return service.approve(
        PERIOD_ID,
        "ADJ-002",
        "DSP_CORRECTION_CONFIRMED",
        "finance_reviewer",
        "Synthetic correction verified."
    )


def approve_all(service):

    approve_ivt(service)
    approve_correction(service)


def close_period(service):

    return service.close(
        PERIOD_ID,
        "finance_manager",
        "Synthetic monthly reconciliation approved."
    )


def test_ivt_finance_approval(workspace):

    _, _, service = workspace

    summary = approve_ivt(service)

    assert (
        summary["approved_deductions_usd"]
        == "5000.00"
    )

    assert (
        summary["remaining_discrepancy_usd"]
        == "2000.00"
    )


def test_correction_finance_approval(workspace):

    _, _, service = workspace

    summary = approve_correction(service)

    assert (
        summary["approved_dsp_corrections_usd"]
        == "2000.00"
    )

    assert (
        summary["remaining_discrepancy_usd"]
        == "5000.00"
    )


def test_balanced_period_requires_closure(workspace):

    _, _, service = workspace

    approve_all(service)

    summary = service.get_summary(PERIOD_ID)

    assert (
        summary["reconciled_revenue_candidate_usd"]
        == "45000.00"
    )

    assert (
        summary["final_reconciled_revenue_usd"]
        is None
    )

    assert summary["closure_status"] == "OPEN"


def test_unapproved_period_cannot_close(workspace):

    _, _, service = workspace

    with pytest.raises(
        ValueError,
        match="Financial closure is blocked"
    ):

        close_period(service)


def test_wrong_liability_decision_rejected(workspace):

    _, _, service = workspace

    with pytest.raises(
        ValueError,
        match="Decision does not match"
    ):

        service.approve(
            PERIOD_ID,
            "ADJ-001",
            "DSP_CORRECTION_CONFIRMED",
            "finance_reviewer",
            "Incorrect financial decision."
        )


def test_finance_self_approval_rejected(workspace):

    _, _, service = workspace

    with pytest.raises(
        ValueError,
        match="Approver must be different"
    ):

        service.approve(
            PERIOD_ID,
            "ADJ-001",
            "SSP_ABSORBS_IVT",
            "demo_analyst",
            "Invalid self approval."
        )


def test_duplicate_approval_rejected(workspace):

    _, _, service = workspace

    approve_ivt(service)

    with pytest.raises(
        ValueError,
        match="Only verified adjustments"
    ):

        approve_ivt(service)


def test_altered_verification_artifact_rejected(workspace):

    root, ledger, service = workspace

    adjustment = next(
        item
        for item in ledger.list_adjustments(PERIOD_ID)
        if item["adjustment_id"] == "ADJ-001"
    )

    path = (
        root
        / "data"
        / "processed"
        / "verification"
        / f"{adjustment['verification_ref']}.json"
    )

    with path.open(
        "a",
        encoding="utf-8"
    ) as file:

        file.write("\n")

    with pytest.raises(
        ValueError,
        match="artifact has been altered"
    ):

        approve_ivt(service)


def test_changed_source_evidence_rejected(workspace):

    root, _, service = workspace

    path = (
        root
        / "data"
        / "synthetic"
        / "partner_responses.json"
    )

    # Even a byte-level source change must be
    # reviewed before approval proceeds.

    with path.open(
        "a",
        encoding="utf-8"
    ) as file:

        file.write("\n")

    with pytest.raises(
        ValueError,
        match="Source evidence changed"
    ):

        approve_correction(service)


def test_successful_financial_closure(workspace):

    _, _, service = workspace

    approve_all(service)

    snapshot, created = close_period(service)

    assert created is True

    assert (
        snapshot["final_reconciled_revenue_usd"]
        == "45000.00"
    )

    assert (
        snapshot["remaining_discrepancy_usd"]
        == "0.00"
    )

    assert snapshot["closure_status"] == "CLOSED"

    assert snapshot["invoice_ready"] is False

    assert (
        snapshot["deduction_communication_status"]
        == "PENDING"
    )

    summary = service.get_summary(PERIOD_ID)

    assert (
        summary["final_reconciled_revenue_usd"]
        == "45000.00"
    )

    assert service.export_closure(PERIOD_ID).exists()


def test_repeat_closure_creates_no_duplicate(workspace):

    _, ledger, service = workspace

    approve_all(service)

    first, created_1 = close_period(service)

    audit_count = len(
        ledger.get_audit_log()
    )

    second, created_2 = close_period(service)

    assert created_1 is True
    assert created_2 is False
    assert first == second

    assert len(
        ledger.get_audit_log()
    ) == audit_count


def test_closed_period_blocks_new_case(workspace):

    _, ledger, service = workspace

    approve_all(service)
    close_period(service)

    with pytest.raises(
        sqlite3.IntegrityError,
        match="Closed reconciliation period is locked"
    ):

        ledger.create_case(
            case_id="REC-NEW",
            period_id=PERIOD_ID,
            original_gap="100.00",
            description="Post-close case",
            actor="analyst"
        )


def test_closed_period_blocks_new_adjustment(workspace):

    _, ledger, service = workspace

    approve_all(service)
    close_period(service)

    with pytest.raises(
        sqlite3.IntegrityError,
        match="Closed reconciliation period is locked"
    ):

        ledger.propose_adjustment(
            adjustment_id="ADJ-NEW",
            case_id="REC-001",
            adjustment_type="IVT_DEDUCTION",
            amount="100.00",
            evidence_ref="NEW-CLAIM",
            description="Post-close claim",
            actor="analyst"
        )


def test_uncontrolled_approval_cannot_close(workspace):

    _, ledger, service = workspace

    # Simulate approval through the old
    # low-level ledger function without
    # Stage 8C decision metadata.

    for adjustment_id in [
        "ADJ-001",
        "ADJ-002"
    ]:

        ledger.approve_adjustment(
            adjustment_id=adjustment_id,
            notes="Legacy approval without decision.",
            actor="finance_reviewer"
        )

    with pytest.raises(
        ValueError,
        match="Missing Stage 8C approval record"
    ):

        close_period(service)


def test_closure_snapshot_is_immutable(workspace):

    _, ledger, service = workspace

    approve_all(service)
    close_period(service)

    connection = connect(ledger.db_path)

    try:

        with pytest.raises(
            sqlite3.IntegrityError,
            match="Financial closure is immutable"
        ):

            connection.execute(
                """
                UPDATE period_closures
                SET final_revenue_cents = 0
                WHERE period_id = ?
                """,
                (PERIOD_ID,)
            )

    finally:

        connection.close()
