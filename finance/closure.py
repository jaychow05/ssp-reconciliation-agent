
import hashlib
import json
import re

from pathlib import Path

from finance.database import connect, transaction

from finance.ledger import (
    to_cents,
    from_cents,
    required_text,
    utc_now
)

from finance.verification import verify_case


DECISIONS = {
    "IVT_DEDUCTION": "SSP_ABSORBS_IVT",
    "DSP_REVENUE_CORRECTION": "DSP_CORRECTION_CONFIRMED"
}


CLOSURE_SCHEMA = """
CREATE TABLE IF NOT EXISTS period_closures (
    period_id TEXT PRIMARY KEY,

    final_revenue_cents INTEGER NOT NULL
        CHECK(final_revenue_cents >= 0),

    closed_by TEXT NOT NULL,
    closed_at TEXT NOT NULL,

    snapshot_json TEXT NOT NULL,
    snapshot_sha256 TEXT NOT NULL,

    is_synthetic INTEGER NOT NULL
        CHECK(is_synthetic = 1),

    FOREIGN KEY(period_id)
        REFERENCES reconciliation_periods(period_id)
);

CREATE TRIGGER IF NOT EXISTS protect_closure_update
BEFORE UPDATE ON period_closures
BEGIN
    SELECT RAISE(
        ABORT,
        'Financial closure is immutable'
    );
END;

CREATE TRIGGER IF NOT EXISTS protect_closure_delete
BEFORE DELETE ON period_closures
BEGIN
    SELECT RAISE(
        ABORT,
        'Financial closure cannot be deleted'
    );
END;

CREATE TRIGGER IF NOT EXISTS protect_closed_case_insert
BEFORE INSERT ON financial_cases
WHEN EXISTS (
    SELECT 1
    FROM period_closures
    WHERE period_id = NEW.period_id
)
BEGIN
    SELECT RAISE(
        ABORT,
        'Closed reconciliation period is locked'
    );
END;

CREATE TRIGGER IF NOT EXISTS protect_closed_adjustment_insert
BEFORE INSERT ON financial_adjustments
WHEN EXISTS (
    SELECT 1
    FROM financial_cases c
    JOIN period_closures p
      ON c.period_id = p.period_id
    WHERE c.case_id = NEW.case_id
)
BEGIN
    SELECT RAISE(
        ABORT,
        'Closed reconciliation period is locked'
    );
END;

CREATE TRIGGER IF NOT EXISTS protect_closed_adjustment_update
BEFORE UPDATE ON financial_adjustments
WHEN EXISTS (
    SELECT 1
    FROM financial_cases c
    JOIN period_closures p
      ON c.period_id = p.period_id
    WHERE c.case_id = OLD.case_id
)
BEGIN
    SELECT RAISE(
        ABORT,
        'Closed reconciliation period is locked'
    );
END;
"""


def require(condition, message):

    if not condition:

        raise ValueError(message)


def canonical_bytes(data):

    return json.dumps(
        data,
        indent=4,
        sort_keys=True
    ).encode("utf-8")


def sha256(content):

    return hashlib.sha256(content).hexdigest()


class ClosureService:

    def __init__(self, ledger, root):

        self.ledger = ledger
        self.db_path = ledger.db_path
        self.root = Path(root).resolve()

        self.verification_dir = (
            self.root
            / "data"
            / "processed"
            / "verification"
        )

        connection = connect(self.db_path)

        try:

            connection.executescript(
                CLOSURE_SCHEMA
            )

            connection.commit()

        finally:

            connection.close()

    # -----------------------------------------
    # 1. Retrieve financial adjustment
    # -----------------------------------------

    def get_adjustment(
        self,
        period_id,
        adjustment_id
    ):

        matches = [
            item
            for item in self.ledger.list_adjustments(
                period_id
            )
            if item["adjustment_id"] == adjustment_id
        ]

        require(
            len(matches) == 1,
            "Adjustment not found in period."
        )

        return matches[0]

    # -----------------------------------------
    # 2. Revalidate recorded evidence
    # -----------------------------------------

    def check_verification(
        self,
        period_id,
        adjustment
    ):

        reference = adjustment.get(
            "verification_ref"
        )

        require(
            isinstance(reference, str)
            and re.fullmatch(
                r"VERIFY-[a-f0-9]{64}",
                reference
            ) is not None,
            "Invalid verification reference."
        )

        path = (
            self.verification_dir
            / f"{reference}.json"
        )

        require(
            path.exists(),
            "Verification artifact is missing."
        )

        stored_content = path.read_bytes()

        require(
            sha256(stored_content)
            == reference.removeprefix("VERIFY-"),
            "Verification artifact has been altered."
        )

        # Repeat all deterministic Stage 8B checks
        # against the current source files.

        fresh_report = verify_case(
            ledger=self.ledger,
            period_id=period_id,
            case_id=adjustment["case_id"],
            root=self.root
        )

        require(
            canonical_bytes(fresh_report)
            == stored_content,
            "Source evidence changed since verification."
        )

        require(
            fresh_report["adjustment_id"]
            == adjustment["adjustment_id"],
            "Verification adjustment ID mismatch."
        )

        require(
            to_cents(
                fresh_report["details"][
                    "verified_amount_usd"
                ]
            ) == adjustment["amount_cents"],
            "Verification amount mismatch."
        )

        require(
            fresh_report["verification_checks"]
            == "PASSED"
            and fresh_report["is_synthetic"] is True,
            "Verification checks are not valid."
        )

        return fresh_report

    # -----------------------------------------
    # 3. Finance approval
    # -----------------------------------------

    def approve(
        self,
        period_id,
        adjustment_id,
        decision,
        reviewer,
        notes
    ):

        reviewer = required_text(
            reviewer,
            "Finance reviewer"
        )

        notes = required_text(
            notes,
            "Approval notes"
        )

        require(
            self.get_closure(period_id) is None,
            "Reconciliation period is already closed."
        )

        adjustment = self.get_adjustment(
            period_id,
            adjustment_id
        )

        require(
            adjustment["status"] == "VERIFIED",
            "Only verified adjustments can be approved."
        )

        expected_decision = DECISIONS.get(
            adjustment["adjustment_type"]
        )

        require(
            decision == expected_decision,
            "Decision does not match adjustment type."
        )

        evidence = self.check_verification(
            period_id,
            adjustment
        )

        # Store a structured approval decision
        # within the existing immutable adjustment
        # and audit record.

        approval_record = {
            "workflow": "STAGE_8C",
            "period_id": period_id,
            "adjustment_id": adjustment_id,
            "case_id": adjustment["case_id"],
            "adjustment_type": adjustment[
                "adjustment_type"
            ],
            "amount_usd": adjustment["amount_usd"],
            "verification_ref": adjustment[
                "verification_ref"
            ],
            "contract_ref": evidence["contract_ref"],
            "decision": decision,
            "publisher_allocation": None,
            "review_notes": notes,
            "is_synthetic": True
        }

        # Existing ledger performs transactional
        # approval, separation of duties and
        # cumulative adjustment checks.

        self.ledger.approve_adjustment(
            adjustment_id=adjustment_id,
            notes=json.dumps(
                approval_record,
                sort_keys=True
            ),
            actor=reviewer
        )

        return self.get_summary(period_id)

    # -----------------------------------------
    # 4. Validate existing Finance approval
    # -----------------------------------------

    def validate_approval_record(
        self,
        period_id,
        adjustment
    ):

        require(
            adjustment["status"] == "APPROVED",
            "Adjustment is not approved."
        )

        try:

            record = json.loads(
                adjustment["approval_notes"]
            )

        except (TypeError, ValueError) as error:

            raise ValueError(
                "Missing Stage 8C approval record."
            ) from error

        require(
            isinstance(record, dict),
            "Missing Stage 8C approval record."
        )

        expected = {
            "workflow": "STAGE_8C",
            "period_id": period_id,
            "adjustment_id": adjustment[
                "adjustment_id"
            ],
            "case_id": adjustment["case_id"],
            "adjustment_type": adjustment[
                "adjustment_type"
            ],
            "amount_usd": adjustment["amount_usd"],
            "verification_ref": adjustment[
                "verification_ref"
            ],
            "decision": DECISIONS[
                adjustment["adjustment_type"]
            ],
            "publisher_allocation": None,
            "is_synthetic": True
        }

        require(
            all(
                key in record
                and record[key] == value
                for key, value in expected.items()
            ),
            "Invalid Stage 8C approval record."
        )

        approver = required_text(
            adjustment["approved_by"],
            "Approver"
        )

        require(
            approver.casefold() not in {
                adjustment["proposed_by"].casefold(),
                adjustment["verified_by"].casefold()
            },
            "Invalid separation of duties."
        )

        required_text(
            record.get("review_notes"),
            "Finance review notes"
        )

        return record

    # -----------------------------------------
    # 5. Retrieve immutable closure snapshot
    # -----------------------------------------

    def _read_closure(
        self,
        connection,
        period_id
    ):

        row = connection.execute(
            """
            SELECT *
            FROM period_closures
            WHERE period_id = ?
            """,
            (period_id,)
        ).fetchone()

        if row is None:

            return None

        content = row["snapshot_json"].encode(
            "utf-8"
        )

        require(
            sha256(content) == row["snapshot_sha256"],
            "Closure snapshot integrity check failed."
        )

        snapshot = json.loads(content)

        require(
            snapshot["period_id"] == period_id
            and snapshot["closed_by"] == row["closed_by"]
            and snapshot["closed_at"] == row["closed_at"]
            and to_cents(
                snapshot["final_reconciled_revenue_usd"]
            ) == row["final_revenue_cents"],
            "Closure snapshot metadata mismatch."
        )

        return snapshot

    def get_closure(self, period_id):

        connection = connect(self.db_path)

        try:

            return self._read_closure(
                connection,
                period_id
            )

        finally:

            connection.close()

    # -----------------------------------------
    # 6. Close reconciliation period
    # -----------------------------------------

    def close(
        self,
        period_id,
        reviewer,
        notes
    ):

        reviewer = required_text(
            reviewer,
            "Closure reviewer"
        )

        notes = required_text(
            notes,
            "Closure notes"
        )

        existing = self.get_closure(period_id)

        if existing is not None:

            return existing, False

        summary = self.ledger.get_period_summary(
            period_id
        )

        require(
            summary["is_synthetic"] is True,
            "Only synthetic closure is supported."
        )

        require(
            summary[
                "reconciled_revenue_candidate_usd"
            ] is not None,
            "Financial closure is blocked: "
            "unresolved cases or adjustments remain."
        )

        adjustments = self.ledger.list_adjustments(
            period_id
        )

        approved = [
            item for item in adjustments
            if item["status"] == "APPROVED"
        ]

        require(
            bool(approved),
            "No approved adjustments found "
            "for this synthetic scenario."
        )

        validated = {}

        # Revalidate every approved adjustment
        # before final financial closure.

        for adjustment in approved:

            record = self.validate_approval_record(
                period_id,
                adjustment
            )

            evidence = self.check_verification(
                period_id,
                adjustment
            )

            require(
                record["contract_ref"]
                == evidence["contract_ref"],
                "Approval contract reference mismatch."
            )

            validated[
                adjustment["adjustment_id"]
            ] = {
                "approval_record": record,
                "source_hashes": evidence["source_hashes"]
            }

        expected_rows = {
            item["adjustment_id"]: {
                key: value
                for key, value in item.items()
                if key != "amount_usd"
            }
            for item in adjustments
        }

        expected_cases = {
            item["case_id"]: to_cents(
                item["original_gap_usd"]
            )
            for item in summary["cases"]
        }

        # All final balance checks and closure
        # insertion take place inside one
        # SQLite transaction.

        with transaction(self.db_path) as connection:

            existing = self._read_closure(
                connection,
                period_id
            )

            if existing is not None:

                return existing, False

            period = connection.execute(
                """
                SELECT *
                FROM reconciliation_periods
                WHERE period_id = ?
                """,
                (period_id,)
            ).fetchone()

            require(
                period is not None,
                "Reconciliation period not found."
            )

            case_rows = connection.execute(
                """
                SELECT *
                FROM financial_cases
                WHERE period_id = ?
                ORDER BY case_id
                """,
                (period_id,)
            ).fetchall()

            adjustment_rows = connection.execute(
                """
                SELECT a.*
                FROM financial_adjustments a
                JOIN financial_cases c
                  ON a.case_id = c.case_id
                WHERE c.period_id = ?
                ORDER BY a.adjustment_id
                """,
                (period_id,)
            ).fetchall()

            current_rows = {
                item["adjustment_id"]: dict(item)
                for item in adjustment_rows
            }

            require(
                current_rows == expected_rows,
                "Financial adjustments changed "
                "during closure checks."
            )

            case_gaps = {
                item["case_id"]:
                    item["original_gap_cents"]
                for item in case_rows
            }

            require(
                case_gaps == expected_cases,
                "Financial cases changed "
                "during closure checks."
            )

            original_ssp = period[
                "original_ssp_cents"
            ]

            original_dsp = period[
                "original_dsp_cents"
            ]

            original_gap = (
                original_ssp - original_dsp
            )

            require(
                sum(case_gaps.values()) == original_gap,
                "Unallocated discrepancy remains."
            )

            require(
                all(
                    gap > 0
                    for gap in case_gaps.values()
                ),
                "Unsupported case balance "
                "for this synthetic scenario."
            )

            applied_by_case = {
                case_id: 0
                for case_id in case_gaps
            }

            deductions = 0
            corrections = 0

            approved_records = []

            for item in adjustment_rows:

                require(
                    item["status"] in {
                        "APPROVED",
                        "REJECTED"
                    },
                    "Pending financial adjustment exists."
                )

                if item["status"] != "APPROVED":

                    continue

                amount = item["amount_cents"]

                applied_by_case[
                    item["case_id"]
                ] += amount

                if (
                    item["adjustment_type"]
                    == "IVT_DEDUCTION"
                ):

                    deductions += amount

                elif (
                    item["adjustment_type"]
                    == "DSP_REVENUE_CORRECTION"
                ):

                    corrections += amount

                else:

                    raise ValueError(
                        "Unsupported adjustment type."
                    )

                approval = validated[
                    item["adjustment_id"]
                ]

                approved_records.append({
                    "adjustment_id":
                        item["adjustment_id"],
                    "case_id":
                        item["case_id"],
                    "adjustment_type":
                        item["adjustment_type"],
                    "amount_usd":
                        from_cents(amount),
                    "verification_ref":
                        item["verification_ref"],
                    "verified_by":
                        item["verified_by"],
                    "approved_by":
                        item["approved_by"],
                    "approved_at":
                        item["approved_at"],
                    "approval_record":
                        approval["approval_record"],
                    "source_hashes":
                        approval["source_hashes"]
                })

            case_balances = []

            for case_id, gap in case_gaps.items():

                remaining = (
                    gap - applied_by_case[case_id]
                )

                require(
                    remaining == 0,
                    f"Case {case_id} is not balanced."
                )

                case_balances.append({
                    "case_id": case_id,
                    "original_gap_usd": from_cents(gap),
                    "approved_adjustments_usd": from_cents(
                        applied_by_case[case_id]
                    ),
                    "remaining_gap_usd": "0.00",
                    "financially_balanced": True
                })

            adjusted_ssp = (
                original_ssp - deductions
            )

            adjusted_dsp = (
                original_dsp + corrections
            )

            require(
                adjusted_ssp >= 0
                and adjusted_ssp == adjusted_dsp,
                "Final financial balances do not match."
            )

            closed_at = utc_now()

            snapshot = {
                "period_id": period_id,
                "partner": period["partner"],
                "month": period["month"],
                "currency": period["currency"],

                "original_ssp_revenue_usd":
                    from_cents(original_ssp),

                "original_dsp_revenue_usd":
                    from_cents(original_dsp),

                "original_discrepancy_usd":
                    from_cents(original_gap),

                "approved_deductions_usd":
                    from_cents(deductions),

                "approved_dsp_corrections_usd":
                    from_cents(corrections),

                "adjusted_ssp_revenue_usd":
                    from_cents(adjusted_ssp),

                "adjusted_dsp_revenue_usd":
                    from_cents(adjusted_dsp),

                "remaining_discrepancy_usd":
                    "0.00",

                "unallocated_discrepancy_usd":
                    "0.00",

                "final_reconciled_revenue_usd":
                    from_cents(adjusted_ssp),

                "closure_status": "CLOSED",

                "closed_by": reviewer,

                "closed_at": closed_at,

                "closure_notes": notes,

                "cases": case_balances,

                "approved_adjustments":
                    approved_records,

                "deduction_communication_status": (
                    "PENDING"
                    if deductions > 0
                    else "NOT_REQUIRED"
                ),

                "invoice_ready": False,

                "is_synthetic": True
            }

            content = canonical_bytes(snapshot)

            digest = sha256(content)

            connection.execute(
                """
                INSERT INTO period_closures (
                    period_id,
                    final_revenue_cents,
                    closed_by,
                    closed_at,
                    snapshot_json,
                    snapshot_sha256,
                    is_synthetic
                )
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    period_id,
                    adjusted_ssp,
                    reviewer,
                    closed_at,
                    content.decode("utf-8"),
                    digest,
                    1
                )
            )

            connection.execute(
                """
                INSERT INTO audit_log (
                    entity_type,
                    entity_id,
                    event_type,
                    actor,
                    details,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    "PERIOD",
                    period_id,
                    "PERIOD_CLOSED",
                    reviewer,
                    json.dumps({
                        "final_revenue_usd":
                            from_cents(adjusted_ssp),
                        "snapshot_sha256": digest,
                        "notes": notes,
                        "invoice_ready": False
                    }),
                    closed_at
                )
            )

            return snapshot, True

    # -----------------------------------------
    # 7. Closure-aware financial summary
    # -----------------------------------------

    def get_summary(self, period_id):

        summary = self.ledger.get_period_summary(
            period_id
        )

        closure = self.get_closure(period_id)

        if closure is None:

            summary["deduction_communication_status"] = (
                "NOT_STARTED"
            )

            return summary

        require(
            summary["adjusted_ssp_revenue_usd"]
            == closure["final_reconciled_revenue_usd"]
            and summary["adjusted_dsp_revenue_usd"]
            == closure["final_reconciled_revenue_usd"],
            "Current ledger does not match closure snapshot."
        )

        summary.update({
            "final_reconciled_revenue_usd":
                closure["final_reconciled_revenue_usd"],

            "closure_status": "CLOSED",

            "closed_by": closure["closed_by"],

            "closed_at": closure["closed_at"],

            "deduction_communication_status":
                closure["deduction_communication_status"],

            "invoice_ready": False
        })

        return summary

    # -----------------------------------------
    # 8. Export final reconciliation snapshot
    # -----------------------------------------

    def export_closure(self, period_id):

        snapshot = self.get_closure(period_id)

        require(
            snapshot is not None,
            "Period has not been closed."
        )

        output_dir = (
            self.root
            / "data"
            / "processed"
        )

        output_dir.mkdir(
            parents=True,
            exist_ok=True
        )

        path = (
            output_dir
            / f"financial_closure_{period_id}.json"
        )

        content = canonical_bytes(snapshot)

        if path.exists():

            require(
                path.read_bytes() == content,
                "Existing closure export differs "
                "from the database snapshot."
            )

        else:

            with path.open("xb") as file:

                file.write(content)

        return path
