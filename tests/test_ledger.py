
import sqlite3

import pytest

from finance.database import connect
from finance.ledger import (
    FinancialLedger,
    to_cents,
    from_cents
)


PERIOD_ID = "TEST-PERIOD"


@pytest.fixture
def ledger(tmp_path):

    db_path = tmp_path / "test_finance.db"

    result = FinancialLedger(db_path)

    result.create_period(
        period_id=PERIOD_ID,
        partner="test partner",
        month="2026-11",
        ssp_revenue="50000.00",
        dsp_revenue="43000.00",
        actor="setup",
        is_synthetic=True
    )

    result.create_case(
        case_id="CASE-001",
        period_id=PERIOD_ID,
        original_gap="5000.00",
        description="IVT claim",
        actor="setup"
    )

    result.create_case(
        case_id="CASE-002",
        period_id=PERIOD_ID,
        original_gap="2000.00",
        description="Revenue correction",
        actor="setup"
    )

    return result


def propose_deduction(ledger):

    return ledger.propose_adjustment(
        adjustment_id="ADJ-001",
        case_id="CASE-001",
        adjustment_type="IVT_DEDUCTION",
        amount="5000.00",
        evidence_ref="IVT-001",
        description="IVT claim",
        actor="analyst"
    )


def propose_correction(ledger):

    return ledger.propose_adjustment(
        adjustment_id="ADJ-002",
        case_id="CASE-002",
        adjustment_type="DSP_REVENUE_CORRECTION",
        amount="2000.00",
        evidence_ref="EMAIL-002",
        description="DSP correction",
        actor="analyst"
    )


def verify_deduction(ledger):

    ledger.verify_adjustment(
        adjustment_id="ADJ-001",
        verification_ref="VERIFIED-IVT-001",
        notes="Simulated evidence verification.",
        actor="ivt_reviewer"
    )


def approve_deduction(ledger):

    ledger.approve_adjustment(
        adjustment_id="ADJ-001",
        notes="Simulated finance approval.",
        actor="finance_reviewer"
    )


def verify_correction(ledger):

    ledger.verify_adjustment(
        adjustment_id="ADJ-002",
        verification_ref="REVISED-DSP-001",
        notes="Simulated revised report verification.",
        actor="report_reviewer"
    )


def approve_correction(ledger):

    ledger.approve_adjustment(
        adjustment_id="ADJ-002",
        notes="Simulated finance approval.",
        actor="finance_reviewer"
    )


def test_exact_money_conversion():

    assert to_cents("5000.01") == 500001

    assert from_cents(500001) == "5000.01"


def test_excess_decimal_places_rejected():

    with pytest.raises(ValueError):

        to_cents("10.001")


def test_nonfinite_amount_rejected():

    with pytest.raises(ValueError):

        to_cents("NaN")


def test_original_revenue_preserved(ledger):

    summary = ledger.get_period_summary(
        PERIOD_ID
    )

    assert (
        summary["original_ssp_revenue_usd"]
        == "50000.00"
    )

    assert (
        summary["original_dsp_revenue_usd"]
        == "43000.00"
    )


def test_initial_discrepancy(ledger):

    summary = ledger.get_period_summary(
        PERIOD_ID
    )

    assert (
        summary["remaining_discrepancy_usd"]
        == "7000.00"
    )


def test_proposed_deduction_no_impact(ledger):

    propose_deduction(ledger)

    summary = ledger.get_period_summary(
        PERIOD_ID
    )

    assert (
        summary["pending_deductions_usd"]
        == "5000.00"
    )

    assert (
        summary["approved_deductions_usd"]
        == "0.00"
    )

    assert (
        summary["adjusted_ssp_revenue_usd"]
        == "50000.00"
    )


def test_promised_correction_no_impact(ledger):

    propose_correction(ledger)

    summary = ledger.get_period_summary(
        PERIOD_ID
    )

    assert (
        summary["pending_corrections_usd"]
        == "2000.00"
    )

    assert (
        summary["adjusted_dsp_revenue_usd"]
        == "43000.00"
    )


def test_verified_adjustment_no_impact(ledger):

    propose_deduction(ledger)

    verify_deduction(ledger)

    summary = ledger.get_period_summary(
        PERIOD_ID
    )

    assert (
        summary["approved_deductions_usd"]
        == "0.00"
    )


def test_unverified_approval_blocked(ledger):

    propose_deduction(ledger)

    with pytest.raises(
        ValueError,
        match="Only verified adjustments"
    ):

        approve_deduction(ledger)


def test_approved_deduction_applied(ledger):

    propose_deduction(ledger)

    verify_deduction(ledger)

    approve_deduction(ledger)

    summary = ledger.get_period_summary(
        PERIOD_ID
    )

    assert (
        summary["adjusted_ssp_revenue_usd"]
        == "45000.00"
    )

    assert (
        summary["remaining_discrepancy_usd"]
        == "2000.00"
    )


def test_approved_correction_applied(ledger):

    propose_correction(ledger)

    verify_correction(ledger)

    approve_correction(ledger)

    summary = ledger.get_period_summary(
        PERIOD_ID
    )

    assert (
        summary["adjusted_dsp_revenue_usd"]
        == "45000.00"
    )

    assert (
        summary["remaining_discrepancy_usd"]
        == "5000.00"
    )


def test_full_financial_resolution(ledger):

    propose_deduction(ledger)
    verify_deduction(ledger)
    approve_deduction(ledger)

    propose_correction(ledger)
    verify_correction(ledger)
    approve_correction(ledger)

    summary = ledger.get_period_summary(
        PERIOD_ID
    )

    assert (
        summary["adjusted_ssp_revenue_usd"]
        == "45000.00"
    )

    assert (
        summary["adjusted_dsp_revenue_usd"]
        == "45000.00"
    )

    assert (
        summary["remaining_discrepancy_usd"]
        == "0.00"
    )

    assert summary["financially_balanced"] is True

    assert (
        summary["reconciled_revenue_candidate_usd"]
        == "45000.00"
    )

    assert (
        summary["final_reconciled_revenue_usd"]
        is None
    )

    assert summary["invoice_ready"] is False


def test_duplicate_proposal_idempotent(ledger):

    assert propose_deduction(ledger) is True

    assert propose_deduction(ledger) is False

    assert len(
        ledger.list_adjustments(PERIOD_ID)
    ) == 1


def test_duplicate_evidence_blocked(ledger):

    propose_deduction(ledger)

    with pytest.raises(
        ValueError,
        match="Duplicate adjustment evidence"
    ):

        ledger.propose_adjustment(
            adjustment_id="ADJ-DUPLICATE",
            case_id="CASE-001",
            adjustment_type="IVT_DEDUCTION",
            amount="5000.00",
            evidence_ref="IVT-001",
            description="Duplicate claim",
            actor="analyst"
        )


def test_double_approval_blocked(ledger):

    propose_deduction(ledger)
    verify_deduction(ledger)
    approve_deduction(ledger)

    with pytest.raises(ValueError):

        approve_deduction(ledger)

    summary = ledger.get_period_summary(
        PERIOD_ID
    )

    assert (
        summary["approved_deductions_usd"]
        == "5000.00"
    )


def test_self_approval_blocked(ledger):

    propose_deduction(ledger)
    verify_deduction(ledger)

    with pytest.raises(
        ValueError,
        match="Approver must be different"
    ):

        ledger.approve_adjustment(
            adjustment_id="ADJ-001",
            notes="Invalid self approval.",
            actor="analyst"
        )


def test_same_verifier_approver_blocked(ledger):

    propose_deduction(ledger)
    verify_deduction(ledger)

    with pytest.raises(
        ValueError,
        match="Approver must be different"
    ):

        ledger.approve_adjustment(
            adjustment_id="ADJ-001",
            notes="Invalid approval.",
            actor="ivt_reviewer"
        )


def test_rejected_adjustment_no_impact(ledger):

    propose_deduction(ledger)

    ledger.reject_adjustment(
        adjustment_id="ADJ-001",
        reason="Insufficient evidence.",
        actor="finance_reviewer"
    )

    summary = ledger.get_period_summary(
        PERIOD_ID
    )

    assert (
        summary["approved_deductions_usd"]
        == "0.00"
    )

    assert (
        summary["pending_deductions_usd"]
        == "0.00"
    )

    assert (
        summary["remaining_discrepancy_usd"]
        == "7000.00"
    )


def test_over_adjustment_blocked(ledger):

    with pytest.raises(
        ValueError,
        match="Adjustment exceeds"
    ):

        ledger.propose_adjustment(
            adjustment_id="ADJ-LARGE",
            case_id="CASE-001",
            adjustment_type="IVT_DEDUCTION",
            amount="6000.00",
            evidence_ref="IVT-LARGE",
            description="Excess deduction",
            actor="analyst"
        )


def test_cumulative_over_adjustment_blocked(ledger):

    propose_deduction(ledger)

    ledger.propose_adjustment(
        adjustment_id="ADJ-EXTRA",
        case_id="CASE-001",
        adjustment_type="IVT_DEDUCTION",
        amount="1000.00",
        evidence_ref="IVT-EXTRA",
        description="Additional deduction",
        actor="analyst"
    )

    verify_deduction(ledger)
    approve_deduction(ledger)

    ledger.verify_adjustment(
        adjustment_id="ADJ-EXTRA",
        verification_ref="VERIFY-EXTRA",
        notes="Simulated verification.",
        actor="ivt_reviewer"
    )

    with pytest.raises(
        ValueError,
        match="Approval would exceed"
    ):

        ledger.approve_adjustment(
            adjustment_id="ADJ-EXTRA",
            notes="Excess cumulative adjustment.",
            actor="finance_reviewer"
        )


def test_original_period_cannot_be_overwritten(ledger):

    with pytest.raises(
        ValueError,
        match="different original values"
    ):

        ledger.create_period(
            period_id=PERIOD_ID,
            partner="test partner",
            month="2026-11",
            ssp_revenue="60000.00",
            dsp_revenue="43000.00",
            actor="setup",
            is_synthetic=True
        )


def test_original_database_record_immutable(ledger):

    connection = connect(ledger.db_path)

    try:

        with pytest.raises(sqlite3.IntegrityError):

            connection.execute(
                """
                UPDATE reconciliation_periods
                SET original_ssp_cents = 0
                WHERE period_id = ?
                """,
                (PERIOD_ID,)
            )

    finally:

        connection.close()


def test_audit_trail(ledger):

    propose_deduction(ledger)
    verify_deduction(ledger)
    approve_deduction(ledger)

    events = [
        item["event_type"]
        for item in ledger.get_audit_log()
    ]

    assert "PERIOD_CREATED" in events
    assert "CASE_CREATED" in events
    assert "ADJUSTMENT_PROPOSED" in events
    assert "ADJUSTMENT_VERIFIED" in events
    assert "ADJUSTMENT_APPROVED" in events


def test_audit_records_immutable(ledger):

    connection = connect(ledger.db_path)

    try:

        with pytest.raises(sqlite3.IntegrityError):

            connection.execute(
                "DELETE FROM audit_log"
            )

    finally:

        connection.close()


def test_database_persistence(ledger):

    propose_deduction(ledger)

    reopened = FinancialLedger(
        ledger.db_path
    )

    adjustments = reopened.list_adjustments(
        PERIOD_ID
    )

    assert len(adjustments) == 1

    assert adjustments[0]["status"] == "PROPOSED"


def test_non_synthetic_period_blocked(ledger):

    with pytest.raises(
        ValueError,
        match="Only synthetic periods"
    ):

        ledger.create_period(
            period_id="REAL-PERIOD",
            partner="real partner",
            month="2026-11",
            ssp_revenue="1000.00",
            dsp_revenue="900.00",
            actor="setup",
            is_synthetic=False
        )


def test_missing_verification_reference(ledger):

    propose_deduction(ledger)

    with pytest.raises(ValueError):

        ledger.verify_adjustment(
            adjustment_id="ADJ-001",
            verification_ref="",
            notes="Missing evidence.",
            actor="ivt_reviewer"
        )


def test_original_claim_not_verification(ledger):

    propose_deduction(ledger)

    with pytest.raises(
        ValueError,
        match="Separate verification evidence"
    ):

        ledger.verify_adjustment(
            adjustment_id="ADJ-001",
            verification_ref="IVT-001",
            notes="Original claim only.",
            actor="ivt_reviewer"
        )
