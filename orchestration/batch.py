"""Execute existing reconciliation engines in isolated, versioned run folders."""
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
import hashlib
import json
import csv
import shutil
import tempfile

import pandas as pd

from engine.reconciliation import build_reconciliation_reports
from engine.decomposition import decompose_revenue, summarize_decomposition
from engine.anomaly_detection import detect_anomalies, cluster_anomalies
from agent.evidence import EvidenceStore, EVIDENCE_FILES
from agent.tools import build_investigation_context
from agent.hybrid import HybridInvestigationAgent
from orchestration.registry import SOURCES, validate_month, scoped_case_id, require, resolve_report
from orchestration.preflight import load_partner_report
from orchestration.financial_view import read_financial_views

ZERO = Decimal("0")


def text_amount(value):
    return format(Decimal(str(value)), "f")


def total(values):
    return sum((Decimal(str(v)) for v in values), ZERO)


def json_write(path, value):
    path.write_text(json.dumps(value, indent=2, sort_keys=True, ensure_ascii=False,
                              allow_nan=False) + "\n", encoding="utf-8")


def file_sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def collect_inputs(root, registry, partners, month):
    """Read normalized snapshots once per job; reject conflicting shared-file versions."""
    inputs = {}
    paths = {}
    for p in partners:
        entry = {"rows": {}, "checks": {}}
        inputs[p.partner_id] = entry
        for side in SOURCES:
            relative = p.reports[month][side]
            try:
                frame, meta = load_partner_report(root, registry, p, month, side)
                entry["rows"][side] = frame
                entry["checks"][side] = {"status": "VALIDATED", **meta}
                key = str(resolve_report(root, relative))
                paths.setdefault(key, []).append((entry, side, meta["sha256"]))
            except FileNotFoundError:
                entry["checks"][side] = {"status": "MISSING", "path": relative}
            except (ValueError, TypeError, OSError, ArithmeticError, csv.Error) as exc:
                entry["checks"][side] = {"status": "INVALID", "path": relative, "error": str(exc)}
    for group in paths.values():
        if len({item[2] for item in group}) > 1:
            for entry, side, _ in group:
                entry["checks"][side].update(status="INVALID", error="Shared report changed during capture")
    return inputs


def reconcile_partner(partner, month, captured, finance, destination, evidence_store, evidence_error):
    ssp, dsp = (captured["rows"][s] for s in SOURCES)
    # Outer merges in the existing engine can promote missing int64 values
    # to float. Limit sums to the exact integer range of float64.
    for frame in (ssp, dsp):
        require(sum(int(x) for x in frame["impressions"]) <= 2**53-1,
                "Impression total exceeds safe reconciliation range")
    reports = build_reconciliation_reports(ssp, dsp, tolerance=partner.rules.tolerance_pct)
    monthly = reports["monthly"]
    require(len(monthly) == 1, "Expected exactly one partner-month summary")
    row = monthly.iloc[0]
    require(row["partner"] == partner.canonical_partner and row["month"] == month,
            "Reconciliation scope mismatch")
    detail = decompose_revenue(reports["detail"])
    flagged = detect_anomalies(detail, reports["daily"])
    cases = cluster_anomalies(flagged)
    cases.insert(1, "local_case_id", cases["case_id"].copy())
    cases["case_id"] = cases["local_case_id"].map(
        lambda cid: scoped_case_id(partner.partner_id, month, cid))
    cases.insert(2, "period_id", partner.period_id(month))

    gap = total(detail["revenue_gap"])
    case_gap = total(cases["revenue_gap"])
    absolute = total(detail["absolute_revenue_gap"])
    case_abs = total(cases["absolute_revenue_gap"])
    require(case_gap == total(flagged["revenue_gap"]) and case_abs == total(flagged["absolute_revenue_gap"])
            and 0 <= case_abs <= absolute, "Case coverage does not balance")
    require(total(ssp["revenue_usd"]) == Decimal(str(row["ssp_revenue"]))
            and total(dsp["revenue_usd"]) == Decimal(str(row["dsp_revenue"])), "Report totals do not balance")
    matched_baseline = None
    if finance["status"] == "CLOSED":
        hashes = finance["closure_source_hashes"]
        matched_baseline = all(hashes.get(captured["checks"][s]["path"]) == captured["checks"][s]["sha256"]
                               for s in SOURCES)
        matched_baseline = matched_baseline and (
            Decimal(finance["original_ssp_revenue_usd"]) == Decimal(str(row["ssp_revenue"]))
            and Decimal(finance["original_dsp_revenue_usd"]) == Decimal(str(row["dsp_revenue"])))
        review = "HISTORICAL_CLOSED" if matched_baseline else "CLOSED_BASELINE_CHANGED"
    elif finance["status"] == "OPEN":
        review = "EXISTING_LEDGER_REVIEW"
    elif finance["status"] == "UNAVAILABLE":
        review = "FINANCIAL_STATE_UNAVAILABLE"
    elif len(cases):
        review = "INVESTIGATION_REQUIRED"
    elif absolute > 0 or int(row["absolute_impression_gap"]) != 0 or int(row["missing_records"]) > 0:
        review = "FINANCE_REVIEW_REQUIRED"
    else:
        review = "MATCHED_PENDING_FINANCE"
    # Recalculated observations are not new financial ledger cases.
    active = finance["status"] == "NOT_REGISTERED"
    cases["orchestration_disposition"] = (
        "REVIEW_CANDIDATE" if active else "HISTORICAL_OBSERVATION" if matched_baseline else "HOLD_FOR_LEDGER_REVIEW")
    cases["case_status"] = "Candidate" if active else "Observation"
    cases["financial_status"] = "Not approved by this run" if active else "See existing financial period"
    if matched_baseline:
        cases["root_cause"] = "Not re-investigated; see existing financial closure"

    investigations = []
    investigation_status = "NOT_REQUIRED"
    if active and len(cases):
        if evidence_store is None:
            investigation_status = "EVIDENCE_UNAVAILABLE"
        else:
            try:
                agent = HybridInvestigationAgent(use_ai=False)
                # Convert pandas/Decimal values to the same strings as the legacy CSV context.
                for record in cases.to_dict("records"):
                    case = {k: (str(v) if v is not None else "") for k, v in record.items()}
                    case["is_synthetic"] = True
                    context = build_investigation_context(case, evidence_store)
                    context["is_synthetic"] = True
                    investigations.append({"context": context, "investigation": agent.investigate(context)})
                investigation_status = "POLICY_DRAFTED"
            except (ValueError, TypeError, KeyError, ArithmeticError) as exc:
                investigation_status = "EVIDENCE_UNAVAILABLE"
                evidence_error = str(exc)
                investigations = []
    artifacts = {"ssp_normalized": ssp, "dsp_normalized": dsp,
                 **{f"reconciliation_{name}": frame for name, frame in reports.items()},
                 "revenue_decomposition_detail": detail,
                 "revenue_decomposition_monthly": summarize_decomposition(detail, ["month", "partner"]),
                 "revenue_decomposition_ad_format": summarize_decomposition(detail, ["month", "partner", "ad_format"]),
                 "flagged_anomalies": flagged, "investigation_cases": cases}
    destination.mkdir()
    for name, frame in artifacts.items():
        frame.to_csv(destination / f"{name}.csv", index=False)
    json_write(destination / "policy_investigations.json", investigations)
    summary = {
        "status": "COMPLETED", "operational_status": row["status"], "review_state": review,
        "ssp_revenue_usd": text_amount(row["ssp_revenue"]), "dsp_revenue_usd": text_amount(row["dsp_revenue"]),
        "original_gap_usd": text_amount(gap), "original_absolute_row_gap_usd": text_amount(absolute),
        "gap_pct": None if row["revenue_gap_pct"] is None else text_amount(row["revenue_gap_pct"]),
        "ssp_impressions": int(row["ssp_impressions"]), "dsp_impressions": int(row["dsp_impressions"]),
        "impression_gap": int(row["impression_gap"]), "absolute_impression_gap": int(row["absolute_impression_gap"]),
        "missing_records": int(row["missing_records"]),
        "analysis_case_count": len(cases), "review_candidate_count": len(cases) if active else 0,
        "case_gap_usd": text_amount(case_gap), "outside_case_gap_usd": text_amount(gap-case_gap),
        "case_absolute_gap_usd": text_amount(case_abs), "outside_case_absolute_gap_usd": text_amount(absolute-case_abs),
        "volume_effect_usd": text_amount(total(detail["volume_effect"])),
        "pricing_effect_usd": text_amount(total(detail["pricing_effect"])),
        "unallocated_effect_usd": text_amount(total(detail["unallocated_effect"])),
        "closure_input_match": matched_baseline,
        "investigation_status": investigation_status,
        "investigation_error": evidence_error if investigation_status == "EVIDENCE_UNAVAILABLE" else None,
        "policy_draft_count": len(investigations),
        "artifact_directory": partner.partner_id
    }
    return summary, cases if active else cases.iloc[0:0]


def run_batch(root, registry, month, db_path):
    root = Path(root).resolve()
    validate_month(month)
    partners = list(registry.partners.values())
    jobs = [p for p in partners if p.enabled and month in p.reports]
    finances = read_financial_views(db_path, partners, month)
    captures = collect_inputs(root, registry, jobs, month)
    evidence_hashes = {}
    try:
        evidence_dir = root / "data" / "synthetic"
        evidence_paths = {f: evidence_dir / f for f in EVIDENCE_FILES.values()}
        before = {f: file_sha(path) for f, path in evidence_paths.items()}
        evidence = EvidenceStore(evidence_dir)
        require(before == {f: file_sha(path) for f, path in evidence_paths.items()},
                "Evidence changed during capture")
        evidence_hashes = {f"data/synthetic/{f}": digest for f, digest in before.items()}
        evidence_error = None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        evidence, evidence_error = None, str(exc)

    parent = root / "data" / "processed" / "stage9" / "runs" / month
    require(parent.resolve().is_relative_to(root), "Output path escapes project")
    parent.mkdir(parents=True, exist_ok=True)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid4().hex[:12]
    staging = Path(tempfile.mkdtemp(prefix=".building-", dir=parent))
    destination = parent / run_id
    results, candidates = [], []
    try:
        for partner in partners:
            pid = partner.partner_id
            finance = finances[pid]
            result = {"partner_id": pid, "partner": partner.canonical_partner,
                      "period_id": partner.period_id(month), "currency": partner.currency,
                      "tolerance_pct": str(partner.rules.tolerance_pct), "finance": finance,
                      "report_checks": {}, "financial_approval_performed": False}
            if not partner.enabled:
                result["status"] = "DISABLED"
            elif month not in partner.reports:
                result["status"] = "NO_JOB"
            else:
                captured = captures[pid]
                result["report_checks"] = captured["checks"]
                if any(x["status"] != "VALIDATED" for x in captured["checks"].values()):
                    result["status"] = "BLOCKED"
                else:
                    try:
                        summary, case_rows = reconcile_partner(partner, month, captured, finance,
                            staging / pid, evidence, evidence_error)
                        result.update(summary)
                        if len(case_rows):
                            candidates.append(case_rows)
                    except Exception as exc:
                        # Keep other independent jobs running; do not publish partial artifacts.
                        shutil.rmtree(staging / pid, ignore_errors=True)
                        result.update(status="FAILED", error=f"{type(exc).__name__}: {exc}")
            results.append(result)

        complete = [r for r in results if r["status"] == "COMPLETED"]
        new = [r for r in complete if r["finance"]["status"] == "NOT_REGISTERED"]
        closed = [r for r in results if r["finance"]["status"] == "CLOSED"]
        counts = {status: sum(r["status"] == status for r in results)
                  for status in ("COMPLETED", "BLOCKED", "FAILED", "DISABLED", "NO_JOB")}
        summary = {
            "schema_version": 1, "is_synthetic": True, "run_id": run_id, "month": month,
            "config_sha256": registry.config_sha256, "registered_partners": len(results),
            "job_counts": counts, "financial_approval_performed": False,
            "financial_state_source": "READ_ONLY_SQLITE",
            "financial_state_unavailable_count": sum(r["finance"]["status"] == "UNAVAILABLE" for r in results),
            "evidence_source_hashes": evidence_hashes,
            "evidence_capture_error": evidence_error,
            "totals_scope": "Original source totals for completed jobs only; not outstanding finance exposure",
            "original_ssp_revenue_usd": text_amount(total(r["ssp_revenue_usd"] for r in complete)),
            "original_dsp_revenue_usd": text_amount(total(r["dsp_revenue_usd"] for r in complete)),
            "original_net_gap_usd": text_amount(total(r["original_gap_usd"] for r in complete)),
            "original_absolute_row_gap_usd": text_amount(total(r["original_absolute_row_gap_usd"] for r in complete)),
            "original_case_count": sum(r["analysis_case_count"] for r in complete),
            "review_candidate_count": sum(r["review_candidate_count"] for r in complete),
            "closed_period_count": len(closed),
            "recorded_closed_revenue_usd": text_amount(total(r["finance"]["final_reconciled_revenue_usd"] for r in closed)),
            "unregistered_analyzed_net_gap_usd": text_amount(total(r["original_gap_usd"] for r in new)),
            "unregistered_analyzed_absolute_row_gap_usd": text_amount(total(r["original_absolute_row_gap_usd"] for r in new)),
            "partners": results
        }
        # Keep portfolio CSV flat, retaining nulls for failed/blocked input jobs.
        flat = [{**{k:v for k,v in r.items() if k not in ("finance", "report_checks")},
                 "finance_status": r["finance"]["status"],
                 "billing_status": r["finance"]["billing_status"],
                 "final_reconciled_revenue_usd": r["finance"]["final_reconciled_revenue_usd"]}
                for r in results]
        pd.DataFrame(flat).to_csv(staging / "portfolio_reconciliation.csv", index=False)
        if candidates:
            queue = pd.concat(candidates, ignore_index=True).sort_values("absolute_revenue_gap", ascending=False)
        else:
            from engine.anomaly_detection import CASE_COLUMNS
            queue = pd.DataFrame(columns=CASE_COLUMNS + ["local_case_id", "period_id", "orchestration_disposition"])
        queue.to_csv(staging / "review_candidates.csv", index=False)
        json_write(staging / "portfolio_summary.json", summary)
        manifest = {str(p.relative_to(staging)).replace("\\", "/"): file_sha(p)
                    for p in sorted(staging.rglob("*")) if p.is_file()}
        json_write(staging / "artifact_manifest.json", {"run_id": run_id, "sha256": manifest})
        staging.rename(destination)
        return summary, destination
    finally:
        if staging.exists():
            shutil.rmtree(staging)
