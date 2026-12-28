"""Isolated Stage 9B integration tests; no user database or reports are used."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pandas as pd

from finance.database import connect
from finance.ledger import FinancialLedger
from finance.closure import CLOSURE_SCHEMA, canonical_bytes
from finance.billing import BILLING_SCHEMA
from orchestration.registry import PartnerRegistry
from orchestration.demo import create_demo_reports
from orchestration.batch import run_batch, collect_inputs
from orchestration.financial_view import read_financial_views

CONFIG = Path(__file__).resolve().parents[1] / "config" / "partners.synthetic.json"
MONTH = "2026-11"


class BatchTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.registry = PartnerRegistry.load(CONFIG)
        self.db = self.root / "finance.db"
        FinancialLedger(self.db)
        self.ssp = self.write("data/raw/SSP_sample_Nov2026.csv",
            "Date,Partner,Ad Format,Impressions,Gross Revenue (USD)\n"
            "2026-11-12,DSP Alpha,Video,5000000,35000.00\n"
            "2026-11-21,DSP Alpha,Display,2000000,15000.00\n")
        self.dsp = self.write("data/raw/DSP_sample_Nov2026.csv",
            "report_date,buyer_name,media_type,billable_imps,spend_usd\n"
            "2026-11-12,DSP Alpha,video,4500000,30000.00\n"
            "2026-11-21,DSP Alpha,banner,1800000,13000.00\n")
        create_demo_reports(self.root, include_gamma=True)
        for name in ("partner_contracts.json", "ivt_evidence.json", "partner_responses.json"):
            self.write(f"data/synthetic/{name}", "[]")

    def write(self, relative, content):
        path = self.root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def execute(self, registry=None, db=None):
        return run_batch(self.root, registry or self.registry, MONTH, db or self.db)

    def partner(self, summary, pid):
        return next(p for p in summary["partners"] if p["partner_id"] == pid)

    def close_alpha_fixture(self):
        # Populate the real schema with a simulated already-closed record.
        # The actual approval workflow is independently tested in Stage 8C.
        ledger = FinancialLedger(self.db)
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
        conn = connect(self.db)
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

    def test_all_three_partners(self):
        summary, _ = self.execute()
        self.assertEqual(summary["job_counts"]["COMPLETED"], 3)
        self.assertEqual(summary["original_ssp_revenue_usd"], "160000.00")
        self.assertEqual(summary["original_dsp_revenue_usd"], "145500.00")
        self.assertEqual(summary["original_net_gap_usd"], "14500.00")

    def test_exact_tolerance_still_visible(self):
        summary, _ = self.execute()
        beta = self.partner(summary, "DSP-BETA")
        self.assertEqual(beta["operational_status"], "Within tolerance")
        self.assertEqual(beta["analysis_case_count"], 0)
        self.assertEqual(beta["outside_case_gap_usd"], "3500.00")
        self.assertEqual(beta["review_state"], "FINANCE_REVIEW_REQUIRED")

    def test_gamma_cases_and_coverage(self):
        summary, _ = self.execute()
        gamma = self.partner(summary, "DSP-GAMMA")
        self.assertEqual(gamma["analysis_case_count"], 2)
        self.assertEqual(gamma["case_gap_usd"], "4000.00")
        self.assertEqual(float(gamma["outside_case_gap_usd"]), 0)

    def test_scoped_active_cases(self):
        _, folder = self.execute()
        cases = pd.read_csv(folder / "review_candidates.csv")
        self.assertFalse(cases["case_id"].duplicated().any())
        self.assertEqual(len(cases), 4)
        self.assertTrue(cases["case_id"].str.contains(":REC-").all())

    def test_closed_finance_not_reopened(self):
        self.close_alpha_fixture()
        summary, folder = self.execute()
        alpha = self.partner(summary, "DSP-ALPHA")
        self.assertEqual(alpha["review_state"], "HISTORICAL_CLOSED")
        self.assertEqual(alpha["finance"]["final_reconciled_revenue_usd"], "45000.00")
        self.assertEqual(alpha["finance"]["billing_status"], "RECONCILED")
        self.assertEqual(alpha["analysis_case_count"], 2)
        self.assertEqual(alpha["review_candidate_count"], 0)
        self.assertEqual(summary["recorded_closed_revenue_usd"], "45000.00")
        self.assertEqual(summary["unregistered_analyzed_net_gap_usd"], "7500.00")
        self.assertEqual(set(pd.read_csv(folder / "review_candidates.csv")["partner"]), {"dsp gamma"})

    def test_changed_closed_report_does_not_reopen(self):
        self.close_alpha_fixture()
        self.dsp.write_bytes(self.dsp.read_bytes().replace(b"30000.00", b"30001.00"))
        summary, _ = self.execute()
        alpha = self.partner(summary, "DSP-ALPHA")
        self.assertEqual(alpha["review_state"], "CLOSED_BASELINE_CHANGED")
        self.assertEqual(alpha["finance"]["status"], "CLOSED")
        self.assertEqual(alpha["review_candidate_count"], 0)

    def test_same_totals_changed_bytes_flagged(self):
        self.close_alpha_fixture()
        self.dsp.write_bytes(self.dsp.read_bytes() + b"\n")
        summary, _ = self.execute()
        self.assertEqual(self.partner(summary, "DSP-ALPHA")["review_state"], "CLOSED_BASELINE_CHANGED")

    def test_database_unchanged(self):
        self.close_alpha_fixture()
        before = self.db.read_bytes()
        self.execute()
        self.assertEqual(self.db.read_bytes(), before)

    def test_finance_db_missing_is_unknown(self):
        missing = self.root / "missing.db"
        summary, _ = self.execute(db=missing)
        self.assertFalse(missing.exists())
        self.assertEqual(summary["review_candidate_count"], 0)
        self.assertEqual(self.partner(summary, "DSP-ALPHA")["finance"]["status"], "UNAVAILABLE")

    def test_open_existing_ledger_not_reseeded(self):
        FinancialLedger(self.db).create_period(period_id="DSP-ALPHA-2026-11",
            partner="dsp alpha", month=MONTH, ssp_revenue="50000", dsp_revenue="43000",
            actor="fixture", is_synthetic=True)
        summary, _ = self.execute()
        alpha = self.partner(summary, "DSP-ALPHA")
        self.assertEqual(alpha["review_state"], "EXISTING_LEDGER_REVIEW")
        self.assertEqual(alpha["review_candidate_count"], 0)

    def test_missing_dsp_report_isolated(self):
        (self.root / "data/synthetic/stage9/DSP_gamma_2026-11.csv").unlink()
        summary, folder = self.execute()
        self.assertEqual(summary["job_counts"]["COMPLETED"], 2)
        self.assertEqual(summary["job_counts"]["BLOCKED"], 1)
        self.assertEqual(self.partner(summary, "DSP-GAMMA")["report_checks"]["DSP"]["status"], "MISSING")
        self.assertFalse((folder / "DSP-GAMMA").exists())
        self.assertEqual(summary["original_ssp_revenue_usd"], "120000.00")

    def test_malformed_partner_report_isolated(self):
        self.dsp.write_text("wrong,headers\na,b\n", encoding="utf-8")
        summary, _ = self.execute()
        self.assertEqual(summary["job_counts"]["COMPLETED"], 2)
        self.assertEqual(self.partner(summary, "DSP-ALPHA")["status"], "BLOCKED")

    def test_engine_exception_isolated(self):
        from orchestration import batch
        original = batch.build_reconciliation_reports
        def fail_alpha(ssp, dsp, **kwargs):
            if ssp.iloc[0]["partner"] == "dsp alpha":
                raise RuntimeError("synthetic failure")
            return original(ssp, dsp, **kwargs)
        with patch.object(batch, "build_reconciliation_reports", side_effect=fail_alpha):
            summary, folder = self.execute()
        self.assertEqual(summary["job_counts"]["FAILED"], 1)
        self.assertEqual(summary["job_counts"]["COMPLETED"], 2)
        self.assertFalse((folder / "DSP-ALPHA").exists())

    def test_policy_draft_requires_evidence(self):
        summary, folder = self.execute()
        gamma = self.partner(summary, "DSP-GAMMA")
        self.assertEqual(gamma["investigation_status"], "POLICY_DRAFTED")
        drafts = json.loads((folder / "DSP-GAMMA/policy_investigations.json").read_text())
        self.assertEqual(len(drafts), 2)
        for item in drafts:
            self.assertFalse(item["investigation"]["financial_approval"])
            self.assertFalse(item["investigation"]["root_cause_verified"])
            self.assertIn("Applicable partner contract", item["context"]["missing_evidence"])

    def test_missing_evidence_does_not_invent_policy(self):
        (self.root / "data/synthetic/partner_contracts.json").unlink()
        summary, folder = self.execute()
        self.assertEqual(self.partner(summary, "DSP-GAMMA")["investigation_status"], "EVIDENCE_UNAVAILABLE")
        self.assertEqual(json.loads((folder / "DSP-GAMMA/policy_investigations.json").read_text()), [])

    def test_run_folders_never_overwrite(self):
        _, first = self.execute()
        original = (first / "portfolio_summary.json").read_bytes()
        _, second = self.execute()
        self.assertNotEqual(first, second)
        self.assertEqual((first / "portfolio_summary.json").read_bytes(), original)

    def test_artifact_hashes(self):
        _, folder = self.execute()
        manifest = json.loads((folder / "artifact_manifest.json").read_text())["sha256"]
        actual = {str(path.relative_to(folder)).replace("\\", "/") for path in folder.rglob("*") if path.is_file()}
        self.assertEqual(actual, set(manifest) | {"artifact_manifest.json"})
        for name, digest in manifest.items():
            self.assertEqual(hashlib.sha256((folder / name).read_bytes()).hexdigest(), digest)

    def test_original_files_unchanged(self):
        before = self.ssp.read_bytes(), self.dsp.read_bytes()
        self.execute()
        self.assertEqual((self.ssp.read_bytes(), self.dsp.read_bytes()), before)
        self.assertFalse((self.root / "data/processed/investigation_cases.csv").exists())

    def test_tolerance_is_partner_specific(self):
        raw = json.loads(CONFIG.read_text())
        raw["partners"][1]["financial_rules"]["tolerance_pct"] = "4"
        registry = PartnerRegistry.load(self.write("custom.json", json.dumps(raw)))
        summary, _ = self.execute(registry=registry)
        self.assertEqual(self.partner(summary, "DSP-BETA")["analysis_case_count"], 2)

    def test_opposite_gaps_do_not_cancel_absolute_exposure(self):
        self.dsp.write_bytes(self.dsp.read_bytes().replace(b"13000.00", b"20000.00"))
        summary, _ = self.execute()
        alpha = self.partner(summary, "DSP-ALPHA")
        self.assertEqual(float(alpha["original_gap_usd"]), 0)
        self.assertEqual(alpha["original_absolute_row_gap_usd"], "10000.00")
        self.assertEqual(alpha["review_state"], "INVESTIGATION_REQUIRED")

    def test_offset_impression_gaps_remain_visible(self):
        self.dsp.write_text(
            "report_date,buyer_name,media_type,billable_imps,spend_usd\n"
            "2026-11-12,DSP Alpha,video,4800000,35000.00\n"
            "2026-11-21,DSP Alpha,banner,2200000,15000.00\n", encoding="utf-8")
        summary, _ = self.execute()
        alpha = self.partner(summary, "DSP-ALPHA")
        self.assertEqual(alpha["impression_gap"], 0)
        self.assertEqual(alpha["absolute_impression_gap"], 400000)
        self.assertEqual(alpha["review_state"], "FINANCE_REVIEW_REQUIRED")

    def test_missing_record_remains_anomaly(self):
        self.dsp.write_text(
            "report_date,buyer_name,media_type,billable_imps,spend_usd\n"
            "2026-11-12,DSP Alpha,video,4500000,30000.00\n", encoding="utf-8")
        summary, _ = self.execute()
        alpha = self.partner(summary, "DSP-ALPHA")
        self.assertEqual(alpha["missing_records"], 1)
        self.assertEqual(alpha["operational_status"], "Missing data")
        self.assertGreater(alpha["analysis_case_count"], 0)

    def test_evidence_provenance_captured(self):
        summary, _ = self.execute()
        self.assertEqual(len(summary["evidence_source_hashes"]), 3)
        for path, digest in summary["evidence_source_hashes"].items():
            self.assertEqual(hashlib.sha256((self.root / path).read_bytes()).hexdigest(), digest)

    def test_inconsistent_shared_file_capture_blocked(self):
        from orchestration import batch
        original = batch.load_partner_report
        def changed(root, registry, partner, month, source):
            frame, meta = original(root, registry, partner, month, source)
            if partner.partner_id == "DSP-GAMMA" and source == "SSP":
                meta["sha256"] = "changed"
            return frame, meta
        with patch.object(batch, "load_partner_report", side_effect=changed):
            jobs = collect_inputs(self.root, self.registry, self.registry.partners.values(), MONTH)
        self.assertEqual(jobs["DSP-BETA"]["checks"]["SSP"]["status"], "INVALID")
        self.assertEqual(jobs["DSP-GAMMA"]["checks"]["SSP"]["status"], "INVALID")


if __name__ == "__main__":
    unittest.main()
