import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from finance.database import connect, transaction
from finance.ledger import FinancialLedger
from finance.closure import ClosureService


BILLING_SCHEMA = """
CREATE TABLE IF NOT EXISTS billing_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    period_id TEXT NOT NULL,
    event_type TEXT NOT NULL CHECK (
        event_type IN (
            'NOTICE_DRAFTED',
            'NOTICE_CONFIRMED',
            'INVOICE_MISMATCH',
            'INVOICE_MATCHED'
        )
    ),
    fingerprint TEXT NOT NULL,
    actor TEXT NOT NULL,
    details_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(period_id, event_type, fingerprint),
    FOREIGN KEY(period_id)
        REFERENCES period_closures(period_id)
);

CREATE UNIQUE INDEX IF NOT EXISTS
one_notice_confirmation_per_period
ON billing_events(period_id)
WHERE event_type = 'NOTICE_CONFIRMED';

CREATE UNIQUE INDEX IF NOT EXISTS
one_matched_invoice_per_period
ON billing_events(period_id)
WHERE event_type = 'INVOICE_MATCHED';

CREATE TRIGGER IF NOT EXISTS billing_events_no_update
BEFORE UPDATE ON billing_events
BEGIN
    SELECT RAISE(ABORT, 'Billing events are immutable');
END;

CREATE TRIGGER IF NOT EXISTS billing_events_no_delete
BEFORE DELETE ON billing_events
BEGIN
    SELECT RAISE(ABORT, 'Billing events cannot be deleted');
END;
"""


def require(condition, message):
    if not condition:
        raise ValueError(message)


def required_text(value, field):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} is required.")
    return value.strip()


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def canonical_bytes(data):
    return json.dumps(
        data,
        indent=4,
        sort_keys=True,
        ensure_ascii=False
    ).encode("utf-8")


def sha256(data):
    return hashlib.sha256(data).hexdigest()


def money(value):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, ValueError):
        raise ValueError(f"Invalid monetary value: {value}")

    require(amount.is_finite(), "Amount must be finite.")

    rounded = amount.quantize(Decimal("0.01"))

    require(
        amount == rounded,
        "Amounts cannot contain fractional cents."
    )

    return rounded


def money_text(value):
    return format(money(value), ".2f")


def read_json(path):
    with Path(path).open("r", encoding="utf-8-sig") as file:
        return json.load(file)


def write_immutable_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)

    content = canonical_bytes(data)

    try:
        with path.open("xb") as file:
            file.write(content)
    except FileExistsError:
        require(
            path.read_bytes() == content,
            f"Existing artifact differs: {path}"
        )

    return path


def find_contract(data, contract_ref):
    if isinstance(data, dict):
        identifiers = (
            "contract_id",
            "contract_ref",
            "evidence_id",
            "id"
        )

        for field in identifiers:
            if (
                data.get(field) == contract_ref
                and "invoice_type" in data
            ):
                return data

        direct = data.get(contract_ref)

        if (
            isinstance(direct, dict)
            and "invoice_type" in direct
        ):
            return direct

        for value in data.values():
            result = find_contract(value, contract_ref)

            if result is not None:
                return result

    elif isinstance(data, list):
        for item in data:
            result = find_contract(item, contract_ref)

            if result is not None:
                return result

    return None


def normalize_invoice_type(value):
    value = required_text(value, "Invoice type")

    normalized = (
        value.lower()
        .replace("-", " ")
        .replace("_", " ")
    )

    normalized = " ".join(normalized.split())

    mapping = {
        "ssp issued": "SSP_ISSUED",
        "self billing": "SELF_BILLING",
        "dsp issued": "SELF_BILLING",
        "dsp self billing": "SELF_BILLING"
    }

    require(
        normalized in mapping,
        f"Unsupported invoice type: {value}"
    )

    return mapping[normalized]


class BillingService:

    def __init__(self, db_path, root, closure=None):
        self.db_path = Path(db_path)
        self.root = Path(root)

        if closure is None:
            ledger = FinancialLedger(self.db_path)
            self.closure = ClosureService(ledger, self.root)
        else:
            self.closure = closure

        connection = connect(self.db_path)

        try:
            connection.executescript(BILLING_SCHEMA)
            connection.commit()
        finally:
            connection.close()

    def get_context(self, period_id):
        snapshot = self.closure.get_closure(period_id)

        require(
            snapshot is not None,
            "Financial closure is required before billing."
        )

        require(
            snapshot.get("closure_status") == "CLOSED",
            "The financial period is not closed."
        )

        require(
            snapshot.get("is_synthetic") is True,
            "Only synthetic billing is supported."
        )

        require(
            snapshot.get("period_id") == period_id,
            "Closure period mismatch."
        )

        require(
            money(snapshot["remaining_discrepancy_usd"]) == 0,
            "Financial discrepancy remains unresolved."
        )

        require(
            money(snapshot["unallocated_discrepancy_usd"]) == 0,
            "Unallocated discrepancy remains unresolved."
        )

        final_revenue = money(
            snapshot["final_reconciled_revenue_usd"]
        )

        require(
            final_revenue >= 0,
            "Final revenue cannot be negative."
        )

        require(
            final_revenue
            == money(snapshot["adjusted_ssp_revenue_usd"])
            == money(snapshot["adjusted_dsp_revenue_usd"]),
            "Closed financial balances do not match."
        )

        approved_adjustments = snapshot.get(
            "approved_adjustments", []
        )

        require(
            bool(approved_adjustments),
            "No verified contract reference in closure."
        )

        contract_refs = set()
        contract_hashes = set()

        for adjustment in approved_adjustments:
            approval = adjustment.get("approval_record", {})

            contract_ref = required_text(
                approval.get("contract_ref"),
                "Contract reference"
            )

            contract_refs.add(contract_ref)

            source_hashes = adjustment.get(
                "source_hashes", {}
            )

            matches = [
                digest
                for path, digest in source_hashes.items()
                if str(path).replace("\\", "/").endswith(
                    "data/synthetic/partner_contracts.json"
                )
                or str(path).replace("\\", "/")
                == "partner_contracts.json"
            ]

            require(
                len(matches) == 1,
                "Contract hash missing from closure evidence."
            )

            contract_hashes.add(matches[0])

        require(
            len(contract_refs) == 1,
            "Conflicting approved contract references."
        )

        require(
            len(contract_hashes) == 1,
            "Conflicting approved contract hashes."
        )

        contract_ref = next(iter(contract_refs))
        expected_hash = next(iter(contract_hashes))

        contract_path = (
            self.root
            / "data"
            / "synthetic"
            / "partner_contracts.json"
        )

        require(
            contract_path.is_file(),
            "Verified contract file is missing."
        )

        require(
            sha256(contract_path.read_bytes())
            == expected_hash,
            "Contract file changed after financial approval."
        )

        contract = find_contract(
            read_json(contract_path),
            contract_ref
        )

        require(
            contract is not None,
            "Approved contract was not found."
        )

        require(
            contract.get("is_synthetic") is True,
            "Non-synthetic contracts are not supported."
        )

        invoice_type = normalize_invoice_type(
            contract["invoice_type"]
        )

        partner = snapshot["partner"]

        if invoice_type == "SSP_ISSUED":
            expected_issuer = "SSP"
            expected_recipient = partner
        else:
            expected_issuer = partner
            expected_recipient = "SSP"

        return {
            "snapshot": snapshot,
            "period_id": period_id,
            "partner": partner,
            "month": snapshot["month"],
            "currency": snapshot["currency"],
            "contract_ref": contract_ref,
            "invoice_type": invoice_type,
            "expected_issuer": expected_issuer,
            "expected_recipient": expected_recipient,
            "expected_revenue_usd": money_text(
                final_revenue
            ),
            "approved_deduction_usd": money_text(
                snapshot["approved_deductions_usd"]
            )
        }

    def _events(self, connection, period_id):
        rows = connection.execute(
            """
            SELECT *
            FROM billing_events
            WHERE period_id = ?
            ORDER BY event_id
            """,
            (period_id,)
        ).fetchall()

        events = []

        for row in rows:
            event = dict(row)
            event["details"] = json.loads(
                event.pop("details_json")
            )
            events.append(event)

        return events

    def get_audit_log(self, period_id):
        connection = connect(self.db_path)

        try:
            return self._events(connection, period_id)
        finally:
            connection.close()

    def _append_event(
        self,
        connection,
        period_id,
        event_type,
        fingerprint,
        actor,
        details
    ):
        actor = required_text(actor, "Actor")

        existing = connection.execute(
            """
            SELECT details_json
            FROM billing_events
            WHERE period_id = ?
              AND event_type = ?
              AND fingerprint = ?
            """,
            (period_id, event_type, fingerprint)
        ).fetchone()

        serialized = canonical_bytes(details).decode("utf-8")

        if existing is not None:
            require(
                existing["details_json"] == serialized,
                "Duplicate event contains different data."
            )
            return False

        connection.execute(
            """
            INSERT INTO billing_events (
                period_id,
                event_type,
                fingerprint,
                actor,
                details_json,
                created_at
            )
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (
                period_id,
                event_type,
                fingerprint,
                actor,
                serialized,
                utc_now()
            )
        )

        return True

    def _notice_data(self, context):
        snapshot = context["snapshot"]

        require(
            money(context["approved_deduction_usd"]) > 0,
            "No approved deduction requires communication."
        )

        deductions = []

        for adjustment in snapshot["approved_adjustments"]:
            approval = adjustment["approval_record"]

            adjustment_type = adjustment.get(
                "adjustment_type",
                adjustment.get(
                    "type",
                    approval.get("adjustment_type")
                )
            )

            if adjustment_type == "IVT_DEDUCTION":
                deductions.append({
                    "adjustment_id": adjustment[
                        "adjustment_id"
                    ],
                    "case_id": adjustment["case_id"],
                    "amount_usd": money_text(
                        approval["amount_usd"]
                    ),
                    "decision": approval["decision"],
                    "publisher_allocation": None,
                    "verification_ref": adjustment[
                        "verification_ref"
                    ]
                })

        total = sum(
            (money(item["amount_usd"])
             for item in deductions),
            Decimal("0.00")
        )

        require(
            total == money(context["approved_deduction_usd"]),
            "Approved deduction breakdown does not match."
        )

        return {
            "document_type": "DEDUCTION_NOTICE_DRAFT",
            "period_id": context["period_id"],
            "partner": context["partner"],
            "month": context["month"],
            "currency": context["currency"],
            "contract_ref": context["contract_ref"],
            "approved_deduction_usd": money_text(total),
            "final_reconciled_revenue_usd":
                context["expected_revenue_usd"],
            "deductions": deductions,
            "subject": (
                f'Revenue reconciliation confirmation - '
                f'{context["month"]}'
            ),
            "message": (
                f'November-style month-end reconciliation '
                f'for {context["month"]} has been completed. '
                f'The approved deduction is '
                f'{context["currency"]} {money_text(total)}. '
                f'The final reconciled revenue is '
                f'{context["currency"]} '
                f'{context["expected_revenue_usd"]}. '
                f'The deduction is already included in '
                f'the final revenue and must not be '
                f'applied again.'
            ),
            "is_synthetic": True
        }

    def draft_notice(self, period_id, actor):
        context = self.get_context(period_id)
        notice = self._notice_data(context)

        fingerprint = sha256(canonical_bytes(notice))

        with transaction(self.db_path) as connection:
            self._append_event(
                connection,
                period_id,
                "NOTICE_DRAFTED",
                fingerprint,
                actor,
                notice
            )

        path = write_immutable_json(
            self.root
            / "data"
            / "processed"
            / "billing"
            / f"NOTICE-{fingerprint}.json",
            notice
        )

        return {
            "notice_sha256": fingerprint,
            "notice": notice,
            "path": str(path),
            "sent": False
        }

    def confirm_notice(
        self,
        period_id,
        evidence_path,
        actor
    ):
        context = self.get_context(period_id)
        notice = self._notice_data(context)

        expected_hash = sha256(
            canonical_bytes(notice)
        )

        evidence = read_json(evidence_path)

        require(
            evidence.get("is_synthetic") is True,
            "Communication evidence must be synthetic."
        )

        require(
            evidence.get("period_id") == period_id,
            "Communication period mismatch."
        )

        require(
            evidence.get("partner") == context["partner"],
            "Communication partner mismatch."
        )

        require(
            evidence.get("notice_sha256") == expected_hash,
            "Communication notice hash mismatch."
        )

        require(
            evidence.get("status") == "SIMULATED_SENT",
            "Communication confirmation is missing."
        )

        required_text(
            evidence.get("delivery_reference"),
            "Delivery reference"
        )

        fingerprint = sha256(
            canonical_bytes(evidence)
        )

        with transaction(self.db_path) as connection:
            events = self._events(connection, period_id)

            require(
                any(
                    event["event_type"] == "NOTICE_DRAFTED"
                    and event["fingerprint"] == expected_hash
                    for event in events
                ),
                "Deduction notice must be generated first."
            )

            confirmed = [
                event for event in events
                if event["event_type"] == "NOTICE_CONFIRMED"
            ]

            if confirmed:
                require(
                    confirmed[0]["fingerprint"]
                    == fingerprint,
                    "A different communication was already "
                    "confirmed."
                )
                return confirmed[0]["details"]

            self._append_event(
                connection,
                period_id,
                "NOTICE_CONFIRMED",
                fingerprint,
                actor,
                evidence
            )

        return evidence

    def reconcile_invoice(
        self,
        period_id,
        invoice_path,
        actor
    ):
        context = self.get_context(period_id)
        invoice = read_json(invoice_path)

        require(
            invoice.get("is_synthetic") is True,
            "Only synthetic invoices are supported."
        )

        invoice_reference = required_text(
            invoice.get("invoice_reference"),
            "Invoice reference"
        )

        for field in (
            "period_id",
            "partner",
            "month",
            "currency",
            "invoice_type",
            "issuer",
            "recipient"
        ):
            required_text(invoice.get(field), field)

        actual_revenue = money(
            invoice.get("net_media_revenue_usd")
        )

        require(
            actual_revenue >= 0,
            "Invoice revenue cannot be negative."
        )

        expected_revenue = money(
            context["expected_revenue_usd"]
        )

        actual_type = normalize_invoice_type(
            invoice["invoice_type"]
        )

        mismatches = []

        expected_fields = {
            "period_id": period_id,
            "partner": context["partner"],
            "month": context["month"],
            "currency": context["currency"],
            "issuer": context["expected_issuer"],
            "recipient": context["expected_recipient"]
        }

        for field, expected in expected_fields.items():
            if invoice[field] != expected:
                mismatches.append(
                    f"{field}: expected {expected}; "
                    f"received {invoice[field]}"
                )

        if actual_type != context["invoice_type"]:
            mismatches.append(
                f'Invoice type: expected '
                f'{context["invoice_type"]}; '
                f'received {actual_type}'
            )

        difference = actual_revenue - expected_revenue

        if difference != 0:
            mismatches.append(
                "Invoice revenue differs from "
                "financially closed revenue."
            )

        matched = not mismatches

        event_type = (
            "INVOICE_MATCHED"
            if matched
            else "INVOICE_MISMATCH"
        )

        fingerprint = sha256(
            canonical_bytes(invoice)
        )

        result = {
            "period_id": period_id,
            "invoice_reference": invoice_reference,
            "invoice_sha256": fingerprint,
            "invoice_type": actual_type,
            "contract_ref": context["contract_ref"],
            "currency": context["currency"],
            "expected_revenue_usd": money_text(
                expected_revenue
            ),
            "invoice_revenue_usd": money_text(
                actual_revenue
            ),
            "invoice_discrepancy_usd": money_text(
                difference
            ),
            "status": (
                "MATCHED" if matched else "MISMATCH"
            ),
            "mismatches": mismatches,
            "financial_closure_changed": False,
            "payment_status": "NOT_TRACKED",
            "invoice": invoice,
            "is_synthetic": True
        }

        with transaction(self.db_path) as connection:
            events = self._events(
                connection,
                period_id
            )

            if money(
                context["approved_deduction_usd"]
            ) > 0:
                require(
                    any(
                        event["event_type"]
                        == "NOTICE_CONFIRMED"
                        for event in events
                    ),
                    "Deduction communication must be "
                    "confirmed before invoice reconciliation."
                )

            existing_match = [
                event for event in events
                if event["event_type"]
                == "INVOICE_MATCHED"
            ]

            if existing_match:
                require(
                    existing_match[0]["fingerprint"]
                    == fingerprint,
                    "An invoice is already matched "
                    "for this period."
                )

            self._append_event(
                connection,
                period_id,
                event_type,
                fingerprint,
                actor,
                result
            )

        write_immutable_json(
            self.root
            / "data"
            / "processed"
            / "billing"
            / f"INVOICE-{fingerprint}.json",
            result
        )

        return result

    def get_summary(self, period_id):
        context = self.get_context(period_id)
        events = self.get_audit_log(period_id)

        types = {
            event["event_type"]
            for event in events
        }

        if money(
            context["approved_deduction_usd"]
        ) == 0:
            communication_status = "NOT_REQUIRED"
        elif "NOTICE_CONFIRMED" in types:
            communication_status = "CONFIRMED"
        elif "NOTICE_DRAFTED" in types:
            communication_status = "DRAFTED"
        else:
            communication_status = "PENDING"

        invoice_events = [
            event for event in events
            if event["event_type"] in (
                "INVOICE_MATCHED",
                "INVOICE_MISMATCH"
            )
        ]

        latest_invoice = (
            invoice_events[-1]["details"]
            if invoice_events else None
        )

        invoice_status = (
            latest_invoice["status"]
            if latest_invoice else "PENDING"
        )

        ready = communication_status in (
            "CONFIRMED",
            "NOT_REQUIRED"
        )

        billing_reconciled = (
            ready and invoice_status == "MATCHED"
        )

        return {
            "period_id": period_id,
            "partner": context["partner"],
            "month": context["month"],
            "currency": context["currency"],
            "contract_ref": context["contract_ref"],
            "financial_closure_status": "CLOSED",
            "final_reconciled_revenue_usd":
                context["expected_revenue_usd"],
            "approved_deduction_usd":
                context["approved_deduction_usd"],
            "deduction_communication_status":
                communication_status,
            "invoice_type": context["invoice_type"],
            "expected_invoice_revenue_usd":
                context["expected_revenue_usd"],
            "invoice_check_ready": ready,
            "invoice_status": invoice_status,
            "invoice_reference": (
                latest_invoice["invoice_reference"]
                if latest_invoice else None
            ),
            "invoice_revenue_usd": (
                latest_invoice["invoice_revenue_usd"]
                if latest_invoice else None
            ),
            "invoice_discrepancy_usd": (
                latest_invoice["invoice_discrepancy_usd"]
                if latest_invoice else None
            ),
            "billing_status": (
                "RECONCILED"
                if billing_reconciled
                else "OPEN"
            ),
            "payment_status": "NOT_TRACKED",
            "billing_audit_events": len(events),
            "is_synthetic": True
        }

    def export_summary(self, period_id):
        summary = self.get_summary(period_id)

        path = (
            self.root
            / "data"
            / "processed"
            / f"billing_summary_{period_id}.json"
        )

        path.parent.mkdir(
            parents=True,
            exist_ok=True
        )

        path.write_bytes(
            canonical_bytes(summary)
        )

        return path