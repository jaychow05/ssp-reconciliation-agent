"""Stage 9E integration tests against Stage 9B/C/D APIs."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from finance.ledger import FinancialLedger
from finance.database import connect
from finance.closure import CLOSURE_SCHEMA, canonical_bytes
from finance.billing import BILLING_SCHEMA
from orchestration.batch import run_batch
from orchestration.demo import create_demo_reports
from orchestration.registry import PartnerRegistry
from orchestration.storage import PortfolioStore, read_published_run
from orchestration.incremental import run_incremental, preview_incremental, month_lock, run_parent
from orchestration import batch, incremental

CONFIG = Path(__file__).resolve().parents[1] / "config/partners.synthetic.json"
MONTH = "2026-11"

class IncrementalTests(unittest.TestCase):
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

    def execute(self, **kwargs):
        return run_incremental(self.root, self.registry, MONTH, self.finance, **kwargs)

    def partner(self, summary, pid):
        return next(r for r in summary["partners"] if r["partner_id"] == pid)

    def test_first_run_full(self):
        summary, folder = self.execute()
        self.assertEqual(summary["incremental"]["execution_counts"]["RECOMPUTED"], 3)
        self.assertEqual(summary["incremental"]["total_calculation_attempts"], 3)
        self.assertEqual(summary["original_net_gap_usd"], "14500.00")
        read_published_run(folder)

    def test_legacy_run_not_reused_without_fingerprint(self):
        self.run_folder()
        summary, _ = self.execute()
        self.assertEqual(summary["incremental"]["execution_counts"]["RECOMPUTED"], 3)
        self.assertTrue(all(r["processing_reason"] == "UNVERSIONED_OR_CHANGED_ENGINE" for r in summary["partners"]))

    def test_unchanged_run_skips_calculation(self):
        first, folder = self.execute()
        with patch.object(batch, "reconcile_partner", side_effect=AssertionError("must not calculate")):
            second, again = self.execute()
        self.assertNotEqual(folder, again)
        self.assertEqual(second["incremental"]["execution_counts"]["REUSED"], 3)
        self.assertEqual(second["incremental"]["total_calculation_attempts"], 0)
        self.assertEqual(second["original_net_gap_usd"], first["original_net_gap_usd"])

    def test_partner_revision_recomputes_only_affected_partner(self):
        self.execute()
        self.modify_gamma()
        s, _ = self.execute()
        self.assertEqual(s["incremental"]["execution_counts"]["REUSED"], 2)
        self.assertEqual(s["incremental"]["execution_counts"]["RECOMPUTED"], 1)
        self.assertEqual(self.partner(s,"DSP-GAMMA")["processing_reason"], "REPORT_VERSION_CHANGED")
        self.assertEqual(s["original_net_gap_usd"], "16500.00")

    def test_missing_report_blocks_then_recovers(self):
        self.execute()
        p = self.root/"data/synthetic/stage9/DSP_gamma_2026-11.csv"
        original = p.read_bytes()
        p.unlink()
        s, _ = self.execute()
        self.assertEqual(self.partner(s,"DSP-GAMMA")["status"], "BLOCKED")
        self.assertEqual(s["incremental"]["execution_counts"]["REUSED"], 2)
        p.write_bytes(original)
        s, _ = self.execute()
        self.assertEqual(self.partner(s,"DSP-GAMMA")["processing_reason"], "RECOVERY_FROM_BLOCKED")
        self.assertEqual(s["incremental"]["execution_counts"]["REUSED"], 2)

    def test_failed_partner_retried_next_run(self):
        self.execute()
        self.modify_gamma()
        original = batch.reconcile_partner
        def fail(partner, *args, **kwargs):
            if partner.partner_id == "DSP-GAMMA":
                raise ValueError("simulated deterministic failure")
            return original(partner,*args,**kwargs)
        with patch.object(batch, "reconcile_partner", side_effect=fail):
            s, folder = self.execute()
        self.assertEqual(self.partner(s,"DSP-GAMMA")["status"], "FAILED")
        self.assertEqual(self.partner(s,"DSP-GAMMA")["attempt_count"], 1)
        self.assertFalse((folder/"DSP-GAMMA").exists())
        s, _ = self.execute()
        self.assertEqual(self.partner(s,"DSP-GAMMA")["processing_reason"], "RECOVERY_FROM_FAILED")
        self.assertEqual(s["incremental"]["execution_counts"]["REUSED"], 2)

    def test_transient_io_retry(self):
        self.execute()
        self.modify_gamma()
        original = batch.reconcile_partner
        count = 0
        def transient(partner,*args,**kwargs):
            nonlocal count
            if partner.partner_id == "DSP-GAMMA":
                count += 1
                if count == 1:
                    target = args[3]
                    target.mkdir()
                    (target/"partial").write_text("partial")
                    raise OSError("transient fixture")
            return original(partner,*args,**kwargs)
        with patch.object(batch,"reconcile_partner",side_effect=transient):
            s, folder = self.execute()
        g = self.partner(s,"DSP-GAMMA")
        self.assertEqual(g["attempt_count"],2)
        self.assertEqual(g["status"],"COMPLETED")
        self.assertFalse((folder/"DSP-GAMMA/partial").exists())

    def test_retry_limit(self):
        self.execute()
        with patch.object(batch,"reconcile_partner",side_effect=OSError("persistent fixture")):
            s, _ = self.execute(force_partners=["DSP-GAMMA"],max_attempts=3)
        self.assertEqual(self.partner(s,"DSP-GAMMA")["attempt_count"],3)
        self.assertEqual(self.partner(s,"DSP-GAMMA")["status"],"FAILED")

    def test_force_one_partner(self):
        self.execute()
        s,_=self.execute(force_partners=["DSP-BETA"])
        self.assertEqual(s["incremental"]["execution_counts"]["REUSED"],2)
        self.assertEqual(self.partner(s,"DSP-BETA")["processing_reason"],"FORCED_REFRESH")

    def test_full_override(self):
        self.execute()
        s,_=self.execute(full=True)
        self.assertEqual(s["incremental"]["execution_counts"]["RECOMPUTED"],3)

    def test_invalid_force_rejected(self):
        with self.assertRaises(ValueError):
            self.execute(force_partners=["UNKNOWN"])

    def test_configuration_change_invalidates_cache(self):
        self.execute()
        raw=json.loads(CONFIG.read_text())
        raw["partners"][1]["financial_rules"]["tolerance_pct"]="4"
        registry=PartnerRegistry.load(self.write("custom.json",json.dumps(raw)))
        s,_=run_incremental(self.root,registry,MONTH,self.finance)
        self.assertEqual(s["incremental"]["execution_counts"]["RECOMPUTED"],3)
        self.assertEqual(self.partner(s,"DSP-BETA")["analysis_case_count"],2)

    def test_engine_fingerprint_change_invalidates_cache(self):
        self.execute()
        with patch.object(incremental,"engine_fingerprint",return_value="a"*64):
            s,_=self.execute()
        self.assertEqual(s["incremental"]["execution_counts"]["RECOMPUTED"],3)

    def test_evidence_change_invalidates_cache(self):
        self.execute()
        p=self.root/"data/synthetic/partner_contracts.json"
        p.write_bytes(p.read_bytes()+b"\n")
        s,_=self.execute()
        self.assertEqual(s["incremental"]["execution_counts"]["RECOMPUTED"],3)

    def test_financial_state_change_invalidates_partner(self):
        self.execute()
        FinancialLedger(self.finance).create_period("DSP-GAMMA-2026-11","dsp gamma",MONTH,"40000","36000","fixture",True)
        s,_=self.execute()
        g=self.partner(s,"DSP-GAMMA")
        self.assertEqual(g["processing_reason"],"FINANCIAL_STATE_CHANGED")
        self.assertEqual(g["review_candidate_count"],0)
        self.assertEqual(s["incremental"]["execution_counts"]["REUSED"],2)

    def test_closed_alpha_reuse_preserves_finance(self):
        self.close_alpha_fixture()
        before=self.finance.read_bytes()
        self.execute()
        s,_=self.execute()
        a=self.partner(s,"DSP-ALPHA")
        self.assertEqual(a["processing_mode"],"REUSED")
        self.assertEqual(a["review_candidate_count"],0)
        self.assertEqual(a["finance"]["final_reconciled_revenue_usd"],"45000.00")
        self.assertEqual(self.finance.read_bytes(),before)

    def test_changed_closed_report_not_reused(self):
        self.close_alpha_fixture()
        self.execute()
        self.dsp.write_bytes(self.dsp.read_bytes()+b"\n")
        s,_=self.execute()
        a=self.partner(s,"DSP-ALPHA")
        self.assertEqual(a["review_state"],"CLOSED_BASELINE_CHANGED")
        self.assertEqual(a["processing_mode"],"RECOMPUTED")
        self.assertEqual(a["review_candidate_count"],0)
        self.assertEqual(s["recorded_closed_revenue_usd"],"45000.00")

    def test_corrupt_cache_falls_back_full(self):
        _, folder=self.execute()
        (folder/"DSP-BETA/reconciliation_daily.csv").write_text("corrupted")
        s,_=self.execute()
        self.assertTrue(s["incremental"]["cache_status"].startswith("CACHE_REJECTED"))
        self.assertEqual(s["incremental"]["execution_counts"]["RECOMPUTED"],3)

    def test_corruption_during_copy_falls_back_partner(self):
        self.execute()
        original=incremental.copy_verified_partner
        def fail(source,destination,pid,manifest):
            if pid=="DSP-BETA":
                destination.mkdir()
                raise ValueError("changed artifact")
            return original(source,destination,pid,manifest)
        with patch.object(incremental,"copy_verified_partner",side_effect=fail):
            s,_=self.execute()
        self.assertEqual(self.partner(s,"DSP-BETA")["processing_reason"],"CACHE_COPY_REJECTED")
        self.assertEqual(s["incremental"]["execution_counts"]["REUSED"],2)

    def test_mixed_reuse_runs_import_into_store(self):
        self.close_alpha_fixture()
        _, a=self.execute()
        self.store.import_run(a)
        c=self.gamma_case()
        self.store.record_action(c["case_key"],c["version_sha256"],"IN_REVIEW","adops","fixture")
        _, b=self.execute(force_partners=["DSP-BETA"])
        self.store.import_run(b)
        self.assertEqual(self.store.status(MONTH)["counts"]["case_versions"],4)
        actual=next(x for x in self.store.get_cases(MONTH) if x["case_key"]==c["case_key"])
        self.assertEqual(actual["state"],"IN_REVIEW")

    def test_preview_does_not_publish(self):
        self.execute()
        parent=run_parent(self.root,MONTH)
        before=set(parent.iterdir())
        plan=preview_incremental(self.root,self.registry,MONTH,self.finance)
        self.assertEqual(set(parent.iterdir()),before)
        self.assertTrue(all(p["action"]=="REUSE" for p in plan["plan"].values()))

    def test_month_lock_prevents_concurrent_execution(self):
        parent=run_parent(self.root,MONTH)
        with month_lock(parent):
            with self.assertRaises(ValueError):
                self.execute()
        s,_=self.execute()
        self.assertEqual(s["job_counts"]["COMPLETED"],3)

    def test_unpublished_partial_ignored(self):
        parent=run_parent(self.root,MONTH)
        parent.mkdir(parents=True)
        (parent/".building-incremental-crashed").mkdir()
        s,_=self.execute()
        self.assertEqual(s["incremental"]["cache_status"],"NO_PRIOR_RUN")
        self.assertTrue((parent/".building-incremental-crashed").exists())

    def test_shared_ssp_revision_recomputes_affected_partners(self):
        self.execute()
        p=self.root/"data/synthetic/stage9/SSP_portfolio_2026-11.csv"
        p.write_bytes(p.read_bytes()+b"\n")
        s,_=self.execute()
        self.assertEqual(s["incremental"]["execution_counts"]["RECOMPUTED"],2)
        self.assertEqual(self.partner(s,"DSP-ALPHA")["processing_mode"],"REUSED")
        self.assertEqual(self.partner(s,"DSP-BETA")["processing_reason"],"REPORT_VERSION_CHANGED")
        self.assertEqual(self.partner(s,"DSP-GAMMA")["processing_reason"],"REPORT_VERSION_CHANGED")

    def test_missing_evidence_rechecks_and_recovers(self):
        self.execute()
        p=self.root/"data/synthetic/partner_contracts.json"
        original=p.read_bytes()
        p.unlink()
        s,_=self.execute()
        self.assertEqual(self.partner(s,"DSP-GAMMA")["investigation_status"],"EVIDENCE_UNAVAILABLE")
        s,_=self.execute()
        self.assertEqual(s["incremental"]["execution_counts"]["REUSED"],0)
        p.write_bytes(original)
        s,_=self.execute()
        self.assertEqual(self.partner(s,"DSP-GAMMA")["investigation_status"],"POLICY_DRAFTED")

    def test_unavailable_finance_not_reused(self):
        missing=self.root/"nonexistent.db"
        s,_=run_incremental(self.root,self.registry,MONTH,missing)
        s,_=run_incremental(self.root,self.registry,MONTH,missing)
        self.assertFalse(missing.exists())
        self.assertEqual(s["incremental"]["execution_counts"]["REUSED"],0)
        self.assertEqual(s["review_candidate_count"],0)

    def test_compatible_with_reporting_stage9d(self):
        from orchestration.portfolio_reporting import build_portfolio
        self.close_alpha_fixture()
        _,a=self.execute()
        self.store.import_run(a)
        _,b=self.execute()
        self.store.import_run(b)
        report=build_portfolio(self.store.db_path,self.finance,self.registry,MONTH)
        self.assertEqual(report["totals"]["recorded_closed_revenue_usd"],"45000.00")
        self.assertEqual(report["totals"]["provisional_unregistered_net_gap_usd"],"7500.00")
        self.assertEqual(report["coverage"]["active_case_count"],2)

    def test_reuse_copies_immutable_bytes(self):
        _, first=self.execute()
        _, second=self.execute()
        p=first/"DSP-GAMMA/investigation_cases.csv"
        q=second/"DSP-GAMMA/investigation_cases.csv"
        self.assertEqual(p.read_bytes(),q.read_bytes())
        original=p.read_bytes()
        q.write_bytes(original+b"\n")
        self.assertEqual(p.read_bytes(),original)


if __name__ == "__main__":
    unittest.main()
