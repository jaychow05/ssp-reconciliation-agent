"""Read-only portfolio reporting and deterministic action prioritization."""
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
import csv
import json
import shutil
import sqlite3
import tempfile

from orchestration.registry import validate_month, require, period_id
from orchestration.storage import PortfolioStore, TABLES, money, canonical
from orchestration.financial_view import _view, unavailable, amount

ZERO = Decimal(0)
PRIORITIES = {"P0": 0, "P1": 1, "P2": 2, "P3": 3, "NONE": 4}


def text_money(value):
    return None if value is None else format(value, "f")


def sum_money(rows, key):
    return sum((money(row[key]) for row in rows if row.get(key) is not None), ZERO)


@contextmanager
def read_db(path):
    path = Path(path).resolve()
    require(path.is_file(), f"Database not found: {path}")
    conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=15)
    conn.row_factory = sqlite3.Row
    try:
        conn.execute("PRAGMA query_only=ON")
        conn.execute("BEGIN")
        yield conn
    finally:
        conn.close()


class ReadOnlyStore(PortfolioStore):
    """Reuse Stage 9C query logic without ever invoking schema initialization."""
    def __init__(self, path):
        self.db_path = Path(path).resolve()

    def connection(self, write=False):
        require(not write, "Reporting is read-only")
        return read_db(self.db_path)

    def snapshot(self, month):
        with self.connection() as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            require(tables == set(TABLES), "Unexpected portfolio store schema")
            require([r[0] for r in conn.execute("SELECT version FROM store_schema")] == [1], "Unsupported store schema")
            observations = []
            for row in self._latest_periods(conn, month):
                config = conn.execute("SELECT config_sha256 FROM runs WHERE run_id=?", (row["run_id"],)).fetchone()
                observations.append({**json.loads(row["payload_json"]), "run_id": row["run_id"],
                                     "config_sha256": config["config_sha256"]})
            cases = self._get_cases(conn, month)
            for case in cases:
                record = conn.execute("SELECT policy_json FROM case_observations WHERE run_id=? AND case_key=?",
                                      (case["observation_run_id"], case["case_key"])).fetchone()
                case["policy"] = json.loads(record["policy_json"]) if record and record["policy_json"] else None
            return observations, cases


class StoredPartner:
    def __init__(self, row):
        self.partner_id = row["partner_id"]
        self.canonical_partner = row["partner"]
        self.currency = row["currency"]

    def period_id(self, month):
        return period_id(self.partner_id, month)


def finance_snapshot(path, rows, month):
    """Read current synthetic ledger position; only approved entries affect balances."""
    results = {}
    try:
        with read_db(path) as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            require({"reconciliation_periods", "financial_cases", "financial_adjustments"}.issubset(tables),
                    "Incomplete finance schema")
            for row in rows:
                partner = StoredPartner(row)
                pid = row["period_id"]
                try:
                    view = _view(conn, tables, partner, month)
                    if view["status"] in ("OPEN", "CLOSED"):
                        ledger = conn.execute("SELECT original_ssp_cents,original_dsp_cents FROM reconciliation_periods WHERE period_id=?",
                                              (pid,)).fetchone()
                        adjustments = conn.execute("""SELECT a.* FROM financial_adjustments a
                           JOIN financial_cases c ON c.case_id=a.case_id WHERE c.period_id=?""", (pid,)).fetchall()
                        cases = conn.execute("SELECT case_id,original_gap_cents FROM financial_cases WHERE period_id=?", (pid,)).fetchall()
                        def adjustment_sum(kind, states):
                            return sum(a["amount_cents"] for a in adjustments if a["adjustment_type"] == kind and a["status"] in states)
                        deductions = adjustment_sum("IVT_DEDUCTION", {"APPROVED"})
                        corrections = adjustment_sum("DSP_REVENUE_CORRECTION", {"APPROVED"})
                        original = ledger["original_ssp_cents"] - ledger["original_dsp_cents"]
                        remaining = original - deductions - corrections
                        pending = sum(a["status"] in {"PROPOSED", "VERIFIED"} for a in adjustments)
                        unresolved_case = [c["original_gap_cents"] - sum(a["amount_cents"] for a in adjustments
                            if a["case_id"] == c["case_id"] and a["status"] == "APPROVED") for c in cases]
                        unallocated = original - sum(c["original_gap_cents"] for c in cases)
                        require(sum(unresolved_case)+unallocated == remaining, "Ledger gap identity failed")
                        if view["status"] == "CLOSED":
                            # The closure snapshot is authoritative; compare to live approved ledger.
                            require(remaining == 0 and unallocated == 0 and all(x == 0 for x in unresolved_case)
                                    and pending == 0 and money(view["final_reconciled_revenue_usd"]) ==
                                    money(amount(ledger["original_ssp_cents"]-deductions)), "Closed ledger balances conflict")
                        view.update(approved_deductions_usd=amount(deductions),
                                    approved_corrections_usd=amount(corrections),
                                    pending_deductions_usd=amount(adjustment_sum("IVT_DEDUCTION", {"PROPOSED","VERIFIED"})),
                                    pending_corrections_usd=amount(adjustment_sum("DSP_REVENUE_CORRECTION", {"PROPOSED","VERIFIED"})),
                                    pending_adjustment_count=pending, remaining_net_gap_usd=amount(remaining),
                                    unallocated_gap_usd=amount(unallocated),
                                    remaining_absolute_case_and_unallocated_usd=amount(sum(abs(x) for x in unresolved_case)+abs(unallocated)))
                    results[pid] = view
                except (ValueError, KeyError, TypeError, ArithmeticError, sqlite3.Error) as exc:
                    results[pid] = unavailable(exc)
    except (ValueError, OSError, sqlite3.Error) as exc:
        results = {row["period_id"]: unavailable(exc) for row in rows}
    return results


def priority(row):
    """Priority reflects process blockers, then discrepancy triage; never an approval."""
    live, status = row["finance_status"], row["job_status"]
    if live == "UNAVAILABLE" or row["finance_state_conflict"]:
        return "P0", "Finance", "Verify financial database and period identity"
    if row["configuration_state"] != "CURRENT":
        return "P0", "SSP AdOps", "Review registry configuration and run a fresh batch"
    if status != "COMPLETED":
        return "P0", "SSP AdOps", "Obtain or repair reports and rerun reconciliation"
    if row["closed_baseline_match"] is False:
        return "P0", "Finance", "Review changed closed-period inputs; do not reopen automatically"
    if row["finance_snapshot_changed"]:
        return "P0", "SSP AdOps", "Refresh batch and sync to align analytical and financial state"
    if live == "CLOSED":
        if row["invoice_status"] == "MISMATCH":
            return "P1", "Finance", "Request invoice correction against closed revenue"
        if row["billing_status"] != "RECONCILED":
            return "P1", "Finance / AdOps", "Complete deduction communication and invoice checks"
        return "NONE", "", "No current action"
    if live == "OPEN":
        if row["ledger_baseline_match"] is False:
            return "P0", "Finance", "Resolve report and ledger baseline difference"
        return "P1", "Finance", "Review recorded ledger balances, pending adjustments and evidence"
    if row["missing_records"] or row["active_cases"] or row["operational_status"] in ("Investigation required", "Missing data", "Manual review"):
        return "P1", "SSP AdOps", "Investigate discrepancy and obtain supporting evidence"
    if money(row["original_absolute_row_gap_usd"]) > 0 or row["absolute_impression_gap"] > 0:
        return "P2", "Finance / AdOps", "Review discrepancy and contractual billing basis; tolerance is not approval"
    return "P3", "Finance", "Review matched source totals and contract before closure"


def build_portfolio(store_path, finance_path, registry, month):
    validate_month(month)
    stored, cases = ReadOnlyStore(store_path).snapshot(month)
    # Combine expected active jobs with historical month periods, without counting one partner twice.
    rows = {r["period_id"]: r for r in stored}
    for p in registry.partners.values():
        if p.enabled and month in p.reports and p.period_id(month) not in rows:
            rows[p.period_id(month)] = {
                "partner_id": p.partner_id, "partner": p.canonical_partner, "period_id": p.period_id(month),
                "currency": p.currency, "status": "NO_IMPORTED_RUN", "report_checks": {},
                "finance": {"status": "UNAVAILABLE"}, "run_id": None, "config_sha256": None}
    live = finance_snapshot(finance_path, list(rows.values()), month)
    partners, case_queue, evidence_queue = [], [], []
    for pid, obs in sorted(rows.items()):
        f = live[pid]
        current = registry.partners.get(obs["partner_id"])
        config = ("CURRENT" if current and current.enabled and month in current.reports
                  and current.canonical_partner == obs["partner"] and obs["config_sha256"] == registry.config_sha256
                  else "NO_IMPORTED_RUN" if obs["run_id"] is None else "REVIEW_REQUIRED")
        completed = obs["status"] == "COMPLETED"
        original_ssp = money(obs["ssp_revenue_usd"]) if completed else None
        original_dsp = money(obs["dsp_revenue_usd"]) if completed else None
        raw_gap = money(obs["original_gap_usd"]) if completed else None
        raw_abs = money(obs["original_absolute_row_gap_usd"]) if completed else None
        baseline_match = None
        if completed and f["status"] in ("OPEN", "CLOSED"):
            baseline_match = (original_ssp == money(f["original_ssp_revenue_usd"])
                              and original_dsp == money(f["original_dsp_revenue_usd"]))
        closed_match = None
        if completed and f["status"] == "CLOSED":
            closed_match = baseline_match and all(
                f["closure_source_hashes"].get(obs["report_checks"][s]["path"]) ==
                obs["report_checks"][s]["sha256"] for s in ("SSP", "DSP"))
        stored_finance = obs["finance"]["status"]
        conflict = ((stored_finance in ("OPEN", "CLOSED") and f["status"] == "NOT_REGISTERED")
                    or (stored_finance == "CLOSED" and f["status"] == "OPEN"))
        changed = stored_finance != f["status"]
        active = [c for c in cases if c["period_id"] == pid and c["active"]] if (
            completed and f["status"] == stored_finance == "NOT_REGISTERED" and config == "CURRENT") else []
        provisional = raw_gap if completed and f["status"] == stored_finance == "NOT_REGISTERED" and config == "CURRENT" else None
        row = {
            "period_id": pid, "partner_id": obs["partner_id"], "partner": obs["partner"], "month": month,
            "currency": "USD", "analysis_run_id": obs["run_id"], "job_status": obs["status"],
            "configuration_state": config, "operational_status": obs.get("operational_status"),
            "stored_finance_status": stored_finance, "finance_status": f["status"],
            "finance_state_conflict": conflict, "finance_snapshot_changed": changed,
            "ledger_baseline_match": baseline_match, "closed_baseline_match": closed_match,
            "billing_status": f["billing_status"], "invoice_status": f.get("invoice_status"),
            "deduction_communication_status": f.get("deduction_communication_status"),
            "original_ssp_revenue_usd": text_money(original_ssp), "original_dsp_revenue_usd": text_money(original_dsp),
            "original_net_gap_usd": text_money(raw_gap), "original_absolute_row_gap_usd": text_money(raw_abs),
            "original_gap_pct": obs.get("gap_pct") if completed else None,
            "absolute_impression_gap": obs.get("absolute_impression_gap") if completed else None,
            "missing_records": obs.get("missing_records") if completed else None,
            "provisional_net_gap_usd": text_money(provisional),
            "provisional_absolute_row_gap_usd": text_money(raw_abs if provisional is not None else None),
            "recorded_closed_revenue_usd": f.get("final_reconciled_revenue_usd"),
            "recorded_remaining_net_gap_usd": f.get("remaining_net_gap_usd"),
            "recorded_remaining_absolute_case_and_unallocated_usd": f.get("remaining_absolute_case_and_unallocated_usd"),
            "approved_deductions_usd": f.get("approved_deductions_usd"),
            "approved_corrections_usd": f.get("approved_corrections_usd"),
            "pending_deductions_usd": f.get("pending_deductions_usd"),
            "pending_corrections_usd": f.get("pending_corrections_usd"),
            "pending_adjustment_count": f.get("pending_adjustment_count"),
            "active_cases": len(active), "held_or_historical_cases": sum(c["period_id"] == pid for c in cases)-len(active),
            "outside_case_gap_usd": obs.get("outside_case_gap_usd") if completed else None,
            "report_checks": obs["report_checks"], "finance_error": f.get("error"),
            "financial_approval_performed": False
        }
        rank, owner, next_step = priority(row)
        row.update(priority=rank, owner=owner, next_action=next_step)
        partners.append(row)
        for c in active:
            state = c["state"]
            draft = c["policy"]
            missing = []
            if draft:
                context = draft["context"]
                result = draft["investigation"]["policy_investigation"]
                missing = list(dict.fromkeys(context["missing_evidence"] + result["missing_evidence"]))
            if state == "EVIDENCE_REQUESTED":
                action = "Follow up on recorded request; verify received evidence"
            elif state == "FINANCE_REVIEW_REQUESTED":
                action = "Finance review request recorded; verify evidence before any approval"
            elif state == "IN_REVIEW":
                action = "Continue investigation and collect missing evidence"
            else:
                action = "Assign reviewer and request supporting evidence"
            item = {k:v for k,v in c.items() if k != "policy"}
            item.update(priority="P1", owner="Finance" if state == "FINANCE_REVIEW_REQUESTED" else "SSP AdOps",
                        next_action=action, missing_evidence_count=len(missing) if draft else None,
                        evidence_status="DRAFT_GAPS_RECORDED" if draft else "POLICY_UNAVAILABLE",
                        financial_approval_performed=False)
            case_queue.append(item)
            for need in missing:
                evidence_queue.append({"period_id": pid, "case_key": c["case_key"], "scoped_case_id": c["scoped_case_id"],
                                       "version_sha256": c["version_sha256"], "case_state": state,
                                       "evidence_needed": need, "status": "UNVERIFIED_REQUIREMENT",
                                       "owner": "SSP AdOps", "actual_request_sent": "UNKNOWN"})
    def impact(row):
        # Sort within priority by known gross measure, not signed/net offsets.
        value = row["recorded_remaining_absolute_case_and_unallocated_usd"] if row["finance_status"] == "OPEN" else row["provisional_absolute_row_gap_usd"]
        return money(value) if value is not None else ZERO
    partners.sort(key=lambda r: (PRIORITIES[r["priority"]], -impact(r), r["period_id"]))
    case_queue.sort(key=lambda r: (-money(r["absolute_revenue_gap_usd"]), r["case_key"]))
    evidence_queue.sort(key=lambda r: (r["period_id"], r["evidence_needed"], r["case_key"]))
    analyzed = [r for r in partners if r["job_status"] == "COMPLETED"]
    provisional = [r for r in partners if r["provisional_net_gap_usd"] is not None]
    open_ledger = [r for r in partners if r["finance_status"] == "OPEN"]
    closed = [r for r in partners if r["finance_status"] == "CLOSED"]
    pending_unknown = [r for r in partners if r["finance_status"] == "UNAVAILABLE" or
                       r["finance_state_conflict"] or (r["finance_status"] == "NOT_REGISTERED" and r not in provisional)]
    def covered_total(group, key, unknown=False):
        return None if not group and unknown else text_money(sum_money(group, key))
    totals = {
        "original_ssp_revenue_usd": covered_total(analyzed, "original_ssp_revenue_usd", bool(partners)),
        "original_dsp_revenue_usd": covered_total(analyzed, "original_dsp_revenue_usd", bool(partners)),
        "original_net_gap_usd": covered_total(analyzed, "original_net_gap_usd", bool(partners)),
        "original_absolute_row_gap_usd": covered_total(analyzed, "original_absolute_row_gap_usd", bool(partners)),
        "recorded_closed_revenue_usd": covered_total(closed, "recorded_closed_revenue_usd", any(r["finance_status"] == "UNAVAILABLE" for r in partners)),
        "provisional_unregistered_net_gap_usd": covered_total(provisional, "provisional_net_gap_usd", bool(pending_unknown)),
        "provisional_unregistered_absolute_row_gap_usd": covered_total(provisional, "provisional_absolute_row_gap_usd", bool(pending_unknown)),
        "recorded_open_ledger_net_gap_usd": covered_total(open_ledger, "recorded_remaining_net_gap_usd", any(r["finance_status"] == "UNAVAILABLE" for r in partners)),
        "recorded_open_ledger_absolute_case_and_unallocated_usd": covered_total(open_ledger, "recorded_remaining_absolute_case_and_unallocated_usd", any(r["finance_status"] == "UNAVAILABLE" for r in partners)),
        "recorded_pending_deductions_usd": covered_total(open_ledger, "pending_deductions_usd", any(r["finance_status"] == "UNAVAILABLE" for r in partners)),
        "recorded_pending_corrections_usd": covered_total(open_ledger, "pending_corrections_usd", any(r["finance_status"] == "UNAVAILABLE" for r in partners))
    }
    return {"schema_version": 1, "is_synthetic": True, "month": month, "generated_at": datetime.now(timezone.utc).isoformat(),
            "config_sha256": registry.config_sha256, "financial_approval_performed": False,
            "totals_scope": {
                "original": "Latest completed stored analyses only; includes historical closed periods",
                "provisional": "Current-config completed analyses with unregistered period in both store and live ledger",
                "recorded": "Readable live ledger periods only; open net and absolute case residuals are not raw report gaps",
                "unknown": "Unavailable or excluded periods are not zero. Null total means no known observations in an incomplete scope."
            },
            "coverage": {"periods": len(partners), "analyzed": len(analyzed), "closed": len(closed),
                         "billing_reconciled": sum(r["billing_status"] == "RECONCILED" for r in closed),
                         "provisional_unregistered": len(provisional), "open_ledger": len(open_ledger),
                         "unknown_exposure_periods": len(pending_unknown),
                         "action_required_periods": sum(r["priority"] != "NONE" for r in partners),
                         "active_case_count": len(case_queue), "evidence_requirement_rows": len(evidence_queue),
                         "policy_unavailable_cases": sum(r["evidence_status"] == "POLICY_UNAVAILABLE" for r in case_queue)},
            "priorities": {p: sum(r["priority"] == p for r in partners) for p in PRIORITIES},
            "totals": totals, "partners": partners, "case_queue": case_queue, "evidence_queue": evidence_queue}


def write_csv(path, rows, fields):
    with path.open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            # Avoid Excel formula execution for untrusted text while leaving numeric amounts numeric.
            out = {}
            for key, value in row.items():
                if isinstance(value, (dict, list)):
                    value = canonical(value)
                if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
                    try:
                        numeric = Decimal(value).is_finite()
                    except ArithmeticError:
                        numeric = False
                    if not numeric:
                        value = "'" + value
                out[key] = value
            writer.writerow(out)


def export_portfolio(root, report):
    month = validate_month(report["month"])
    root = Path(root).resolve()
    parent = root / "data/processed/stage9/portfolio_reports" / month
    require(parent.resolve().is_relative_to(root), "Output path escapes project")
    parent.mkdir(parents=True, exist_ok=True)
    name = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid4().hex[:12]
    staging = Path(tempfile.mkdtemp(prefix=".building-", dir=parent))
    destination = parent / name
    try:
        (staging / "portfolio_report.json").write_text(json.dumps(report, indent=2, ensure_ascii=False, allow_nan=False)+"\n", encoding="utf-8")
        partner_fields = list(report["partners"][0]) if report["partners"] else ["period_id","partner","priority","next_action"]
        case_fields = list(report["case_queue"][0]) if report["case_queue"] else ["case_key","period_id","state","next_action"]
        evidence_fields = ["period_id","case_key","scoped_case_id","version_sha256","case_state","evidence_needed","status","owner","actual_request_sent"]
        write_csv(staging / "partner_summary.csv", report["partners"], partner_fields)
        write_csv(staging / "partner_action_queue.csv", [r for r in report["partners"] if r["priority"] != "NONE"], partner_fields)
        write_csv(staging / "case_priority_queue.csv", report["case_queue"], case_fields)
        write_csv(staging / "evidence_requirements.csv", report["evidence_queue"], evidence_fields)
        staging.rename(destination)
        return destination
    finally:
        if staging.exists():
            shutil.rmtree(staging)
