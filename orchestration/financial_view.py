"""Read-only view of existing finance and billing records, not an approval service."""
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3

from orchestration.registry import require


def amount(cents):
    return format(Decimal(cents) / 100, ".2f")


def unavailable(message):
    return {"status": "UNAVAILABLE", "error": str(message),
            "final_reconciled_revenue_usd": None, "billing_status": "UNKNOWN"}


def _view(connection, tables, partner, month):
    pid = partner.period_id(month)
    rows = connection.execute(
        """SELECT * FROM reconciliation_periods
           WHERE period_id = ? OR (partner = ? AND month = ? AND currency = ?)""",
        (pid, partner.canonical_partner, month, partner.currency)).fetchall()
    if not rows:
        return {"status": "NOT_REGISTERED", "final_reconciled_revenue_usd": None,
                "billing_status": "NOT_STARTED"}
    require(len(rows) == 1, "Conflicting ledger period IDs")
    row = rows[0]
    require(row["period_id"] == pid and row["partner"] == partner.canonical_partner
            and row["month"] == month and row["currency"] == partner.currency
            and row["is_synthetic"] == 1, "Ledger period identity mismatch")
    view = {"status": "OPEN", "final_reconciled_revenue_usd": None,
            "billing_status": "NOT_STARTED",
            "original_ssp_revenue_usd": amount(row["original_ssp_cents"]),
            "original_dsp_revenue_usd": amount(row["original_dsp_cents"])}
    if "period_closures" not in tables:
        return view
    closure = connection.execute("SELECT * FROM period_closures WHERE period_id = ?", (pid,)).fetchone()
    if closure is None:
        return view
    content = closure["snapshot_json"].encode("utf-8")
    require(hashlib.sha256(content).hexdigest() == closure["snapshot_sha256"],
            "Closure snapshot hash mismatch")
    snap = json.loads(content)
    final = amount(closure["final_revenue_cents"])
    require(snap["period_id"] == pid and snap["partner"] == partner.canonical_partner
            and snap["month"] == month and snap["currency"] == partner.currency
            and snap["is_synthetic"] is True and closure["is_synthetic"] == 1
            and snap["closure_status"] == "CLOSED"
            and snap["closed_by"] == closure["closed_by"] and snap["closed_at"] == closure["closed_at"]
            and Decimal(snap["final_reconciled_revenue_usd"]) == Decimal(final)
            and Decimal(snap["adjusted_ssp_revenue_usd"]) == Decimal(final)
            and Decimal(snap["adjusted_dsp_revenue_usd"]) == Decimal(final)
            and Decimal(snap["remaining_discrepancy_usd"]) == 0
            and Decimal(snap["unallocated_discrepancy_usd"]) == 0
            and Decimal(snap["original_ssp_revenue_usd"]) == Decimal(view["original_ssp_revenue_usd"])
            and Decimal(snap["original_dsp_revenue_usd"]) == Decimal(view["original_dsp_revenue_usd"]),
            "Closure snapshot metadata mismatch")
    hashes = {}
    for adj in snap["approved_adjustments"]:
        for name, digest in adj["source_hashes"].items():
            name = name.replace("\\", "/")
            require(name not in hashes or hashes[name] == digest, "Conflicting closure source hashes")
            hashes[name] = digest
    view.update(status="CLOSED", final_reconciled_revenue_usd=final,
                recorded_remaining_discrepancy_usd="0.00",
                closure_sha256=closure["snapshot_sha256"],
                closure_source_hashes=hashes, billing_status="NOT_STARTED",
                invoice_status="PENDING")
    if "billing_events" in tables:
        events = connection.execute(
            """SELECT event_type, details_json FROM billing_events
               WHERE period_id = ? ORDER BY event_id""", (pid,)).fetchall()
        types = {event["event_type"] for event in events}
        communication = ("NOT_REQUIRED" if Decimal(snap["approved_deductions_usd"]) == 0
                         else "CONFIRMED" if "NOTICE_CONFIRMED" in types
                         else "DRAFTED" if "NOTICE_DRAFTED" in types else "PENDING")
        invoices = [event for event in events if event["event_type"] in ("INVOICE_MATCHED", "INVOICE_MISMATCH")]
        invoice = "PENDING"
        if invoices:
            event = invoices[-1]
            details = json.loads(event["details_json"])
            invoice = "MATCHED" if event["event_type"] == "INVOICE_MATCHED" else "MISMATCH"
            require(details["period_id"] == pid and details["status"] == invoice
                    and Decimal(details["expected_revenue_usd"]) == Decimal(final)
                    and details["is_synthetic"] is True, "Billing event metadata mismatch")
            if invoice == "MATCHED":
                require(Decimal(details["invoice_revenue_usd"]) == Decimal(final)
                        and Decimal(details["invoice_discrepancy_usd"]) == 0,
                        "Matched invoice amount mismatch")
        view.update(invoice_status=invoice, deduction_communication_status=communication,
                    billing_status="RECONCILED" if invoice == "MATCHED" and communication in
                    ("CONFIRMED", "NOT_REQUIRED") else "OPEN")
    return view


def read_financial_views(db_path, partners, month):
    """One read transaction, mode=ro: never creates or migrates a database."""
    partners = list(partners)
    path = Path(db_path).resolve()
    if not path.is_file():
        return {p.partner_id: unavailable("Finance database not found") for p in partners}
    connection = None
    try:
        connection = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=10)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only = ON")
        connection.execute("BEGIN")
        tables = {r[0] for r in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        require("reconciliation_periods" in tables, "Finance schema not found")
        result = {}
        for p in partners:
            try:
                result[p.partner_id] = _view(connection, tables, p, month)
            except (ValueError, KeyError, TypeError, ArithmeticError, sqlite3.Error) as exc:
                result[p.partner_id] = unavailable(exc)
        return result
    except (ValueError, OSError, sqlite3.Error) as exc:
        return {p.partner_id: unavailable(exc) for p in partners}
    finally:
        if connection is not None:
            connection.close()
