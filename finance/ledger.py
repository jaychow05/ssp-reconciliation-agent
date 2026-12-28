
import json
import re

from decimal import Decimal, InvalidOperation
from datetime import datetime, timezone

from finance.database import (
    DEFAULT_DB_PATH,
    initialize_database,
    transaction
)


def utc_now():

    return datetime.now(
        timezone.utc
    ).isoformat()


def required_text(value, field_name):

    if not isinstance(value, str):

        raise ValueError(
            f"{field_name} must be text."
        )

    value = value.strip()

    if not value:

        raise ValueError(
            f"{field_name} is required."
        )

    return value


def to_cents(value):

    try:

        amount = Decimal(str(value))

        if not amount.is_finite():

            raise ValueError(
                "Amount must be finite."
            )

        cents = amount * Decimal("100")

        if cents != cents.to_integral_value():

            raise ValueError(
                "Maximum two decimal places allowed."
            )

        return int(cents)

    except InvalidOperation as error:

        raise ValueError(
            "Invalid monetary amount."
        ) from error


def from_cents(value):

    return format(
        Decimal(value) / Decimal("100"),
        ".2f"
    )


class FinancialLedger:

    def __init__(self, db_path=DEFAULT_DB_PATH):

        self.db_path = db_path

        initialize_database(db_path)

    def _audit(
        self,
        connection,
        entity_type,
        entity_id,
        event_type,
        actor,
        details
    ):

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
                entity_type,
                entity_id,
                event_type,
                actor,
                json.dumps(
                    details,
                    default=str
                ),
                utc_now()
            )
        )

    # -----------------------------------------
    # 1. Create reconciliation period
    # -----------------------------------------

    def create_period(
        self,
        period_id,
        partner,
        month,
        ssp_revenue,
        dsp_revenue,
        actor,
        is_synthetic=False
    ):

        if is_synthetic is not True:

            raise ValueError(
                "Only synthetic periods are allowed."
            )

        period_id = required_text(
            period_id, "Period ID"
        )

        partner = required_text(
            partner, "Partner"
        ).casefold()

        actor = required_text(
            actor, "Actor"
        )

        if not re.fullmatch(
            r"\d{4}-(0[1-9]|1[0-2])",
            month
        ):

            raise ValueError(
                "Month must use YYYY-MM format."
            )

        ssp_cents = to_cents(ssp_revenue)
        dsp_cents = to_cents(dsp_revenue)

        if min(ssp_cents, dsp_cents) < 0:

            raise ValueError(
                "Original revenue cannot be negative."
            )

        with transaction(self.db_path) as connection:

            existing = connection.execute(
                """
                SELECT *
                FROM reconciliation_periods
                WHERE period_id = ?
                """,
                (period_id,)
            ).fetchone()

            if existing:

                expected = (
                    partner,
                    month,
                    ssp_cents,
                    dsp_cents
                )

                actual = (
                    existing["partner"],
                    existing["month"],
                    existing["original_ssp_cents"],
                    existing["original_dsp_cents"]
                )

                if actual != expected:

                    raise ValueError(
                        "Period already exists "
                        "with different original values."
                    )

                return False

            connection.execute(
                """
                INSERT INTO reconciliation_periods (
                    period_id,
                    partner,
                    month,
                    currency,
                    original_ssp_cents,
                    original_dsp_cents,
                    is_synthetic,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    period_id,
                    partner,
                    month,
                    "USD",
                    ssp_cents,
                    dsp_cents,
                    1,
                    utc_now()
                )
            )

            self._audit(
                connection,
                "PERIOD",
                period_id,
                "PERIOD_CREATED",
                actor,
                {
                    "partner": partner,
                    "month": month,
                    "ssp_revenue": from_cents(ssp_cents),
                    "dsp_revenue": from_cents(dsp_cents)
                }
            )

            return True

    # -----------------------------------------
    # 2. Register financial case
    # -----------------------------------------

    def create_case(
        self,
        case_id,
        period_id,
        original_gap,
        description,
        actor
    ):

        case_id = required_text(
            case_id, "Case ID"
        )

        description = required_text(
            description, "Description"
        )

        actor = required_text(
            actor, "Actor"
        )

        gap_cents = to_cents(original_gap)

        with transaction(self.db_path) as connection:

            existing = connection.execute(
                """
                SELECT *
                FROM financial_cases
                WHERE case_id = ?
                """,
                (case_id,)
            ).fetchone()

            if existing:

                if (
                    existing["period_id"] != period_id
                    or existing["original_gap_cents"]
                    != gap_cents
                    or existing["description"]
                    != description
                ):

                    raise ValueError(
                        "Case already exists "
                        "with different values."
                    )

                return False

            period = connection.execute(
                """
                SELECT period_id
                FROM reconciliation_periods
                WHERE period_id = ?
                """,
                (period_id,)
            ).fetchone()

            if not period:

                raise ValueError(
                    "Reconciliation period not found."
                )

            connection.execute(
                """
                INSERT INTO financial_cases (
                    case_id,
                    period_id,
                    original_gap_cents,
                    description,
                    created_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    case_id,
                    period_id,
                    gap_cents,
                    description,
                    utc_now()
                )
            )

            self._audit(
                connection,
                "CASE",
                case_id,
                "CASE_CREATED",
                actor,
                {
                    "period_id": period_id,
                    "original_gap":
                        from_cents(gap_cents)
                }
            )

            return True

    # -----------------------------------------
    # 3. Propose financial adjustment
    # -----------------------------------------

    def propose_adjustment(
        self,
        adjustment_id,
        case_id,
        adjustment_type,
        amount,
        evidence_ref,
        description,
        actor
    ):

        adjustment_id = required_text(
            adjustment_id, "Adjustment ID"
        )

        evidence_ref = required_text(
            evidence_ref, "Evidence reference"
        )

        description = required_text(
            description, "Description"
        )

        actor = required_text(
            actor, "Actor"
        )

        if adjustment_type not in {
            "IVT_DEDUCTION",
            "DSP_REVENUE_CORRECTION"
        }:

            raise ValueError(
                "Unsupported adjustment type."
            )

        amount_cents = to_cents(amount)

        if amount_cents <= 0:

            raise ValueError(
                "Adjustment amount must be positive."
            )

        with transaction(self.db_path) as connection:

            case = connection.execute(
                """
                SELECT *
                FROM financial_cases
                WHERE case_id = ?
                """,
                (case_id,)
            ).fetchone()

            if not case:

                raise ValueError(
                    "Financial case not found."
                )

            existing = connection.execute(
                """
                SELECT *
                FROM financial_adjustments
                WHERE adjustment_id = ?
                """,
                (adjustment_id,)
            ).fetchone()

            if existing:

                expected = (
                    case_id,
                    adjustment_type,
                    amount_cents,
                    evidence_ref,
                    description
                )

                actual = (
                    existing["case_id"],
                    existing["adjustment_type"],
                    existing["amount_cents"],
                    existing["evidence_ref"],
                    existing["description"]
                )

                if actual != expected:

                    raise ValueError(
                        "Adjustment ID already exists "
                        "with different values."
                    )

                return False

            duplicate = connection.execute(
                """
                SELECT adjustment_id
                FROM financial_adjustments
                WHERE case_id = ?
                  AND adjustment_type = ?
                  AND evidence_ref = ?
                """,
                (
                    case_id,
                    adjustment_type,
                    evidence_ref
                )
            ).fetchone()

            if duplicate:

                raise ValueError(
                    "Duplicate adjustment evidence."
                )

            if case["original_gap_cents"] <= 0:

                raise ValueError(
                    "This adjustment type requires "
                    "a positive SSP-DSP discrepancy."
                )

            if amount_cents > case["original_gap_cents"]:

                raise ValueError(
                    "Adjustment exceeds case discrepancy."
                )

            connection.execute(
                """
                INSERT INTO financial_adjustments (
                    adjustment_id,
                    case_id,
                    adjustment_type,
                    amount_cents,
                    evidence_ref,
                    description,
                    status,
                    proposed_by,
                    proposed_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    adjustment_id,
                    case_id,
                    adjustment_type,
                    amount_cents,
                    evidence_ref,
                    description,
                    "PROPOSED",
                    actor,
                    utc_now()
                )
            )

            self._audit(
                connection,
                "ADJUSTMENT",
                adjustment_id,
                "ADJUSTMENT_PROPOSED",
                actor,
                {
                    "case_id": case_id,
                    "type": adjustment_type,
                    "amount": from_cents(amount_cents),
                    "evidence_ref": evidence_ref
                }
            )

            return True

    # -----------------------------------------
    # 4. Record verification decision
    # -----------------------------------------

    def verify_adjustment(
        self,
        adjustment_id,
        verification_ref,
        notes,
        actor
    ):

        verification_ref = required_text(
            verification_ref,
            "Verification reference"
        )

        notes = required_text(
            notes, "Verification notes"
        )

        actor = required_text(
            actor, "Verifier"
        )

        with transaction(self.db_path) as connection:

            adjustment = self._get_adjustment(
                connection,
                adjustment_id
            )

            if adjustment["status"] != "PROPOSED":

                raise ValueError(
                    "Only proposed adjustments "
                    "can be verified."
                )

            if (
                verification_ref
                == adjustment["evidence_ref"]
            ):

                raise ValueError(
                    "Separate verification evidence "
                    "is required."
                )

            connection.execute(
                """
                UPDATE financial_adjustments
                SET status = 'VERIFIED',
                    verified_by = ?,
                    verified_at = ?,
                    verification_ref = ?,
                    verification_notes = ?
                WHERE adjustment_id = ?
                """,
                (
                    actor,
                    utc_now(),
                    verification_ref,
                    notes,
                    adjustment_id
                )
            )

            self._audit(
                connection,
                "ADJUSTMENT",
                adjustment_id,
                "ADJUSTMENT_VERIFIED",
                actor,
                {
                    "verification_ref":
                        verification_ref,
                    "notes": notes
                }
            )

    # -----------------------------------------
    # 5. Approve verified adjustment
    # -----------------------------------------

    def approve_adjustment(
        self,
        adjustment_id,
        notes,
        actor
    ):

        notes = required_text(
            notes, "Approval notes"
        )

        actor = required_text(
            actor, "Approver"
        )

        with transaction(self.db_path) as connection:

            adjustment = self._get_adjustment(
                connection,
                adjustment_id
            )

            if adjustment["status"] != "VERIFIED":

                raise ValueError(
                    "Only verified adjustments "
                    "can be approved."
                )

            if actor.casefold() in {
                adjustment["proposed_by"].casefold(),
                adjustment["verified_by"].casefold()
            }:

                raise ValueError(
                    "Approver must be different "
                    "from proposer and verifier."
                )

            case = connection.execute(
                """
                SELECT *
                FROM financial_cases
                WHERE case_id = ?
                """,
                (adjustment["case_id"],)
            ).fetchone()

            approved_total = connection.execute(
                """
                SELECT COALESCE(
                    SUM(amount_cents), 0
                ) AS total
                FROM financial_adjustments
                WHERE case_id = ?
                  AND status = 'APPROVED'
                """,
                (adjustment["case_id"],)
            ).fetchone()["total"]

            if (
                approved_total
                + adjustment["amount_cents"]
                > case["original_gap_cents"]
            ):

                raise ValueError(
                    "Approval would exceed "
                    "the case discrepancy."
                )

            if (
                adjustment["adjustment_type"]
                == "IVT_DEDUCTION"
            ):

                period = connection.execute(
                    """
                    SELECT *
                    FROM reconciliation_periods
                    WHERE period_id = ?
                    """,
                    (case["period_id"],)
                ).fetchone()

                approved_deductions = connection.execute(
                    """
                    SELECT COALESCE(
                        SUM(a.amount_cents), 0
                    ) AS total
                    FROM financial_adjustments a
                    JOIN financial_cases c
                      ON a.case_id = c.case_id
                    WHERE c.period_id = ?
                      AND a.status = 'APPROVED'
                      AND a.adjustment_type =
                          'IVT_DEDUCTION'
                    """,
                    (case["period_id"],)
                ).fetchone()["total"]

                if (
                    approved_deductions
                    + adjustment["amount_cents"]
                    > period["original_ssp_cents"]
                ):

                    raise ValueError(
                        "Deduction would create "
                        "negative SSP revenue."
                    )

            connection.execute(
                """
                UPDATE financial_adjustments
                SET status = 'APPROVED',
                    approved_by = ?,
                    approved_at = ?,
                    approval_notes = ?
                WHERE adjustment_id = ?
                """,
                (
                    actor,
                    utc_now(),
                    notes,
                    adjustment_id
                )
            )

            self._audit(
                connection,
                "ADJUSTMENT",
                adjustment_id,
                "ADJUSTMENT_APPROVED",
                actor,
                {
                    "amount": from_cents(
                        adjustment["amount_cents"]
                    ),
                    "notes": notes
                }
            )

    # -----------------------------------------
    # 6. Reject adjustment
    # -----------------------------------------

    def reject_adjustment(
        self,
        adjustment_id,
        reason,
        actor
    ):

        reason = required_text(
            reason, "Rejection reason"
        )

        actor = required_text(
            actor, "Actor"
        )

        with transaction(self.db_path) as connection:

            adjustment = self._get_adjustment(
                connection,
                adjustment_id
            )

            if adjustment["status"] not in {
                "PROPOSED",
                "VERIFIED"
            }:

                raise ValueError(
                    "Adjustment cannot be rejected "
                    "from its current status."
                )

            connection.execute(
                """
                UPDATE financial_adjustments
                SET status = 'REJECTED',
                    rejected_by = ?,
                    rejected_at = ?,
                    rejection_reason = ?
                WHERE adjustment_id = ?
                """,
                (
                    actor,
                    utc_now(),
                    reason,
                    adjustment_id
                )
            )

            self._audit(
                connection,
                "ADJUSTMENT",
                adjustment_id,
                "ADJUSTMENT_REJECTED",
                actor,
                {"reason": reason}
            )

    def _get_adjustment(
        self,
        connection,
        adjustment_id
    ):

        adjustment = connection.execute(
            """
            SELECT *
            FROM financial_adjustments
            WHERE adjustment_id = ?
            """,
            (adjustment_id,)
        ).fetchone()

        if not adjustment:

            raise ValueError(
                "Adjustment not found."
            )

        return adjustment

    # -----------------------------------------
    # 7. Calculate financial position
    # -----------------------------------------

    def get_period_summary(self, period_id):

        with transaction(self.db_path) as connection:

            period = connection.execute(
                """
                SELECT *
                FROM reconciliation_periods
                WHERE period_id = ?
                """,
                (period_id,)
            ).fetchone()

            if not period:

                raise ValueError(
                    "Reconciliation period not found."
                )

            cases = connection.execute(
                """
                SELECT *
                FROM financial_cases
                WHERE period_id = ?
                ORDER BY case_id
                """,
                (period_id,)
            ).fetchall()

            adjustments = connection.execute(
                """
                SELECT a.*
                FROM financial_adjustments a
                JOIN financial_cases c
                  ON a.case_id = c.case_id
                WHERE c.period_id = ?
                ORDER BY a.proposed_at
                """,
                (period_id,)
            ).fetchall()

            deductions = 0
            corrections = 0
            pending_deductions = 0
            pending_corrections = 0

            for adjustment in adjustments:

                amount = adjustment["amount_cents"]

                kind = adjustment["adjustment_type"]

                status = adjustment["status"]

                if status == "APPROVED":

                    if kind == "IVT_DEDUCTION":

                        deductions += amount

                    elif kind == "DSP_REVENUE_CORRECTION":

                        corrections += amount

                elif status in {
                    "PROPOSED",
                    "VERIFIED"
                }:

                    if kind == "IVT_DEDUCTION":

                        pending_deductions += amount

                    elif kind == "DSP_REVENUE_CORRECTION":

                        pending_corrections += amount

            original_ssp = period[
                "original_ssp_cents"
            ]

            original_dsp = period[
                "original_dsp_cents"
            ]

            adjusted_ssp = (
                original_ssp - deductions
            )

            adjusted_dsp = (
                original_dsp + corrections
            )

            original_gap = (
                original_ssp - original_dsp
            )

            remaining_gap = (
                adjusted_ssp - adjusted_dsp
            )

            case_summaries = []

            for case in cases:

                applied = sum(
                    item["amount_cents"]
                    for item in adjustments
                    if (
                        item["case_id"]
                        == case["case_id"]
                        and item["status"]
                        == "APPROVED"
                    )
                )

                case_remaining = (
                    case["original_gap_cents"]
                    - applied
                )

                case_summaries.append({
                    "case_id": case["case_id"],
                    "original_gap_usd": from_cents(
                        case["original_gap_cents"]
                    ),
                    "approved_adjustments_usd":
                        from_cents(applied),
                    "remaining_gap_usd":
                        from_cents(case_remaining),
                    "financially_balanced":
                        case_remaining == 0
                })

            unallocated_gap = (
                original_gap
                - sum(
                    case["original_gap_cents"]
                    for case in cases
                )
            )

            pending_count = sum(
                item["status"] in {
                    "PROPOSED",
                    "VERIFIED"
                }
                for item in adjustments
            )

            all_cases_balanced = all(
                item["financially_balanced"]
                for item in case_summaries
            )

            candidate_ready = (
                remaining_gap == 0
                and unallocated_gap == 0
                and all_cases_balanced
                and pending_count == 0
            )

            return {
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

                "pending_deductions_usd":
                    from_cents(pending_deductions),

                "pending_corrections_usd":
                    from_cents(pending_corrections),

                "approved_deductions_usd":
                    from_cents(deductions),

                "approved_dsp_corrections_usd":
                    from_cents(corrections),

                "adjusted_ssp_revenue_usd":
                    from_cents(adjusted_ssp),

                "adjusted_dsp_revenue_usd":
                    from_cents(adjusted_dsp),

                "remaining_discrepancy_usd":
                    from_cents(remaining_gap),

                "unallocated_discrepancy_usd":
                    from_cents(unallocated_gap),

                "pending_adjustment_count":
                    pending_count,

                "financially_balanced":
                    remaining_gap == 0,

                "reconciled_revenue_candidate_usd": (
                    from_cents(adjusted_ssp)
                    if candidate_ready
                    else None
                ),

                "final_reconciled_revenue_usd": None,

                "closure_status": "OPEN",

                "invoice_ready": False,

                "cases": case_summaries,

                "is_synthetic": True
            }

    # -----------------------------------------
    # 8. Retrieve adjustment records
    # -----------------------------------------

    def list_adjustments(self, period_id):

        with transaction(self.db_path) as connection:

            rows = connection.execute(
                """
                SELECT a.*
                FROM financial_adjustments a
                JOIN financial_cases c
                  ON a.case_id = c.case_id
                WHERE c.period_id = ?
                ORDER BY a.proposed_at
                """,
                (period_id,)
            ).fetchall()

            results = []

            for row in rows:

                item = dict(row)

                item["amount_usd"] = from_cents(
                    item["amount_cents"]
                )

                results.append(item)

            return results

    # -----------------------------------------
    # 9. Retrieve audit trail
    # -----------------------------------------

    def get_audit_log(self):

        with transaction(self.db_path) as connection:

            rows = connection.execute(
                """
                SELECT *
                FROM audit_log
                ORDER BY event_id
                """
            ).fetchall()

            results = []

            for row in rows:

                item = dict(row)

                item["details"] = json.loads(
                    item["details"]
                )

                results.append(item)

            return results
