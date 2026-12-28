"""Stage 9C integration tests using actual Stage 9B artifacts and SQLite."""
import hashlib
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest

from finance.ledger import FinancialLedger
from finance.database import connect
from finance.closure import CLOSURE_SCHEMA, canonical_bytes
from finance.billing import BILLING_SCHEMA
from orchestration.batch import run_batch
from orchestration.demo import create_demo_reports
from orchestration.registry import PartnerRegistry
from orchestration.storage import PortfolioStore

CONFIG = Path(__file__).resolve().parents[1] / "config/partners.synthetic.json"
MONTH = "2026-11"


class StorageTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.registry = PartnerRegistry.load(CONFIG)
        self.finance = self.root / "finance.db"
        FinancialLedger(self.finance)
        self.ssp = self.write("data/raw/SSP_sample_Nov2026.csv",
            "Date,Partner,Ad Format,Impressions,Gross Revenue (USD)\n2026-11-12,DSP Alpha,Video,5000000,35000.00\n2026-11-21,DSP Alpha,Display,2000000,15000.00\n")
        self.dsp = self.write("data/raw/DSP_sample_Nov2026.csv",
            "report_date,buyer_name,media_type,billable_imps,spend_usd\n2026-11-12,DSP Alpha,video,4500000,30000.00\n2026-11-21,DSP Alpha,banner,1800000,13000.00\n")
        create_demo_reports(self.root, include_gamma=True)
        for name in ("partner_contracts.json", "ivt_evidence.json", "partner_responses.json"):
            self.write(f"data/synthetic/{name}", "[]")
        self.store = PortfolioStore(self.root / "portfolio.db")

    def write(self, path, value):
        p = self.root / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(value, encoding="utf-8")
        return p

    def run_folder(self):
        return run_batch(self.root, self.registry, MONTH, self.finance)[1]

    def import_new(self):
        folder = self.run_folder()
        self.assertTrue(self.store.import_run(folder))
        return folder

    def gamma_case(self):
        return next(c for c in self.store.get_cases(MONTH, True) if c["period_id"] == "DSP-GAMMA-2026-11")

    def modify_gamma(self, old="18000.00", new="17000.00"):
        p = self.root / "data/synthetic/stage9/DSP_gamma_2026-11.csv"
        p.write_text(p.read_text().replace(old, new), encoding="utf-8")

    def rehash(self, folder, filename):
        p = folder / "artifact_manifest.json"
        m = json.loads(p.read_text())
        m["sha256"][filename] = hashlib.sha256((folder / filename).read_bytes()).hexdigest()
        p.write_text(json.dumps(m), encoding="utf-8")

    def close_alpha_fixture(self):
        # Populate the real schema with a simulated already-closed record.
        # The actual approval workflow is independently tested in Stage 8C.
        ledger = FinancialLedger(self.finance)
        ledger.create_period(period_id="DSP-ALPHA-2026-11", partner="dsp alpha", month=MONTH,
                             ssp_revenue="50000", dsp_revenue="43000", actor="fixture", is_synthetic=True)
        snap = {
            "period_id": "DSP-ALPHA-2026-11", "partner": "dsp alpha", "month": MONTH, "currency": "USD",
            "is_synthetic": True, "closure_status": "CLOSED", "closed_by": "fixture", "closed_at": "2026-12-01",
            "original_ssp_revenue_usd": "50000.00", "original_dsp_revenue_usd": "43000.00",
            "adjusted_ssp_revenue_usd": "45000.00", "adjusted_dsp_revenue_usd": "45000.00",
            "final_reconciled_revenue_usd": "45000.00", "remaining_discrepancy_usd": "0.00",
            "unallocated_discrepancy_usd": "0.00", "approved_deductions_usd": "5000.00",
            "approved_adjustments": [{"source_hashes": {
                str(path.relative_to(self.root)).replace("/", "\\"): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in (self.ssp, self.dsp)}}]
        }
        content = canonical_bytes(snap)
        conn = connect(self.finance)
        try:
            conn.executescript(CLOSURE_SCHEMA)
            conn.executescript(BILLING_SCHEMA)
            conn.execute("INSERT INTO period_closures VALUES (?,?,?,?,?,?,?)",
                (snap["period_id"], 4500000, snap["closed_by"], snap["closed_at"],
                 content.decode(), hashlib.sha256(content).hexdigest(), 1))
            for kind, details in [
                ("NOTICE_CONFIRMED", {}),
                ("INVOICE_MATCHED", {"period_id": snap["period_id"], "status": "MATCHED",
                   "expected_revenue_usd": "45000.00", "invoice_revenue_usd": "45000.00",
                   "invoice_discrepancy_usd": "0.00", "is_synthetic": True})
            ]:
                conn.execute("""INSERT INTO billing_events(period_id,event_type,fingerprint,actor,details_json,created_at)
                                VALUES(?,?,?,?,?,?)""",
                             (snap["period_id"], kind, kind, "fixture", json.dumps(details), "2026-12-01"))
            conn.commit()
        finally:
            conn.close()

    def test_closed_alpha_is_historical(self):
        self.close_alpha_fixture()
        self.import_new()
        status = self.store.status(MONTH)
        self.assertEqual(status["current_review_candidates"], 2)
        self.assertEqual(status["counts"]["case_entities"], 4)
        alpha = next(p for p in status["periods"] if p["partner_id"] == "DSP-ALPHA")
        self.assertEqual(alpha["finance"]["final_reconciled_revenue_usd"], "45000.00")
        self.assertEqual(alpha["finance"]["billing_status"], "RECONCILED")
        observations = [r for r in self.store.get_cases(MONTH) if r["period_id"] == "DSP-ALPHA-2026-11"]
        self.assertTrue(all(r["state"] == "HISTORICAL_OBSERVATION" and not r["active"] for r in observations))

    def test_policy_draft_retained_in_database(self):
        self.import_new()
        c = self.gamma_case()
        self.assertTrue(c["policy_draft_available"])
        history = self.store.case_history(c["case_key"])
        draft = history["observations"][0]["policy_draft"]
        self.assertFalse(draft["investigation"]["financial_approval"])
        self.assertIn("Applicable partner contract", draft["context"]["missing_evidence"])

    def test_case_history_includes_review_actions(self):
        self.import_new()
        c = self.gamma_case()
        self.store.record_action(c["case_key"], c["version_sha256"], "IN_REVIEW", "adops", "reviewing")
        self.store.record_action(c["case_key"], c["version_sha256"], "FINANCE_REVIEW_REQUESTED", "adops", "request")
        self.import_new()
        h = self.store.case_history(c["case_key"])
        self.assertEqual(len(h["observations"]), 2)
        self.assertEqual([x["to_state"] for x in h["actions"]], ["IN_REVIEW", "FINANCE_REVIEW_REQUESTED"])

    def test_import_complete_run(self):
        self.import_new()
        s = self.store.status(MONTH)
        self.assertEqual(s["counts"]["runs"], 1)
        self.assertEqual(s["counts"]["periods"], 3)
        self.assertEqual(s["counts"]["report_versions"], 6)
        self.assertEqual(s["counts"]["case_entities"], 4)
        self.assertEqual(s["current_review_candidates"], 4)

    def test_idempotent_import(self):
        folder = self.import_new()
        self.assertFalse(self.store.import_run(folder))
        self.assertEqual(len(self.store.audit()), 1)

    def test_unchanged_rerun_reuses_versions(self):
        self.import_new()
        self.import_new()
        s = self.store.status(MONTH)["counts"]
        self.assertEqual((s["runs"], s["report_versions"], s["case_entities"], s["case_versions"], s["case_observations"]),
                         (2, 6, 4, 4, 8))

    def test_revised_report_versions(self):
        self.import_new()
        before = self.gamma_case()
        self.modify_gamma()
        self.import_new()
        after = next(c for c in self.store.get_cases(MONTH, True) if c["case_key"] == before["case_key"])
        self.assertNotEqual(before["version_sha256"], after["version_sha256"])
        self.assertEqual(self.store.status(MONTH)["counts"]["report_versions"], 7)

    def test_tampered_file_rejected(self):
        folder = self.run_folder()
        (folder / "review_candidates.csv").write_text("changed", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.store.import_run(folder)
        self.assertEqual(len(self.store.history(MONTH)), 0)

    def test_missing_artifact_rejected(self):
        folder = self.run_folder()
        (folder / "DSP-ALPHA/reconciliation_daily.csv").unlink()
        with self.assertRaises(ValueError):
            self.store.import_run(folder)

    def test_extra_artifact_rejected(self):
        folder = self.run_folder()
        (folder / "extra.csv").write_text("x", encoding="utf-8")
        with self.assertRaises(ValueError):
            self.store.import_run(folder)

    def test_rehashed_inconsistent_summary_rejected(self):
        folder = self.run_folder()
        p = folder / "portfolio_summary.json"
        data = json.loads(p.read_text())
        data["original_net_gap_usd"] = "0"
        p.write_text(json.dumps(data), encoding="utf-8")
        self.rehash(folder, p.name)
        with self.assertRaises(ValueError):
            self.store.import_run(folder)

    def test_rehashed_candidate_queue_rejected(self):
        folder = self.run_folder()
        p = folder / "review_candidates.csv"
        p.write_text(p.read_text().replace("DSP-GAMMA-2026-11:REC-001", "bad-case"), encoding="utf-8")
        self.rehash(folder, p.name)
        with self.assertRaises(ValueError):
            self.store.import_run(folder)

    def test_duplicate_run_id_changed_manifest_rejected(self):
        folder = self.import_new()
        p = folder / "DSP-GAMMA/reconciliation_daily.csv"
        p.write_bytes(p.read_bytes() + b"\n")
        self.rehash(folder, "DSP-GAMMA/reconciliation_daily.csv")
        with self.assertRaises(ValueError):
            self.store.import_run(folder)

    def test_older_import_does_not_replace_latest(self):
        first = self.run_folder()
        self.modify_gamma()
        second = self.import_new()
        self.assertTrue(self.store.import_run(first))
        self.assertEqual(self.gamma_case()["latest_period_run_id"], second.name)

    def test_blocked_latest_hides_stale_candidates(self):
        self.import_new()
        (self.root / "data/synthetic/stage9/DSP_gamma_2026-11.csv").unlink()
        self.import_new()
        rows = [c for c in self.store.get_cases(MONTH) if c["period_id"] == "DSP-GAMMA-2026-11"]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(not r["active"] and r["state"] == "INPUT_UNAVAILABLE" for r in rows))

    def test_disappeared_case_not_resolved(self):
        self.import_new()
        self.modify_gamma(new="20000.00")
        self.import_new()
        rows = [c for c in self.store.get_cases(MONTH) if c["period_id"] == "DSP-GAMMA-2026-11"]
        self.assertTrue(all(r["state"] == "NOT_OBSERVED" and not r["active"] for r in rows))

    def test_manual_review_and_audit(self):
        self.import_new()
        c = self.gamma_case()
        self.store.record_action(c["case_key"], c["version_sha256"], "IN_REVIEW", "adops", "Review started")
        self.assertEqual(next(x for x in self.store.get_cases(MONTH) if x["case_key"] == c["case_key"])["state"], "IN_REVIEW")
        self.assertEqual(len(self.store.audit()), 2)

    def test_invalid_transition_no_event(self):
        self.import_new()
        c = self.gamma_case()
        with self.assertRaises(ValueError):
            self.store.record_action(c["case_key"], c["version_sha256"], "FINANCE_REVIEW_REQUESTED", "adops", "skip")
        self.assertEqual(len(self.store.audit()), 1)

    def test_review_persists_unchanged_rerun(self):
        self.import_new()
        c = self.gamma_case()
        self.store.record_action(c["case_key"], c["version_sha256"], "IN_REVIEW", "adops", "Review")
        self.import_new()
        self.assertEqual(next(x for x in self.store.get_cases(MONTH) if x["case_key"] == c["case_key"])["state"], "IN_REVIEW")

    def test_new_version_resets_review(self):
        self.import_new()
        c = self.gamma_case()
        self.store.record_action(c["case_key"], c["version_sha256"], "IN_REVIEW", "adops", "Review")
        self.modify_gamma()
        self.import_new()
        self.assertEqual(next(x for x in self.store.get_cases(MONTH) if x["case_key"] == c["case_key"])["state"], "OPEN")
        with self.assertRaises(ValueError):
            self.store.record_action(c["case_key"], c["version_sha256"], "EVIDENCE_REQUESTED", "adops", "stale")

    def test_reappeared_version_resets_review(self):
        self.import_new()
        c = self.gamma_case()
        self.store.record_action(c["case_key"], c["version_sha256"], "IN_REVIEW", "adops", "Review")
        p = self.root / "data/synthetic/stage9/DSP_gamma_2026-11.csv"
        original = p.read_bytes()
        p.unlink()
        self.import_new()
        p.write_bytes(original)
        self.import_new()
        self.assertEqual(next(x for x in self.store.get_cases(MONTH) if x["case_key"] == c["case_key"])["state"], "OPEN")

    def test_existing_ledger_holds_candidates(self):
        self.import_new()
        c = self.gamma_case()
        FinancialLedger(self.finance).create_period(period_id="DSP-GAMMA-2026-11", partner="dsp gamma", month=MONTH,
            ssp_revenue="40000", dsp_revenue="36000", actor="fixture", is_synthetic=True)
        self.import_new()
        view = next(x for x in self.store.get_cases(MONTH) if x["case_key"] == c["case_key"])
        self.assertFalse(view["active"])
        self.assertEqual(view["state"], "HOLD_FOR_LEDGER_REVIEW")

    def test_partial_import_transaction_rolls_back(self):
        folder = self.run_folder()
        with self.store.connection(write=True) as conn:
            conn.execute("INSERT INTO partners VALUES('DSP-BETA','conflicting name','USD')")
        with self.assertRaises(ValueError):
            self.store.import_run(folder)
        self.assertEqual(self.store.status(MONTH)["counts"]["runs"], 0)
        self.assertEqual(self.store.status(MONTH)["counts"]["periods"], 0)

    def test_store_does_not_touch_finance(self):
        before = self.finance.read_bytes()
        self.import_new()
        self.assertEqual(self.finance.read_bytes(), before)
        with self.assertRaises(ValueError):
            PortfolioStore(self.finance)
        self.assertEqual(self.finance.read_bytes(), before)

    def test_history_immutable(self):
        self.import_new()
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.connection(write=True) as conn:
                conn.execute("DELETE FROM runs")
        with self.assertRaises(sqlite3.IntegrityError):
            with self.store.connection(write=True) as conn:
                conn.execute("UPDATE case_entities SET scope_json='{}'")

    def test_empty_month(self):
        status = self.store.status("2026-12")
        self.assertEqual(status["counts"]["runs"], 0)
        self.assertEqual(status["current_review_candidates"], 0)


if __name__ == "__main__":
    unittest.main()
