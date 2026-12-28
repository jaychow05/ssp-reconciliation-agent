
import sqlite3

from pathlib import Path
from contextlib import contextmanager


BASE_DIR = Path(__file__).resolve().parent.parent

DEFAULT_DB_PATH = (
    BASE_DIR
    / "data"
    / "database"
    / "reconciliation.db"
)


SCHEMA = """
CREATE TABLE IF NOT EXISTS reconciliation_periods (
    period_id TEXT PRIMARY KEY,
    partner TEXT NOT NULL,
    month TEXT NOT NULL,
    currency TEXT NOT NULL CHECK(currency = 'USD'),
    original_ssp_cents INTEGER NOT NULL
        CHECK(original_ssp_cents >= 0),
    original_dsp_cents INTEGER NOT NULL
        CHECK(original_dsp_cents >= 0),
    is_synthetic INTEGER NOT NULL
        CHECK(is_synthetic = 1),
    created_at TEXT NOT NULL,
    UNIQUE(partner, month, currency)
);

CREATE TABLE IF NOT EXISTS financial_cases (
    case_id TEXT PRIMARY KEY,
    period_id TEXT NOT NULL,
    original_gap_cents INTEGER NOT NULL,
    description TEXT NOT NULL,
    created_at TEXT NOT NULL,
    FOREIGN KEY(period_id)
        REFERENCES reconciliation_periods(period_id)
);

CREATE TABLE IF NOT EXISTS financial_adjustments (
    adjustment_id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,

    adjustment_type TEXT NOT NULL CHECK(
        adjustment_type IN (
            'IVT_DEDUCTION',
            'DSP_REVENUE_CORRECTION'
        )
    ),

    amount_cents INTEGER NOT NULL
        CHECK(amount_cents > 0),

    evidence_ref TEXT NOT NULL,
    description TEXT NOT NULL,

    status TEXT NOT NULL CHECK(
        status IN (
            'PROPOSED',
            'VERIFIED',
            'APPROVED',
            'REJECTED'
        )
    ),

    proposed_by TEXT NOT NULL,
    proposed_at TEXT NOT NULL,

    verified_by TEXT,
    verified_at TEXT,
    verification_ref TEXT,
    verification_notes TEXT,

    approved_by TEXT,
    approved_at TEXT,
    approval_notes TEXT,

    rejected_by TEXT,
    rejected_at TEXT,
    rejection_reason TEXT,

    FOREIGN KEY(case_id)
        REFERENCES financial_cases(case_id),

    UNIQUE(
        case_id,
        adjustment_type,
        evidence_ref
    )
);

CREATE TABLE IF NOT EXISTS audit_log (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    entity_type TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    event_type TEXT NOT NULL,
    actor TEXT NOT NULL,
    details TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TRIGGER IF NOT EXISTS protect_period_update
BEFORE UPDATE ON reconciliation_periods
BEGIN
    SELECT RAISE(
        ABORT,
        'Original reconciliation periods are immutable'
    );
END;

CREATE TRIGGER IF NOT EXISTS protect_period_delete
BEFORE DELETE ON reconciliation_periods
BEGIN
    SELECT RAISE(
        ABORT,
        'Original reconciliation periods cannot be deleted'
    );
END;

CREATE TRIGGER IF NOT EXISTS protect_case_update
BEFORE UPDATE ON financial_cases
BEGIN
    SELECT RAISE(
        ABORT,
        'Original financial cases are immutable'
    );
END;

CREATE TRIGGER IF NOT EXISTS protect_case_delete
BEFORE DELETE ON financial_cases
BEGIN
    SELECT RAISE(
        ABORT,
        'Original financial cases cannot be deleted'
    );
END;

CREATE TRIGGER IF NOT EXISTS protect_adjustment_values
BEFORE UPDATE OF
    adjustment_id,
    case_id,
    adjustment_type,
    amount_cents,
    evidence_ref,
    description,
    proposed_by,
    proposed_at
ON financial_adjustments
BEGIN
    SELECT RAISE(
        ABORT,
        'Original adjustment values are immutable'
    );
END;

CREATE TRIGGER IF NOT EXISTS protect_final_adjustments
BEFORE UPDATE ON financial_adjustments
WHEN OLD.status IN ('APPROVED', 'REJECTED')
BEGIN
    SELECT RAISE(
        ABORT,
        'Final adjustments cannot be modified'
    );
END;

CREATE TRIGGER IF NOT EXISTS protect_adjustment_delete
BEFORE DELETE ON financial_adjustments
BEGIN
    SELECT RAISE(
        ABORT,
        'Financial adjustments cannot be deleted'
    );
END;

CREATE TRIGGER IF NOT EXISTS protect_audit_update
BEFORE UPDATE ON audit_log
BEGIN
    SELECT RAISE(
        ABORT,
        'Audit records cannot be modified'
    );
END;

CREATE TRIGGER IF NOT EXISTS protect_audit_delete
BEFORE DELETE ON audit_log
BEGIN
    SELECT RAISE(
        ABORT,
        'Audit records cannot be deleted'
    );
END;
"""


def connect(db_path=DEFAULT_DB_PATH):

    path = Path(db_path)

    path.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    connection = sqlite3.connect(
        str(path),
        timeout=30
    )

    connection.row_factory = sqlite3.Row

    connection.execute(
        "PRAGMA foreign_keys = ON"
    )

    return connection


def initialize_database(db_path=DEFAULT_DB_PATH):

    connection = connect(db_path)

    try:

        connection.executescript(SCHEMA)

        connection.commit()

    finally:

        connection.close()

    return Path(db_path)


@contextmanager
def transaction(db_path=DEFAULT_DB_PATH):

    connection = connect(db_path)

    try:

        connection.execute("BEGIN IMMEDIATE")

        yield connection

        connection.commit()

    except Exception:

        connection.rollback()

        raise

    finally:

        connection.close()
