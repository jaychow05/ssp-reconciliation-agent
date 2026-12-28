"""Stage 9C: append-only analytical store; never modifies the finance database."""
from contextlib import contextmanager
from datetime import datetime, timezone, date
from decimal import Decimal
from pathlib import Path, PurePosixPath
from collections import Counter
from io import StringIO
import csv
import hashlib
import json
import re
import sqlite3

from orchestration.registry import validate_month, period_id, scoped_case_id, relative_csv, require

RUN_PATTERN = re.compile(r"[0-9]{8}T[0-9]{12}Z-[a-f0-9]{12}")
SHA_PATTERN = re.compile(r"[a-f0-9]{64}")
JOB_STATES = {"COMPLETED", "BLOCKED", "FAILED", "DISABLED", "NO_JOB"}
FINANCE_STATES = {"CLOSED", "OPEN", "NOT_REGISTERED", "UNAVAILABLE"}
PARTNER_FILES = {
    "ssp_normalized.csv", "dsp_normalized.csv", "reconciliation_monthly.csv",
    "reconciliation_daily.csv", "reconciliation_ad_format.csv", "reconciliation_detail.csv",
    "revenue_decomposition_detail.csv", "revenue_decomposition_monthly.csv",
    "revenue_decomposition_ad_format.csv", "flagged_anomalies.csv",
    "investigation_cases.csv", "policy_investigations.json"
}
ROOT_FILES = {"portfolio_summary.json", "portfolio_reconciliation.csv", "review_candidates.csv"}
TRANSITIONS = {
    "OPEN": {"IN_REVIEW"},
    "IN_REVIEW": {"EVIDENCE_REQUESTED", "FINANCE_REVIEW_REQUESTED"},
    "EVIDENCE_REQUESTED": {"IN_REVIEW"},
    "FINANCE_REVIEW_REQUESTED": {"IN_REVIEW"},
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS store_schema (version INTEGER PRIMARY KEY CHECK(version=1));
INSERT OR IGNORE INTO store_schema VALUES (1);
CREATE TABLE IF NOT EXISTS runs (
 run_id TEXT PRIMARY KEY, month TEXT NOT NULL, manifest_sha256 TEXT NOT NULL,
 config_sha256 TEXT NOT NULL, imported_at TEXT NOT NULL, summary_json TEXT NOT NULL,
 manifest_json TEXT NOT NULL, artifact_path TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS partners (
 partner_id TEXT PRIMARY KEY, canonical_partner TEXT NOT NULL UNIQUE, currency TEXT NOT NULL CHECK(currency='USD')
);
CREATE TABLE IF NOT EXISTS periods (
 period_id TEXT PRIMARY KEY, partner_id TEXT NOT NULL REFERENCES partners(partner_id), month TEXT NOT NULL,
 UNIQUE(partner_id, month)
);
CREATE TABLE IF NOT EXISTS period_observations (
 run_id TEXT NOT NULL REFERENCES runs(run_id), period_id TEXT NOT NULL REFERENCES periods(period_id),
 job_status TEXT NOT NULL, finance_status TEXT NOT NULL, payload_json TEXT NOT NULL,
 PRIMARY KEY(run_id, period_id)
);
CREATE TABLE IF NOT EXISTS report_versions (
 period_id TEXT NOT NULL REFERENCES periods(period_id), source TEXT NOT NULL CHECK(source IN ('SSP','DSP')),
 sha256 TEXT NOT NULL, PRIMARY KEY(period_id, source, sha256)
);
CREATE TABLE IF NOT EXISTS run_reports (
 run_id TEXT NOT NULL, period_id TEXT NOT NULL, source TEXT NOT NULL CHECK(source IN ('SSP','DSP')),
 status TEXT NOT NULL, report_sha256 TEXT, payload_json TEXT NOT NULL,
 PRIMARY KEY(run_id, period_id, source),
 FOREIGN KEY(run_id,period_id) REFERENCES period_observations(run_id,period_id),
 FOREIGN KEY(period_id,source,report_sha256) REFERENCES report_versions(period_id,source,sha256)
);
CREATE TABLE IF NOT EXISTS case_entities (
 case_key TEXT PRIMARY KEY, period_id TEXT NOT NULL REFERENCES periods(period_id), scope_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS case_versions (
 case_key TEXT NOT NULL REFERENCES case_entities(case_key), version_sha256 TEXT NOT NULL,
 version_json TEXT NOT NULL, PRIMARY KEY(case_key,version_sha256)
);
CREATE TABLE IF NOT EXISTS case_observations (
 run_id TEXT NOT NULL, period_id TEXT NOT NULL, case_key TEXT NOT NULL, version_sha256 TEXT NOT NULL,
 scoped_case_id TEXT NOT NULL, disposition TEXT NOT NULL, payload_json TEXT NOT NULL, policy_json TEXT,
 PRIMARY KEY(run_id,case_key), UNIQUE(run_id,scoped_case_id),
 FOREIGN KEY(run_id,period_id) REFERENCES period_observations(run_id,period_id),
 FOREIGN KEY(case_key,version_sha256) REFERENCES case_versions(case_key,version_sha256)
);
CREATE TABLE IF NOT EXISTS case_actions (
 action_id INTEGER PRIMARY KEY AUTOINCREMENT, case_key TEXT NOT NULL, version_sha256 TEXT NOT NULL,
 run_id TEXT NOT NULL, from_state TEXT NOT NULL, to_state TEXT NOT NULL,
 actor TEXT NOT NULL, notes TEXT NOT NULL, created_at TEXT NOT NULL,
 FOREIGN KEY(run_id,case_key) REFERENCES case_observations(run_id,case_key),
 FOREIGN KEY(case_key,version_sha256) REFERENCES case_versions(case_key,version_sha256)
);
CREATE TABLE IF NOT EXISTS storage_audit (
 event_id INTEGER PRIMARY KEY AUTOINCREMENT, event_type TEXT NOT NULL, entity_id TEXT NOT NULL,
 actor TEXT NOT NULL, details_json TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_period_observation ON period_observations(period_id, run_id);
CREATE INDEX IF NOT EXISTS idx_case_observation ON case_observations(case_key, run_id);
CREATE INDEX IF NOT EXISTS idx_case_actions ON case_actions(case_key, action_id);
"""
TABLES = ("store_schema", "runs", "partners", "periods", "period_observations", "report_versions",
          "run_reports", "case_entities", "case_versions", "case_observations", "case_actions", "storage_audit")
for table in TABLES:
    for operation in ("UPDATE", "DELETE"):
        SCHEMA += f"""
CREATE TRIGGER IF NOT EXISTS immutable_{table}_{operation.lower()}
BEFORE {operation} ON {table} BEGIN
 SELECT RAISE(ABORT, 'Storage history is immutable');
END;
"""


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


def digest(content):
    return hashlib.sha256(content).hexdigest()


def fingerprint(value):
    return digest(canonical(value).encode("utf-8"))


def now():
    return datetime.now(timezone.utc).isoformat()


def sha(value):
    require(isinstance(value, str) and SHA_PATTERN.fullmatch(value), "Invalid SHA256")
    return value


def check_run_id(value):
    require(isinstance(value, str) and RUN_PATTERN.fullmatch(value), "Invalid published run ID")
    datetime.strptime(value.split("-")[0], "%Y%m%dT%H%M%S%fZ")
    return value


def money(value):
    require(isinstance(value, (str, int)) and not isinstance(value, bool), "Money must be exact text or integer")
    result = Decimal(str(value))
    require(result.is_finite(), "Nonfinite amount")
    return result


def integer(value):
    require(type(value) is int and value >= 0, "Invalid nonnegative count")
    return value


def strict_json(data):
    def pairs(items):
        obj = {}
        for key, value in items:
            require(key not in obj, f"Duplicate JSON key: {key}")
            obj[key] = value
        return obj
    return json.loads(data.decode("utf-8-sig"), object_pairs_hook=pairs,
                      parse_constant=lambda val: (_ for _ in ()).throw(ValueError(f"Invalid JSON number: {val}")))


def csv_rows(data):
    reader = csv.DictReader(StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    require(reader.fieldnames and len(reader.fieldnames) == len(set(reader.fieldnames)), "Invalid CSV header")
    records = list(reader)
    require(all(None not in row and None not in row.values() for row in records), "Malformed CSV row")
    return records


def read_published_run(folder):
    """Verify exact manifest/file bytes, cross-check summary and cases, return validated payload."""
    folder = Path(folder)
    require(folder.is_dir() and not folder.is_symlink(), "Run directory missing or symlink")
    run_id = check_run_id(folder.name)
    month = validate_month(folder.parent.name)
    manifest_file = folder / "artifact_manifest.json"
    require(manifest_file.is_file() and not manifest_file.is_symlink(), "Manifest missing or symlink")
    manifest_bytes = manifest_file.read_bytes()
    manifest = strict_json(manifest_bytes)
    require(manifest["run_id"] == run_id and isinstance(manifest["sha256"], dict), "Manifest identity mismatch")
    advertised = manifest["sha256"]
    actual = set()
    for path in folder.rglob("*"):
        require(not path.is_symlink(), "Symlink in published run")
        if path.is_file():
            actual.add(path.relative_to(folder).as_posix())
    require(actual == set(advertised) | {"artifact_manifest.json"} and "artifact_manifest.json" not in advertised,
            "Artifact set differs from manifest")
    captured = {}
    for name, expected_hash in advertised.items():
        pure = PurePosixPath(name)
        require(not pure.is_absolute() and pure.as_posix() == name and ".." not in pure.parts and
                "\\" not in name and ":" not in name, "Invalid artifact path")
        path = folder.joinpath(*pure.parts)
        data = path.read_bytes()
        require(digest(data) == sha(expected_hash), f"Artifact hash mismatch: {name}")
        if name in ROOT_FILES or pure.name in {"investigation_cases.csv", "reconciliation_monthly.csv", "policy_investigations.json"}:
            captured[name] = data

    summary = strict_json(captured["portfolio_summary.json"])
    require(summary["schema_version"] == 1 and summary["is_synthetic"] is True
            and summary["financial_approval_performed"] is False
            and summary["run_id"] == run_id and summary["month"] == month,
            "Run summary identity or approval mismatch")
    sha(summary["config_sha256"])
    for value in summary["evidence_source_hashes"].values():
        sha(value)
    partners = summary["partners"]
    require(isinstance(partners, list) and len(partners) == integer(summary["registered_partners"])
            and len(partners) > 0, "Partner count mismatch")
    seen = set()
    expected_files = set(ROOT_FILES)
    cases = {}
    drafts = {}
    review_rows = []
    counters = Counter()
    for partner in partners:
        pid = partner["partner_id"]
        expected_period = period_id(pid, month)
        require(pid not in seen and partner["period_id"] == expected_period and partner["currency"] == "USD"
                and partner["financial_approval_performed"] is False, "Partner scope mismatch")
        seen.add(pid)
        require(isinstance(partner["partner"], str) and partner["partner"].strip() == partner["partner"] and
                partner["partner"].casefold() == partner["partner"] and partner["partner"], "Invalid canonical partner")
        status = partner["status"]
        require(status in JOB_STATES and partner["finance"]["status"] in FINANCE_STATES, "Unknown job/finance status")
        counters[status] += 1
        finance = partner["finance"]
        if finance["status"] == "CLOSED":
            require(money(finance["final_reconciled_revenue_usd"]) >= 0 and
                    money(finance["recorded_remaining_discrepancy_usd"]) == 0, "Invalid recorded closure")
            sha(finance["closure_sha256"])
        else:
            require(finance["final_reconciled_revenue_usd"] is None, "Unclosed final revenue not allowed")
        checks = partner["report_checks"]
        require(set(checks).issubset({"SSP", "DSP"}), "Unknown report source")
        for source, check in checks.items():
            relative_csv(check["path"])
            require(check["status"] in {"VALIDATED", "MISSING", "INVALID"}, "Unknown input status")
            if check["status"] == "VALIDATED":
                sha(check["sha256"])
                require(integer(check["records"]) > 0 and money(check["revenue_usd"]) >= 0, "Invalid input totals")
                integer(check["impressions"])
        if status != "COMPLETED":
            continue
        require(partner["artifact_directory"] == pid and set(checks) == {"SSP", "DSP"}
                and all(c["status"] == "VALIDATED" for c in checks.values()), "Completed job missing validated reports")
        expected_files.update(f"{pid}/{name}" for name in PARTNER_FILES)
        monthly = csv_rows(captured[f"{pid}/reconciliation_monthly.csv"])
        require(len(monthly) == 1 and monthly[0]["partner"] == partner["partner"]
                and monthly[0]["month"] == month, "Monthly artifact scope mismatch")
        for side in ("ssp", "dsp"):
            require(money(partner[f"{side}_revenue_usd"]) == money(monthly[0][f"{side}_revenue"])
                    == money(checks[side.upper()]["revenue_usd"]), "Source revenue differs")
            require(integer(partner[f"{side}_impressions"]) == int(monthly[0][f"{side}_impressions"])
                    == checks[side.upper()]["impressions"], "Source impressions differ")
        require(money(partner["ssp_revenue_usd"])-money(partner["dsp_revenue_usd"]) ==
                money(partner["original_gap_usd"]) == money(monthly[0]["revenue_gap"]), "Monthly gap differs")
        require(money(partner["original_absolute_row_gap_usd"]) == money(monthly[0]["absolute_revenue_gap"]),
                "Absolute row gap differs")
        rows = csv_rows(captured[f"{pid}/investigation_cases.csv"])
        require(len(rows) == integer(partner["analysis_case_count"]), "Case count mismatch")
        keys = set()
        for row in rows:
            require(row["period_id"] == expected_period and row["partner"] == partner["partner"]
                    and row["month"] == month and row["case_id"] == scoped_case_id(pid, month, row["local_case_id"]),
                    "Case scope mismatch")
            require(row["case_id"] not in keys, "Duplicate scoped case ID")
            keys.add(row["case_id"])
            start, end = date.fromisoformat(row["start_date"]), date.fromisoformat(row["end_date"])
            require(start <= end and start.isoformat()[:7] == month and end.isoformat()[:7] == month,
                    "Case dates outside period")
            require(money(row["ssp_revenue"])-money(row["dsp_revenue"]) == money(row["revenue_gap"])
                    and money(row["absolute_revenue_gap"]) >= abs(money(row["revenue_gap"])), "Case amounts invalid")
            disposition = row["orchestration_disposition"]
            expected = ("REVIEW_CANDIDATE" if finance["status"] == "NOT_REGISTERED" else
                        "HISTORICAL_OBSERVATION" if finance["status"] == "CLOSED" and
                        partner["closure_input_match"] is True else "HOLD_FOR_LEDGER_REVIEW")
            require(disposition == expected, "Case disposition conflicts with financial state")
            if disposition == "REVIEW_CANDIDATE":
                review_rows.append(row)
        for col, key in (("revenue_gap", "case_gap_usd"), ("absolute_revenue_gap", "case_absolute_gap_usd")):
            require(sum((money(r[col]) for r in rows), Decimal(0)) == money(partner[key]), "Case coverage mismatch")
        require(sum(row["orchestration_disposition"] == "REVIEW_CANDIDATE" for row in rows)
                == integer(partner["review_candidate_count"]), "Partner candidate count mismatch")
        policy = strict_json(captured[f"{pid}/policy_investigations.json"])
        require(isinstance(policy, list) and len(policy) == integer(partner["policy_draft_count"]), "Policy count mismatch")
        for draft in policy:
            case_id = draft["investigation"]["case_id"]
            require(draft["investigation"]["financial_approval"] is False
                    and case_id in keys and case_id not in drafts
                    and draft["context"]["case"]["case_id"] == case_id
                    and draft["context"]["case"]["partner"] == partner["partner"]
                    and draft["context"]["is_synthetic"] is True
                    and all(item["is_synthetic"] is True and item["partner"].strip().casefold() == partner["partner"]
                            for item in draft["context"]["evidence"])
                    and finance["status"] == "NOT_REGISTERED", "Unexpected policy approval or scope")
            drafts[case_id] = draft
        cases[pid] = rows
    require(expected_files == set(advertised), "Unexpected or missing batch artifacts")
    require(summary["job_counts"] == {k: counters[k] for k in JOB_STATES}, "Job count mismatch")
    queue = csv_rows(captured["review_candidates.csv"])
    require(Counter(canonical(r) for r in queue) == Counter(canonical(r) for r in review_rows),
            "Review queue differs from candidate cases")
    require(len(queue) == integer(summary["review_candidate_count"]), "Portfolio candidate count mismatch")
    completed = [p for p in partners if p["status"] == "COMPLETED"]
    for key, col in (("original_ssp_revenue_usd", "ssp_revenue_usd"),
                     ("original_dsp_revenue_usd", "dsp_revenue_usd"),
                     ("original_net_gap_usd", "original_gap_usd"),
                     ("original_absolute_row_gap_usd", "original_absolute_row_gap_usd")):
        require(money(summary[key]) == sum((money(p[col]) for p in completed), Decimal(0)), "Portfolio total mismatch")
    require(summary["original_case_count"] == sum(len(r) for r in cases.values()), "Portfolio case count mismatch")
    closed = [p for p in partners if p["finance"]["status"] == "CLOSED"]
    require(summary["closed_period_count"] == len(closed) and
            money(summary["recorded_closed_revenue_usd"]) ==
            sum((money(p["finance"]["final_reconciled_revenue_usd"]) for p in closed), Decimal(0)),
            "Recorded closure total mismatch")
    return summary, manifest, digest(manifest_bytes), cases, drafts


def case_identity(period, row):
    scope = {"period_id": period, "start_date": row["start_date"], "end_date": row["end_date"],
             "ad_formats": sorted({f.strip() for f in row["ad_formats"].split(",")}),
             "direction": row["direction"]}
    require(scope["direction"] and scope["ad_formats"] and all(scope["ad_formats"]), "Empty case scope")
    return "CASE-" + fingerprint(scope), scope


class PortfolioStore:
    def __init__(self, db_path):
        self.db_path = Path(db_path).resolve()
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self.connection() as conn:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
            if tables:
                require(tables == set(TABLES), "Not a Stage 9C store; refusing to modify existing database")
                require([r[0] for r in conn.execute("SELECT version FROM store_schema")] == [1], "Unsupported store schema")
            conn.executescript("BEGIN IMMEDIATE;\n" + SCHEMA + "\nCOMMIT;")

    @contextmanager
    def connection(self, write=False):
        conn = sqlite3.connect(str(self.db_path), timeout=30)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            conn.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def _audit(self, conn, kind, entity, actor, details):
        conn.execute("INSERT INTO storage_audit(event_type,entity_id,actor,details_json,created_at) VALUES(?,?,?,?,?)",
                     (kind, entity, actor, canonical(details), now()))

    def import_run(self, folder):
        summary, manifest, manifest_hash, cases, drafts = read_published_run(folder)
        run_id, month = summary["run_id"], summary["month"]
        with self.connection(write=True) as conn:
            previous = conn.execute("SELECT manifest_sha256,summary_json FROM runs WHERE run_id=?", (run_id,)).fetchone()
            if previous:
                require(previous["manifest_sha256"] == manifest_hash and previous["summary_json"] == canonical(summary),
                        "Run ID already imported with different content")
                return False
            conn.execute("INSERT INTO runs VALUES(?,?,?,?,?,?,?,?)",
                         (run_id, month, manifest_hash, summary["config_sha256"], now(),
                          canonical(summary), canonical(manifest), str(Path(folder).resolve())))
            for partner in summary["partners"]:
                pid, period = partner["partner_id"], partner["period_id"]
                conn.execute("INSERT OR IGNORE INTO partners VALUES(?,?,?)",
                             (pid, partner["partner"], partner["currency"]))
                existing = conn.execute("SELECT * FROM partners WHERE partner_id=?", (pid,)).fetchone()
                require(existing is not None and existing["canonical_partner"] == partner["partner"]
                        and existing["currency"] == partner["currency"], "Partner identity conflict")
                conn.execute("INSERT OR IGNORE INTO periods VALUES(?,?,?)", (period, pid, month))
                conn.execute("INSERT INTO period_observations VALUES(?,?,?,?,?)",
                             (run_id, period, partner["status"], partner["finance"]["status"], canonical(partner)))
                for source, check in partner["report_checks"].items():
                    report_hash = check["sha256"] if check["status"] == "VALIDATED" else None
                    if report_hash is not None:
                        conn.execute("INSERT OR IGNORE INTO report_versions VALUES(?,?,?)", (period, source, report_hash))
                    conn.execute("INSERT INTO run_reports VALUES(?,?,?,?,?,?)",
                                 (run_id, period, source, check["status"], report_hash, canonical(check)))
                for row in cases.get(pid, []):
                    key, scope = case_identity(period, row)
                    conn.execute("INSERT OR IGNORE INTO case_entities VALUES(?,?,?)", (key, period, canonical(scope)))
                    version_data = {
                        "case": {k: v for k,v in row.items() if k not in
                                 {"case_id", "local_case_id", "case_status", "financial_status", "orchestration_disposition"}},
                        "inputs": {source: check["sha256"] for source, check in partner["report_checks"].items()},
                        "config_sha256": summary["config_sha256"], "evidence_source_hashes": summary["evidence_source_hashes"],
                        "investigation_status": partner["investigation_status"]
                    }
                    version = fingerprint(version_data)
                    conn.execute("INSERT OR IGNORE INTO case_versions VALUES(?,?,?)",
                                 (key, version, canonical(version_data)))
                    draft = drafts.get(row["case_id"])
                    conn.execute("INSERT INTO case_observations VALUES(?,?,?,?,?,?,?,?)",
                                 (run_id, period, key, version, row["case_id"], row["orchestration_disposition"], canonical(row),
                                  canonical(draft) if draft is not None else None))
            self._audit(conn, "RUN_IMPORTED", run_id, "batch_import", {"manifest_sha256": manifest_hash})
            return True

    def _latest_periods(self, conn, month):
        return conn.execute("""
            SELECT o.* FROM period_observations o JOIN periods p ON p.period_id=o.period_id
            WHERE p.month=? AND o.run_id=(SELECT MAX(x.run_id) FROM period_observations x WHERE x.period_id=o.period_id)
            ORDER BY o.period_id
        """, (validate_month(month),)).fetchall()

    def _case_view(self, conn, entity, latest):
        observation = conn.execute("SELECT * FROM case_observations WHERE case_key=? AND run_id=?",
                                   (entity["case_key"], latest["run_id"])).fetchone()
        prior = conn.execute("SELECT * FROM case_observations WHERE case_key=? ORDER BY run_id DESC LIMIT 1",
                             (entity["case_key"],)).fetchone()
        current = observation or prior
        row = json.loads(current["payload_json"])
        result = {"case_key": entity["case_key"], "period_id": entity["period_id"],
                  "latest_period_run_id": latest["run_id"], "observation_run_id": current["run_id"],
                  "version_sha256": current["version_sha256"], "scoped_case_id": current["scoped_case_id"],
                  "amount_usd": row["revenue_gap"], "absolute_revenue_gap_usd": row["absolute_revenue_gap"],
                  "anomaly_type": row["anomaly_type"], "disposition": current["disposition"],
                  "start_date": row["start_date"], "end_date": row["end_date"], "ad_formats": row["ad_formats"],
                  "state": "NOT_OBSERVED", "active": False, "policy_draft_available": current["policy_json"] is not None}
        if latest["job_status"] != "COMPLETED":
            result["state"] = "INPUT_UNAVAILABLE"
        elif observation is None:
            result["state"] = "NOT_OBSERVED"   # Not equivalent to resolved.
        elif observation["disposition"] != "REVIEW_CANDIDATE" or latest["finance_status"] != "NOT_REGISTERED":
            result["state"] = observation["disposition"]
        else:
            result.update(state="OPEN", active=True)
            action = conn.execute("SELECT * FROM case_actions WHERE case_key=? ORDER BY action_id DESC LIMIT 1",
                                  (entity["case_key"],)).fetchone()
            # Version or intervening missing/held observation resets workflow state.
            if action and action["version_sha256"] == observation["version_sha256"]:
                interruption = conn.execute("""
                    SELECT 1 FROM period_observations p
                    LEFT JOIN case_observations c ON c.run_id=p.run_id AND c.case_key=?
                    WHERE p.period_id=? AND p.run_id>? AND p.run_id<=?
                      AND (c.case_key IS NULL OR c.version_sha256<>? OR c.disposition<>'REVIEW_CANDIDATE'
                           OR p.job_status<>'COMPLETED' OR p.finance_status<>'NOT_REGISTERED')
                    LIMIT 1
                    """, (entity["case_key"], entity["period_id"], action["run_id"], latest["run_id"],
                          observation["version_sha256"])).fetchone()
                if interruption is None:
                    result["state"] = action["to_state"]
        return result

    def _get_cases(self, conn, month, active_only=False):
        latest = {r["period_id"]: r for r in self._latest_periods(conn, month)}
        entities = conn.execute("SELECT c.* FROM case_entities c JOIN periods p ON p.period_id=c.period_id WHERE p.month=?",
                                (month,)).fetchall()
        rows = [self._case_view(conn, e, latest[e["period_id"]]) for e in entities]
        return sorted((r for r in rows if r["active"] or not active_only),
                      key=lambda r: (-money(r["absolute_revenue_gap_usd"]), r["case_key"]))

    def get_cases(self, month, active_only=False):
        with self.connection() as conn:
            return self._get_cases(conn, month, active_only)

    def case_history(self, case_key):
        with self.connection() as conn:
            entity = conn.execute("SELECT * FROM case_entities WHERE case_key=?", (case_key,)).fetchone()
            require(entity is not None, "Unknown case key")
            observations = []
            for row in conn.execute("SELECT * FROM case_observations WHERE case_key=? ORDER BY run_id", (case_key,)):
                item = dict(row)
                item["case"] = json.loads(item.pop("payload_json"))
                content = item.pop("policy_json")
                item["policy_draft"] = json.loads(content) if content is not None else None
                observations.append(item)
            actions = [dict(row) for row in conn.execute("SELECT * FROM case_actions WHERE case_key=? ORDER BY action_id", (case_key,))]
            return {"case_key": case_key, "scope": json.loads(entity["scope_json"]),
                    "observations": observations, "actions": actions}

    def record_action(self, case_key, expected_version, to_state, actor, notes):
        require(isinstance(actor, str) and actor.strip() and isinstance(notes, str) and notes.strip(),
                "Actor and notes required")
        sha(expected_version)
        with self.connection(write=True) as conn:
            entity = conn.execute("SELECT * FROM case_entities WHERE case_key=?", (case_key,)).fetchone()
            require(entity is not None, "Unknown case key")
            latest = conn.execute("SELECT * FROM period_observations WHERE period_id=? ORDER BY run_id DESC LIMIT 1",
                                  (entity["period_id"],)).fetchone()
            view = self._case_view(conn, entity, latest)
            require(view["active"] and view["version_sha256"] == expected_version, "Case unavailable or stale version")
            require(to_state in TRANSITIONS[view["state"]], "Invalid review-state transition")
            conn.execute("""INSERT INTO case_actions(case_key,version_sha256,run_id,from_state,to_state,actor,notes,created_at)
                            VALUES(?,?,?,?,?,?,?,?)""",
                         (case_key, expected_version, latest["run_id"], view["state"], to_state, actor.strip(), notes.strip(), now()))
            self._audit(conn, "CASE_REVIEW_ACTION", case_key, actor.strip(),
                        {"from": view["state"], "to": to_state, "version_sha256": expected_version, "notes": notes.strip()})
            return {"case_key": case_key, "state": to_state, "financial_approval_performed": False}

    def status(self, month):
        with self.connection() as conn:
            latest = self._latest_periods(conn, month)
            counts = {
                "runs": conn.execute("SELECT COUNT(*) FROM runs WHERE month=?", (month,)).fetchone()[0],
                "periods": len(latest),
                "report_versions": conn.execute("SELECT COUNT(*) FROM report_versions r JOIN periods p USING(period_id) WHERE p.month=?", (month,)).fetchone()[0],
                "case_entities": conn.execute("SELECT COUNT(*) FROM case_entities c JOIN periods p USING(period_id) WHERE p.month=?", (month,)).fetchone()[0],
                "case_versions": conn.execute("SELECT COUNT(*) FROM case_versions v JOIN case_entities c USING(case_key) JOIN periods p USING(period_id) WHERE p.month=?", (month,)).fetchone()[0],
                "case_observations": conn.execute("SELECT COUNT(*) FROM case_observations c JOIN periods p USING(period_id) WHERE p.month=?", (month,)).fetchone()[0],
                "audit_events_all_months": conn.execute("SELECT COUNT(*) FROM storage_audit").fetchone()[0],
            }
            result = [{"run_id": row["run_id"], **json.loads(row["payload_json"])} for row in latest]
            current_cases = self._get_cases(conn, month)
        return {"month": month, "counts": counts, "current_review_candidates": sum(c["active"] for c in current_cases),
                "periods": result, "financial_approval_performed": False}

    def history(self, month):
        validate_month(month)
        with self.connection() as conn:
            return [dict(r) for r in conn.execute(
                "SELECT run_id,month,imported_at,manifest_sha256,artifact_path FROM runs WHERE month=? ORDER BY run_id",
                (month,))]

    def audit(self):
        with self.connection() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM storage_audit ORDER BY event_id")]
