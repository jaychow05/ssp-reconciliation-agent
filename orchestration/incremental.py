"""Stage 9E incremental batch runner with verified cache reuse and isolated retries."""
from contextlib import contextmanager
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from uuid import uuid4
import csv
import hashlib
import json
import os
import shutil
import sys
import tempfile

import pandas as pd
import numpy as np

from orchestration import batch
from orchestration.registry import validate_month, require
from orchestration.storage import (RUN_PATTERN, PARTNER_FILES, read_published_run,
                                   canonical, csv_rows, check_run_id)
from orchestration.financial_view import read_financial_views
from agent.evidence import EvidenceStore, EVIDENCE_FILES
from engine.anomaly_detection import CASE_COLUMNS


ENGINE_FILES = (
    "engine/normalization.py", "engine/reconciliation.py", "engine/decomposition.py",
    "engine/anomaly_detection.py", "orchestration/registry.py", "orchestration/preflight.py",
    "orchestration/financial_view.py", "orchestration/batch.py", "orchestration/storage.py",
    "orchestration/incremental.py", "agent/evidence.py", "agent/tools.py", "agent/policy.py",
    "agent/hybrid.py"
)


def engine_fingerprint():
    root = Path(__file__).resolve().parents[1]
    payload = {
        "python": list(sys.version_info[:3]), "pandas": pd.__version__, "numpy": np.__version__,
        "files": {name: batch.file_sha(root / name) for name in ENGINE_FILES},
    }
    return hashlib.sha256(canonical(payload).encode("utf-8")).hexdigest()


def run_parent(root, month):
    root = Path(root).resolve()
    parent = root / "data/processed/stage9/runs" / validate_month(month)
    require(parent.resolve().is_relative_to(root), "Output path escapes project")
    return parent


@contextmanager
def month_lock(parent):
    """OS-held advisory lock: released on process exit, no stale lock deletion."""
    parent.mkdir(parents=True, exist_ok=True)
    lock = parent / ".incremental.lock"
    require(not lock.is_symlink(), "Lock file cannot be a symlink")
    handle = lock.open("a+b")
    acquired = False
    try:
        if handle.tell() == 0:
            handle.write(b"0")
            handle.flush()
        handle.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            acquired = True
        except OSError as exc:
            raise ValueError("Another incremental run is active for this month") from exc
        yield
    finally:
        if acquired:
            handle.seek(0)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        handle.close()


def latest_cache(parent):
    if not parent.is_dir():
        return None, None, "NO_PRIOR_RUN"
    folders = sorted(p for p in parent.iterdir() if p.is_dir() and RUN_PATTERN.fullmatch(p.name))
    if not folders:
        return None, None, "NO_PRIOR_RUN"
    folder = folders[-1]
    try:
        summary, manifest, _, _, _ = read_published_run(folder)
        return folder, (summary, manifest), "VERIFIED"
    except (OSError, ValueError, TypeError, KeyError, ArithmeticError, csv.Error, AttributeError, IndexError) as exc:
        return folder, None, f"CACHE_REJECTED: {type(exc).__name__}: {exc}"


def capture_evidence(root):
    try:
        paths = {name: root / "data/synthetic" / name for name in EVIDENCE_FILES.values()}
        before = {name: batch.file_sha(path) for name, path in paths.items()}
        evidence = EvidenceStore(root / "data/synthetic")
        require(before == {name: batch.file_sha(path) for name, path in paths.items()},
                "Evidence changed during capture")
        return evidence, {f"data/synthetic/{name}": value for name, value in before.items()}, None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return None, {}, str(exc)


def reason_for(partner, captured, finance, registry, evidence_hashes, evidence_error,
               prior_summary, previous, engine_hash, forced):
    if not partner.enabled:
        return "DISABLED", "PARTNER_DISABLED"
    if captured is None:
        return "NO_JOB", "NO_MONTH_CONFIGURATION"
    if any(check["status"] != "VALIDATED" for check in captured["checks"].values()):
        return "BLOCKED", "INPUT_MISSING_OR_INVALID"
    if forced:
        return "PROCESS", "FORCED_REFRESH"
    if prior_summary is None:
        return "PROCESS", "NO_VERIFIED_CACHE"
    if prior_summary.get("incremental", {}).get("engine_sha256") != engine_hash:
        return "PROCESS", "UNVERSIONED_OR_CHANGED_ENGINE"
    if previous is None:
        return "PROCESS", "NEW_PARTNER_PERIOD"
    if previous["status"] != "COMPLETED":
        return "PROCESS", "RECOVERY_FROM_" + previous["status"]
    if prior_summary["config_sha256"] != registry.config_sha256:
        return "PROCESS", "CONFIG_CHANGED"
    if prior_summary.get("evidence_source_hashes") != evidence_hashes:
        return "PROCESS", "EVIDENCE_CHANGED"
    if evidence_error or previous.get("investigation_status") == "EVIDENCE_UNAVAILABLE":
        return "PROCESS", "EVIDENCE_RECHECK"
    if finance["status"] == "UNAVAILABLE":
        return "PROCESS", "FINANCIAL_STATE_RECHECK"
    if previous["finance"] != finance:
        return "PROCESS", "FINANCIAL_STATE_CHANGED"
    if previous["report_checks"] != captured["checks"]:
        return "PROCESS", "REPORT_VERSION_CHANGED"
    if previous.get("review_state") == "CLOSED_BASELINE_CHANGED":
        return "PROCESS", "CLOSED_INPUT_RECHECK"
    return "REUSE", "UNCHANGED_VERIFIED_INPUTS"


def prepare(root, registry, month, db_path, force_partners=(), full=False):
    root = Path(root).resolve()
    partners = list(registry.partners.values())
    forced = set(force_partners)
    require(forced.issubset(registry.partners), "Unknown forced partner(s): " + ", ".join(sorted(forced-set(registry.partners))))
    require(all(p.enabled and month in p.reports for p in partners if p.partner_id in forced),
            "Cannot force a disabled or unconfigured partner")
    jobs = [p for p in partners if p.enabled and month in p.reports]
    finances = read_financial_views(db_path, partners, month)
    captured = batch.collect_inputs(root, registry, jobs, month)
    evidence, hashes, error = capture_evidence(root)
    engine_hash = engine_fingerprint()
    folder, cache, cache_status = latest_cache(run_parent(root, month))
    prior_summary, manifest = cache if cache else (None, None)
    previous = {p["partner_id"]: p for p in prior_summary["partners"]} if prior_summary else {}
    plan = {}
    for p in partners:
        action, reason = reason_for(p, captured.get(p.partner_id), finances[p.partner_id], registry,
                                    hashes, error, prior_summary, previous.get(p.partner_id), engine_hash,
                                    full or p.partner_id in forced)
        plan[p.partner_id] = {"action": action, "reason": reason}
    return {
        "partners": partners, "captured": captured, "finances": finances,
        "evidence": evidence, "evidence_hashes": hashes, "evidence_error": error,
        "engine_hash": engine_hash, "cache_folder": folder, "cache_manifest": manifest,
        "cache_status": cache_status, "previous": previous, "plan": plan
    }


def preview_incremental(root, registry, month, db_path, force_partners=(), full=False):
    validate_month(month)
    state = prepare(root, registry, month, db_path, force_partners, full)
    return {"month": month, "cache_status": state["cache_status"],
            "prior_run_id": state["cache_folder"].name if state["cache_folder"] else None,
            "plan": state["plan"], "financial_approval_performed": False}


def copy_verified_partner(source, destination, pid, manifest):
    """Read once, verify each copied byte against prior manifest; never hardlink."""
    require(source.is_dir() and not source.is_symlink(), "Cache partner directory unavailable")
    destination.mkdir()
    for name in sorted(PARTNER_FILES):
        old = source / name
        require(old.is_file() and not old.is_symlink(), "Cache artifact missing or symlink")
        content = old.read_bytes()
        require(hashlib.sha256(content).hexdigest() == manifest["sha256"][f"{pid}/{name}"],
                f"Cache artifact changed during copy: {pid}/{name}")
        (destination / name).write_bytes(content)


def execute_partner(partner, month, captured, finance, target, evidence, evidence_error, max_attempts):
    errors = []
    for attempt in range(1, max_attempts+1):
        try:
            summary, _ = batch.reconcile_partner(partner, month, captured, finance, target, evidence, evidence_error)
            return summary, attempt, errors
        except Exception as exc:
            shutil.rmtree(target, ignore_errors=True)
            errors.append(f"{type(exc).__name__}: {exc}")
            # Retry I/O failures only, not deterministic arithmetic/validation errors.
            if not isinstance(exc, OSError) or attempt == max_attempts:
                return {"status": "FAILED", "error": errors[-1]}, attempt, errors
    raise RuntimeError("Unreachable retry state")


def publish_summary(staging, run_id, month, registry, state, results):
    complete = [r for r in results if r["status"] == "COMPLETED"]
    new = [r for r in complete if r["finance"]["status"] == "NOT_REGISTERED"]
    closed = [r for r in results if r["finance"]["status"] == "CLOSED"]
    counts = {status: sum(r["status"] == status for r in results)
              for status in ("COMPLETED", "BLOCKED", "FAILED", "DISABLED", "NO_JOB")}
    execution_counts = {kind: sum(r["processing_mode"] == kind for r in results)
                        for kind in ("REUSED", "RECOMPUTED", "FAILED", "BLOCKED", "DISABLED", "NO_JOB")}
    summary = {
        "schema_version": 1, "is_synthetic": True, "run_id": run_id, "month": month,
        "config_sha256": registry.config_sha256, "registered_partners": len(results),
        "job_counts": counts, "financial_approval_performed": False,
        "financial_state_source": "READ_ONLY_SQLITE",
        "financial_state_unavailable_count": sum(r["finance"]["status"] == "UNAVAILABLE" for r in results),
        "evidence_source_hashes": state["evidence_hashes"], "evidence_capture_error": state["evidence_error"],
        "totals_scope": "Original source totals for completed jobs only; not outstanding finance exposure",
        "original_ssp_revenue_usd": batch.text_amount(batch.total(r["ssp_revenue_usd"] for r in complete)),
        "original_dsp_revenue_usd": batch.text_amount(batch.total(r["dsp_revenue_usd"] for r in complete)),
        "original_net_gap_usd": batch.text_amount(batch.total(r["original_gap_usd"] for r in complete)),
        "original_absolute_row_gap_usd": batch.text_amount(batch.total(r["original_absolute_row_gap_usd"] for r in complete)),
        "original_case_count": sum(r["analysis_case_count"] for r in complete),
        "review_candidate_count": sum(r["review_candidate_count"] for r in complete),
        "closed_period_count": len(closed),
        "recorded_closed_revenue_usd": batch.text_amount(batch.total(r["finance"]["final_reconciled_revenue_usd"] for r in closed)),
        "unregistered_analyzed_net_gap_usd": batch.text_amount(batch.total(r["original_gap_usd"] for r in new)),
        "unregistered_analyzed_absolute_row_gap_usd": batch.text_amount(batch.total(r["original_absolute_row_gap_usd"] for r in new)),
        "incremental": {"engine_sha256": state["engine_hash"], "cache_status": state["cache_status"],
                        "prior_run_id": state["cache_folder"].name if state["cache_folder"] else None,
                        "execution_counts": execution_counts,
                        "total_calculation_attempts": sum(r["attempt_count"] for r in results)},
        "partners": results
    }
    flat = [{**{k:v for k,v in r.items() if k not in ("finance","report_checks")},
             "finance_status": r["finance"]["status"], "billing_status": r["finance"]["billing_status"],
             "final_reconciled_revenue_usd": r["finance"]["final_reconciled_revenue_usd"]} for r in results]
    pd.DataFrame(flat).to_csv(staging / "portfolio_reconciliation.csv", index=False)
    # Preserve exact strings from each artifact rather than mixing cached strings
    # and fresh Decimal values in one pandas frame.
    queue = []
    fields = None
    for r in complete:
        case_file = staging / r["partner_id"] / "investigation_cases.csv"
        rows = csv_rows(case_file.read_bytes())
        for row in rows:
            if row["orchestration_disposition"] == "REVIEW_CANDIDATE":
                fields = list(row)
                queue.append(row)
    queue.sort(key=lambda r: (-Decimal(r["absolute_revenue_gap"]), r["case_id"]))
    if fields is None:
        fields = CASE_COLUMNS + ["local_case_id","period_id","orchestration_disposition"]
    with (staging / "review_candidates.csv").open("w", encoding="utf-8", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fields)
        writer.writeheader()
        writer.writerows(queue)
    batch.json_write(staging / "portfolio_summary.json", summary)
    manifest = {p.relative_to(staging).as_posix(): batch.file_sha(p) for p in sorted(staging.rglob("*")) if p.is_file()}
    batch.json_write(staging / "artifact_manifest.json", {"run_id": run_id, "sha256": manifest})
    return summary


def run_incremental(root, registry, month, db_path, force_partners=(), full=False, max_attempts=2):
    root = Path(root).resolve()
    validate_month(month)
    require(type(max_attempts) is int and 1 <= max_attempts <= 3, "Attempts must be 1–3")
    parent = run_parent(root, month)
    with month_lock(parent):
        state = prepare(root, registry, month, db_path, force_partners, full)
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ") + "-" + uuid4().hex[:12]
        check_run_id(run_id)
        destination = parent / run_id
        # A temporary parent with the same month name lets the existing Stage 9C
        # importer validate the exact publishable directory before atomic rename.
        temp_root = Path(tempfile.mkdtemp(prefix=".building-incremental-", dir=parent))
        staging = temp_root / month / run_id
        staging.mkdir(parents=True)
        results = []
        try:
            for partner in state["partners"]:
                pid = partner.partner_id
                finance = state["finances"][pid]
                captured = state["captured"].get(pid)
                planned = state["plan"][pid]
                action, reason = planned["action"], planned["reason"]
                result = {"partner_id": pid, "partner": partner.canonical_partner,
                          "period_id": partner.period_id(month), "currency": partner.currency,
                          "tolerance_pct": str(partner.rules.tolerance_pct), "finance": finance,
                          "report_checks": captured["checks"] if captured else {},
                          "financial_approval_performed": False, "processing_reason": reason,
                          "attempt_count": 0, "attempt_errors": [], "reused_from_run_id": None}
                if action in ("DISABLED", "NO_JOB", "BLOCKED"):
                    result.update(status=action, processing_mode=action)
                else:
                    if action == "REUSE":
                        try:
                            copy_verified_partner(state["cache_folder"] / pid, staging / pid, pid, state["cache_manifest"])
                            prior = {k:v for k,v in state["previous"][pid].items() if k != "cache_copy_error"}
                            # Keep analytical payload; replace current run-specific metadata.
                            result = {**prior, **result, "status": "COMPLETED", "processing_mode": "REUSED",
                                      "reused_from_run_id": state["cache_folder"].name}
                        except (OSError, ValueError, KeyError) as exc:
                            shutil.rmtree(staging / pid, ignore_errors=True)
                            result.update(processing_reason="CACHE_COPY_REJECTED", cache_copy_error=str(exc))
                            action = "PROCESS"
                    if action == "PROCESS":
                        summary, count, errors = execute_partner(partner, month, captured, finance, staging / pid,
                            state["evidence"], state["evidence_error"], max_attempts)
                        result.update(summary, attempt_count=count, attempt_errors=errors,
                                      processing_mode="RECOMPUTED" if summary["status"] == "COMPLETED" else "FAILED")
                results.append(result)
            summary = publish_summary(staging, run_id, month, registry, state, results)
            read_published_run(staging)  # Exact compatibility with Stage 9C; fail before publication.
            staging.rename(destination)
            return summary, destination
        finally:
            shutil.rmtree(temp_root, ignore_errors=True)
