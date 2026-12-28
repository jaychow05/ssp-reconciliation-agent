"""Stage 9D tests using generated batch, central store and ledger fixtures."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
import csv
from finance.ledger import FinancialLedger
from finance.database import connect
from finance.closure import CLOSURE_SCHEMA, canonical_bytes
from finance.billing import BILLING_SCHEMA
from orchestration.batch import run_batch
from orchestration.demo import create_demo_reports
from orchestration.registry import PartnerRegistry
from orchestration.storage import PortfolioStore
from orchestration.portfolio_reporting import build_portfolio, export_portfolio, write_csv

CONFIG = Path(__file__).resolve().parents[1] / "config/partners.synthetic.json"
MONTH = "2026-11"

class ReportingTests(unittest.TestCase):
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

    def close_alpha_fixture(self, matched=True):
        # Populate the real schema with a simulated already-closed record.
        # The actual approval workflow is independently tested in Stage 8C.
        ledger = FinancialLedger(self.finance)
        ledger.create_period(period_id="DSP-ALPHA-2026-11", partner="dsp alpha", month=MONTH,
                             ssp_revenue="50000", dsp_revenue="43000", actor="fixture", is_synthetic=True)
        for idx, kind, value in [(1, "IVT_DEDUCTION", "5000"), (2, "DSP_REVENUE_CORRECTION", "2000")]:
            ledger.create_case(f"REC-{idx:03d}", "DSP-ALPHA-2026-11", value, "fixture", "fixture")
            ledger.propose_adjustment(f"ADJ-{idx:03d}", f"REC-{idx:03d}", kind, value, f"CLAIM-{idx}", "fixture", "analyst")
            ledger.verify_adjustment(f"ADJ-{idx:03d}", f"VERIFY-{idx}", "fixture", "verifier")
            ledger.approve_adjustment(f"ADJ-{idx:03d}", "fixture", "finance")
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
                ("INVOICE_MATCHED" if matched else "INVOICE_MISMATCH", {"period_id": snap["period_id"], "status": "MATCHED" if matched else "MISMATCH",
                   "expected_revenue_usd": "45000.00", "invoice_revenue_usd": "45000.00" if matched else "46000.00",
                   "invoice_discrepancy_usd": "0.00" if matched else "1000.00", "is_synthetic": True})
            ]:
                conn.execute("""INSERT INTO billing_events(period_id,event_type,fingerprint,actor,details_json,created_at)
                                VALUES(?,?,?,?,?,?)""",
                             (snap["period_id"], kind, kind, "fixture", json.dumps(details), "2026-12-01"))
            conn.commit()
        finally:
            conn.close()

    def report(self, registry=None, finance=None):
        return build_portfolio(self.store.db_path, finance or self.finance, registry or self.registry, MONTH)

    def closed_report(self):
        self.close_alpha_fixture()
        self.import_new()
        return self.report()

    def partner(self, report, pid):
        return next(r for r in report["partners"] if r["partner_id"] == pid)

    def test_portfolio_original_amounts(self):
        r = self.closed_report()
        self.assertEqual(r["totals"]["original_ssp_revenue_usd"], "160000.00")
        self.assertEqual(r["totals"]["original_dsp_revenue_usd"], "145500.00")
        self.assertEqual(r["totals"]["original_net_gap_usd"], "14500.00")

    def test_closed_revenue_not_outstanding(self):
        r = self.closed_report()
        self.assertEqual(r["totals"]["recorded_closed_revenue_usd"], "45000.00")
        self.assertEqual(r["totals"]["provisional_unregistered_net_gap_usd"], "7500.00")
        a = self.partner(r, "DSP-ALPHA")
        self.assertEqual(a["recorded_remaining_net_gap_usd"], "0.00")
        self.assertIsNone(a["provisional_net_gap_usd"])
        self.assertEqual(a["priority"], "NONE")

    def test_ranking(self):
        r = self.closed_report()
        self.assertEqual([p["partner_id"] for p in r["partners"]], ["DSP-GAMMA","DSP-BETA","DSP-ALPHA"])
        self.assertEqual([p["priority"] for p in r["partners"]], ["P1","P2","NONE"])

    def test_beta_no_case_still_review(self):
        r = self.closed_report()
        p = self.partner(r, "DSP-BETA")
        self.assertEqual(p["active_cases"], 0)
        self.assertEqual(p["outside_case_gap_usd"], "3500.00")
        self.assertEqual(p["priority"], "P2")

    def test_gamma_only_active_cases(self):
        r = self.closed_report()
        self.assertEqual(len(r["case_queue"]), 2)
        self.assertTrue(all(c["period_id"] == "DSP-GAMMA-2026-11" for c in r["case_queue"]))

    def test_evidence_queue_not_sent(self):
        r = self.closed_report()
        self.assertTrue(r["evidence_queue"])
        self.assertTrue(all(e["actual_request_sent"] == "UNKNOWN" for e in r["evidence_queue"]))
        self.assertIn("Applicable partner contract", {e["evidence_needed"] for e in r["evidence_queue"]})

    def test_latest_review_state(self):
        self.closed_report()
        c = self.gamma_case()
        self.store.record_action(c["case_key"], c["version_sha256"], "IN_REVIEW", "demo", "review")
        r = self.report()
        case = next(x for x in r["case_queue"] if x["case_key"] == c["case_key"])
        self.assertEqual(case["state"], "IN_REVIEW")

    def test_repeated_batch_no_double_count(self):
        self.closed_report()
        self.import_new()
        r = self.report()
        self.assertEqual(r["coverage"]["periods"], 3)
        self.assertEqual(r["coverage"]["active_case_count"], 2)
        self.assertEqual(r["totals"]["original_net_gap_usd"], "14500.00")

    def test_missing_input_unknown_not_zero(self):
        self.closed_report()
        (self.root / "data/synthetic/stage9/DSP_gamma_2026-11.csv").unlink()
        self.import_new()
        r = self.report()
        gamma = self.partner(r, "DSP-GAMMA")
        self.assertIsNone(gamma["provisional_net_gap_usd"])
        self.assertEqual(gamma["priority"], "P0")
        self.assertEqual(r["coverage"]["unknown_exposure_periods"], 1)
        self.assertEqual(r["coverage"]["active_case_count"], 0)

    def test_no_imported_run_is_visible(self):
        r = self.report()
        self.assertEqual(r["coverage"]["analyzed"], 0)
        self.assertEqual(r["coverage"]["periods"], 3)
        self.assertEqual(r["priorities"]["P0"], 3)
        self.assertEqual(r["coverage"]["unknown_exposure_periods"], 3)

    def test_missing_finance_db_suppresses_candidates(self):
        self.closed_report()
        missing = self.root / "missing.db"
        r = self.report(finance=missing)
        self.assertFalse(missing.exists())
        self.assertEqual(r["coverage"]["unknown_exposure_periods"], 3)
        self.assertEqual(r["coverage"]["active_case_count"], 0)

    def test_live_ledger_registration_suppresses_candidate(self):
        self.closed_report()
        FinancialLedger(self.finance).create_period("DSP-GAMMA-2026-11","dsp gamma",MONTH,"40000","36000","fixture",True)
        r = self.report()
        gamma = self.partner(r, "DSP-GAMMA")
        self.assertEqual(gamma["priority"], "P0")
        self.assertTrue(gamma["finance_snapshot_changed"])
        self.assertIsNone(gamma["provisional_net_gap_usd"])
        self.assertEqual(gamma["recorded_remaining_net_gap_usd"], "4000.00")
        self.assertEqual(r["coverage"]["active_case_count"], 0)
        self.assertEqual(r["totals"]["provisional_unregistered_net_gap_usd"], "3500.00")

    def test_pending_adjustments_do_not_reduce_live_gap(self):
        self.closed_report()
        ledger = FinancialLedger(self.finance)
        ledger.create_period("DSP-GAMMA-2026-11","dsp gamma",MONTH,"40000","36000","fixture",True)
        ledger.create_case("G-C1","DSP-GAMMA-2026-11","4000","fixture","fixture")
        ledger.propose_adjustment("G-ADJ","G-C1","IVT_DEDUCTION","1500","CLAIM","fixture","analyst")
        self.import_new()
        r = self.report()
        p = self.partner(r, "DSP-GAMMA")
        self.assertEqual(p["pending_deductions_usd"], "1500.00")
        self.assertEqual(p["recorded_remaining_net_gap_usd"], "4000.00")
        ledger.verify_adjustment("G-ADJ","PROOF","fixture","verifier")
        ledger.approve_adjustment("G-ADJ","fixture","finance")
        r = self.report()
        p = self.partner(r, "DSP-GAMMA")
        self.assertEqual(p["recorded_remaining_net_gap_usd"], "2500.00")
        self.assertEqual(p["pending_deductions_usd"], "0.00")

    def test_changed_closed_report_p0(self):
        self.closed_report()
        self.dsp.write_bytes(self.dsp.read_bytes()+b"\n")
        self.import_new()
        r = self.report()
        a = self.partner(r, "DSP-ALPHA")
        self.assertFalse(a["closed_baseline_match"])
        self.assertEqual(a["priority"], "P0")
        self.assertEqual(a["recorded_closed_revenue_usd"], "45000.00")
        self.assertEqual(a["active_cases"], 0)

    def test_config_change_suppresses_stale_case_queue(self):
        self.closed_report()
        raw = json.loads(CONFIG.read_text())
        raw["partners"][2]["financial_rules"]["tolerance_pct"] = "4"
        registry = PartnerRegistry.load(self.write("config.json", json.dumps(raw)))
        r = self.report(registry=registry)
        self.assertEqual(r["coverage"]["active_case_count"], 0)
        self.assertEqual(r["priorities"]["P0"], 3)

    def test_missing_policy_not_fabricated(self):
        self.close_alpha_fixture()
        (self.root / "data/synthetic/partner_contracts.json").unlink()
        self.import_new()
        r = self.report()
        self.assertEqual(r["coverage"]["policy_unavailable_cases"], 2)
        self.assertEqual(r["evidence_queue"], [])
        self.assertTrue(all(c["missing_evidence_count"] is None for c in r["case_queue"]))

    def test_read_only_databases(self):
        self.closed_report()
        before = self.store.db_path.read_bytes(), self.finance.read_bytes()
        self.report()
        self.assertEqual((self.store.db_path.read_bytes(), self.finance.read_bytes()), before)

    def test_missing_store_not_created(self):
        path = self.root / "absent.db"
        with self.assertRaises(ValueError):
            build_portfolio(path, self.finance, self.registry, MONTH)
        self.assertFalse(path.exists())

    def test_export_files_and_no_overwrite(self):
        r = self.closed_report()
        one = export_portfolio(self.root, r)
        two = export_portfolio(self.root, r)
        self.assertNotEqual(one,two)
        self.assertEqual({p.name for p in one.iterdir()}, {"portfolio_report.json","partner_summary.csv",
            "partner_action_queue.csv","case_priority_queue.csv","evidence_requirements.csv"})
        with (one/"partner_action_queue.csv").open(encoding="utf-8-sig",newline="") as f:
            self.assertEqual(len(list(csv.DictReader(f))), 2)

    def test_csv_formula_safety(self):
        p = self.root/"test.csv"
        write_csv(p,[{"note":"=1+1","gap":"-3.50"}],["note","gap"])
        with p.open(encoding="utf-8-sig",newline="") as f:
            row=next(csv.DictReader(f))
        self.assertEqual(row["note"], "'=1+1")
        self.assertEqual(row["gap"], "-3.50")

    def test_invoice_mismatch_is_priority_action(self):
        self.close_alpha_fixture(matched=False)
        self.import_new()
        a = self.partner(self.report(), "DSP-ALPHA")
        self.assertEqual(a["invoice_status"], "MISMATCH")
        self.assertEqual(a["priority"], "P1")
        self.assertIn("invoice correction", a["next_action"])

    def test_no_financial_data_is_null_not_zero(self):
        self.closed_report()
        report = self.report(finance=self.root/"missing.db")
        self.assertIsNone(report["totals"]["recorded_closed_revenue_usd"])
        self.assertIsNone(report["totals"]["recorded_open_ledger_net_gap_usd"])
        self.assertIsNone(report["totals"]["provisional_unregistered_net_gap_usd"])

    def test_no_source_coverage_is_null_not_zero(self):
        report = self.report()
        self.assertIsNone(report["totals"]["original_ssp_revenue_usd"])
        self.assertIsNone(report["totals"]["original_net_gap_usd"])

    def test_offsetting_net_does_not_hide_gross(self):
        self.dsp.write_bytes(self.dsp.read_bytes().replace(b"13000.00", b"20000.00"))
        self.import_new()
        r = self.report()
        a = self.partner(r, "DSP-ALPHA")
        self.assertEqual(float(a["provisional_net_gap_usd"]), 0)
        self.assertEqual(a["provisional_absolute_row_gap_usd"], "10000.00")
        self.assertEqual(a["priority"], "P1")


if __name__ == "__main__":
    unittest.main()
