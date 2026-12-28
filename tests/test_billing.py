import json
import sqlite3

import pytest

from finance.billing import (
    BillingService,
    canonical_bytes,
    sha256
)


PERIOD_ID = "DSP-ALPHA-2026-11"


class MockClosure:

    def __init__(self, snapshot):
        self.snapshot = snapshot

    def get_closure(self, period_id):
        if period_id != PERIOD_ID:
            return None

        return self.snapshot


@pytest.fixture
def billing(tmp_path):

    root = tmp_path
    db_path = root / "billing_test.db"

    connection = sqlite3.connect(db_path)

    connection.execute(
        """
        CREATE TABLE period_closures (
            period_id TEXT PRIMARY KEY
        )
        """
    )

    connection.execute(
        """
        INSERT INTO period_closures(period_id)
        VALUES (?)
        """,
        (PERIOD_ID,)
    )

    connection.commit()
    connection.close()

    contract_path = (
        root
        / "data"
        / "synthetic"
        / "partner_contracts.json"
    )

    contract_path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    contract = {
        "contract_id": "CONTRACT-001",
        "invoice_type": "SSP issued",
        "is_synthetic": True
    }

    contract_path.write_bytes(
        canonical_bytes([contract])
    )

    contract_hash = sha256(
        contract_path.read_bytes()
    )

    adjustment = {
        "adjustment_id": "ADJ-001",
        "case_id": "REC-001",
        "adjustment_type": "IVT_DEDUCTION",
        "verification_ref": "VERIFY-TEST",
        "approval_record": {
            "contract_ref": "CONTRACT-001",
            "adjustment_type": "IVT_DEDUCTION",
            "amount_usd": "5000.00",
            "decision": "SSP_ABSORBS_IVT"
        },
        "source_hashes": {
            "data/synthetic/partner_contracts.json":
                contract_hash
        }
    }

    snapshot = {
        "period_id": PERIOD_ID,
        "partner": "dsp alpha",
        "month": "2026-11",
        "currency": "USD",
        "closure_status": "CLOSED",
        "final_reconciled_revenue_usd": "45000.00",
        "adjusted_ssp_revenue_usd": "45000.00",
        "adjusted_dsp_revenue_usd": "45000.00",
        "remaining_discrepancy_usd": "0.00",
        "unallocated_discrepancy_usd": "0.00",
        "approved_deductions_usd": "5000.00",
        "approved_adjustments": [adjustment],
        "is_synthetic": True
    }

    service = BillingService(
        db_path,
        root,
        closure=MockClosure(snapshot)
    )

    return service


def save_document(service, filename, document):
    path = service.root / filename

    path.write_text(
        json.dumps(document),
        encoding="utf-8"
    )

    return path


def communication_document(service):
    draft = service.draft_notice(
        PERIOD_ID,
        "adops"
    )

    return {
        "period_id": PERIOD_ID,
        "partner": "dsp alpha",
        "notice_sha256": draft["notice_sha256"],
        "delivery_reference": "TEST-EMAIL-001",
        "status": "SIMULATED_SENT",
        "is_synthetic": True
    }


def confirm_communication(service):
    evidence = communication_document(service)

    path = save_document(
        service,
        "communication.json",
        evidence
    )

    service.confirm_notice(
        PERIOD_ID,
        path,
        "adops"
    )


def invoice_document(service, **changes):
    context = service.get_context(PERIOD_ID)

    invoice = {
        "invoice_reference": "INV-001",
        "period_id": PERIOD_ID,
        "partner": context["partner"],
        "month": context["month"],
        "currency": context["currency"],
        "invoice_type": context["invoice_type"],
        "issuer": context["expected_issuer"],
        "recipient": context["expected_recipient"],
        "net_media_revenue_usd": "45000.00",
        "is_synthetic": True
    }

    invoice.update(changes)

    return invoice


def reconcile(service, **changes):
    document = invoice_document(
        service,
        **changes
    )

    path = save_document(
        service,
        "invoice.json",
        document
    )

    return service.reconcile_invoice(
        PERIOD_ID,
        path,
        "finance"
    )


def test_requires_financial_closure(billing):

    billing.closure.snapshot = None

    with pytest.raises(ValueError):
        billing.get_summary(PERIOD_ID)


def test_initial_billing_status(billing):

    summary = billing.get_summary(PERIOD_ID)

    assert summary["billing_status"] == "OPEN"
    assert summary["invoice_status"] == "PENDING"

    assert (
        summary["deduction_communication_status"]
        == "PENDING"
    )


def test_notice_amount(billing):

    result = billing.draft_notice(
        PERIOD_ID,
        "adops"
    )

    notice = result["notice"]

    assert notice["approved_deduction_usd"] == "5000.00"

    assert (
        notice["final_reconciled_revenue_usd"]
        == "45000.00"
    )

    assert result["sent"] is False


def test_duplicate_notice_protection(billing):

    first = billing.draft_notice(
        PERIOD_ID,
        "adops"
    )

    second = billing.draft_notice(
        PERIOD_ID,
        "adops"
    )

    assert (
        first["notice_sha256"]
        == second["notice_sha256"]
    )

    assert len(
        billing.get_audit_log(PERIOD_ID)
    ) == 1


def test_communication_confirmation(billing):

    confirm_communication(billing)

    summary = billing.get_summary(PERIOD_ID)

    assert (
        summary["deduction_communication_status"]
        == "CONFIRMED"
    )

    assert summary["invoice_check_ready"] is True


def test_invalid_communication_hash(billing):

    evidence = communication_document(billing)

    evidence["notice_sha256"] = "incorrect-hash"

    path = save_document(
        billing,
        "invalid_communication.json",
        evidence
    )

    with pytest.raises(ValueError):
        billing.confirm_notice(
            PERIOD_ID,
            path,
            "adops"
        )


def test_duplicate_communication(billing):

    confirm_communication(billing)
    confirm_communication(billing)

    events = billing.get_audit_log(PERIOD_ID)

    assert len(events) == 2


def test_invoice_blocked_before_communication(billing):

    with pytest.raises(ValueError):
        reconcile(billing)


def test_correct_invoice_matches(billing):

    confirm_communication(billing)

    result = reconcile(billing)

    assert result["status"] == "MATCHED"

    assert (
        result["invoice_discrepancy_usd"]
        == "0.00"
    )

    summary = billing.get_summary(PERIOD_ID)

    assert summary["billing_status"] == "RECONCILED"


def test_invoice_revenue_mismatch(billing):

    confirm_communication(billing)

    result = reconcile(
        billing,
        net_media_revenue_usd="46000.00"
    )

    assert result["status"] == "MISMATCH"

    assert (
        result["invoice_discrepancy_usd"]
        == "1000.00"
    )

    assert (
        billing.get_summary(PERIOD_ID)["billing_status"]
        == "OPEN"
    )


def test_small_invoice_discrepancy(billing):

    confirm_communication(billing)

    result = reconcile(
        billing,
        net_media_revenue_usd="45000.01"
    )

    assert result["status"] == "MISMATCH"

    assert (
        result["invoice_discrepancy_usd"]
        == "0.01"
    )


def test_corrected_invoice(billing):

    confirm_communication(billing)

    first = reconcile(
        billing,
        net_media_revenue_usd="46000.00"
    )

    second = reconcile(
        billing,
        invoice_reference="INV-002",
        net_media_revenue_usd="45000.00"
    )

    assert first["status"] == "MISMATCH"
    assert second["status"] == "MATCHED"

    assert (
        billing.get_summary(PERIOD_ID)["billing_status"]
        == "RECONCILED"
    )


def test_duplicate_matched_invoice(billing):

    confirm_communication(billing)

    reconcile(billing)
    reconcile(billing)

    events = billing.get_audit_log(PERIOD_ID)

    matched = [
        event for event in events
        if event["event_type"] == "INVOICE_MATCHED"
    ]

    assert len(matched) == 1


def test_second_invoice_blocked(billing):

    confirm_communication(billing)

    reconcile(billing)

    with pytest.raises(ValueError):
        reconcile(
            billing,
            invoice_reference="INV-002"
        )


def test_wrong_invoice_currency(billing):

    confirm_communication(billing)

    result = reconcile(
        billing,
        currency="EUR"
    )

    assert result["status"] == "MISMATCH"


def test_wrong_invoice_partner(billing):

    confirm_communication(billing)

    result = reconcile(
        billing,
        partner="dsp beta"
    )

    assert result["status"] == "MISMATCH"


def test_wrong_invoice_direction(billing):

    confirm_communication(billing)

    result = reconcile(
        billing,
        issuer="dsp alpha",
        recipient="SSP"
    )

    assert result["status"] == "MISMATCH"


def test_self_billing_invoice(billing):

    contract_path = (
        billing.root
        / "data"
        / "synthetic"
        / "partner_contracts.json"
    )

    contract = [{
        "contract_id": "CONTRACT-001",
        "invoice_type": "Self-billing",
        "is_synthetic": True
    }]

    contract_path.write_bytes(
        canonical_bytes(contract)
    )

    # Simulates a separate closure originally
    # approved under a self-billing contract.
    # This only changes the mocked test fixture.

    adjustment = billing.closure.snapshot[
        "approved_adjustments"
    ][0]

    adjustment["source_hashes"][
        "data/synthetic/partner_contracts.json"
    ] = sha256(contract_path.read_bytes())

    confirm_communication(billing)

    result = reconcile(billing)

    assert result["status"] == "MATCHED"

    assert result["invoice_type"] == "SELF_BILLING"

    assert result["invoice"]["issuer"] == "dsp alpha"

    assert result["invoice"]["recipient"] == "SSP"


def test_modified_contract_blocked(billing):

    contract_path = (
        billing.root
        / "data"
        / "synthetic"
        / "partner_contracts.json"
    )

    contract_path.write_text(
        "modified contract",
        encoding="utf-8"
    )

    with pytest.raises(ValueError):
        billing.get_summary(PERIOD_ID)


def test_non_synthetic_invoice_blocked(billing):

    confirm_communication(billing)

    with pytest.raises(ValueError):
        reconcile(
            billing,
            is_synthetic=False
        )


def test_no_double_deduction(billing):

    confirm_communication(billing)

    result = reconcile(
        billing,
        net_media_revenue_usd="40000.00"
    )

    assert result["status"] == "MISMATCH"

    assert (
        result["invoice_discrepancy_usd"]
        == "-5000.00"
    )

    assert (
        billing.get_summary(PERIOD_ID)[
            "final_reconciled_revenue_usd"
        ] == "45000.00"
    )


def test_billing_audit_immutable(billing):

    confirm_communication(billing)

    connection = sqlite3.connect(
        billing.db_path
    )

    try:
        with pytest.raises(sqlite3.IntegrityError):

            connection.execute(
                """
                UPDATE billing_events
                SET actor = 'modified'
                """
            )

        connection.rollback()

        with pytest.raises(sqlite3.IntegrityError):

            connection.execute(
                "DELETE FROM billing_events"
            )

    finally:
        connection.close()


def test_financial_closure_unchanged(billing):

    original = canonical_bytes(
        billing.closure.snapshot
    )

    confirm_communication(billing)
    reconcile(billing)

    assert (
        canonical_bytes(billing.closure.snapshot)
        == original
    )

    summary = billing.get_summary(PERIOD_ID)

    assert (
        summary["financial_closure_status"]
        == "CLOSED"
    )

    assert (
        summary["final_reconciled_revenue_usd"]
        == "45000.00"
    )

    assert summary["payment_status"] == "NOT_TRACKED"