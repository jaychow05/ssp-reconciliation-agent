"""Self-contained Stage 9A tests (pytest and unittest compatible)."""
import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from orchestration.registry import PartnerRegistry, period_id, scoped_case_id, resolve_report
from orchestration.preflight import load_partner_report, preflight, export_preflight
from orchestration.demo import create_demo_reports

CONFIG = Path(__file__).resolve().parents[1] / "config" / "partners.synthetic.json"


class PartnerRegistryTests(unittest.TestCase):
    def setUp(self):
        self.temp = TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.raw = json.loads(CONFIG.read_text(encoding="utf-8"))
        self.config = self.root / "partners.json"
        self.registry = self.load()
        # Independent toy Alpha fixture, never the existing financial baseline.
        self.write("data/raw/SSP_sample_Nov2026.csv",
                   "Date,Partner,Ad Format,Impressions,Gross Revenue (USD)\n"
                   "2026-11-01,DSP Alpha,Display,1000,10.00\n")
        self.write("data/raw/DSP_sample_Nov2026.csv",
                   "report_date,buyer_name,media_type,billable_imps,spend_usd\n"
                   "2026-11-01,DSP Alpha,banner,1000,10.00\n")
        create_demo_reports(self.root)

    def write(self, path, content):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        return path

    def load(self, raw=None):
        self.config.write_text(json.dumps(self.raw if raw is None else raw), encoding="utf-8")
        return PartnerRegistry.load(self.config)

    def result(self, partner_id, registry=None):
        report = preflight(self.root, registry or self.registry, "2026-11")
        return next(row for row in report["partners"] if row["partner_id"] == partner_id)

    def test_registry_loads_three_partners(self):
        self.assertEqual(len(self.registry.partners), 3)
        self.assertEqual(self.registry.get("DSP-ALPHA").rules.invoice_type, "SSP_ISSUED")
        self.assertEqual(self.registry.get("DSP-BETA").rules.invoice_type, "SELF_BILLING")

    def test_alias_resolution(self):
        self.assertEqual(self.registry.resolve_alias("DSP", "  BETA EXCHANGE "), "DSP-BETA")
        with self.assertRaises(ValueError):
            self.registry.resolve_alias("SSP", "Beta Exchange")

    def test_duplicate_partner_id(self):
        self.raw["partners"].append(copy.deepcopy(self.raw["partners"][0]))
        with self.assertRaises(ValueError):
            self.load()

    def test_duplicate_canonical_name(self):
        self.raw["partners"][1]["canonical_partner"] = " DSP ALPHA "
        with self.assertRaises(ValueError):
            self.load()

    def test_alias_collision(self):
        self.raw["partners"][1]["sources"]["DSP"]["aliases"].append(" DSP ALPHA ")
        with self.assertRaises(ValueError):
            self.load()

    def test_incomplete_column_map(self):
        del self.raw["partners"][1]["sources"]["DSP"]["column_map"]["Billable"]
        with self.assertRaises(ValueError):
            self.load()

    def test_invalid_tolerance(self):
        for value in ["NaN", "-1", "101", True]:
            with self.subTest(value=value):
                self.raw["partners"][0]["financial_rules"]["tolerance_pct"] = value
                with self.assertRaises(ValueError):
                    self.load()

    def test_finance_approval_required(self):
        self.raw["partners"][0]["financial_rules"]["finance_approval_required"] = False
        with self.assertRaises(ValueError):
            self.load()

    def test_unsupported_currency(self):
        self.raw["partners"][0]["currency"] = "EUR"
        with self.assertRaises(ValueError):
            self.load()

    def test_real_registry_blocked(self):
        self.raw["is_synthetic"] = False
        with self.assertRaises(ValueError):
            self.load()

    def test_traversal_blocked(self):
        for path in ["../report.csv", "data/raw/../report.csv", "C:/tmp/report.csv", "data/processed/report.csv"]:
            with self.subTest(path=path), self.assertRaises(ValueError):
                resolve_report(self.root, path)

    def test_period_and_case_namespaces(self):
        self.assertEqual(period_id("DSP-ALPHA", "2026-11"), "DSP-ALPHA-2026-11")
        a = scoped_case_id("DSP-ALPHA", "2026-11", "REC-001")
        b = scoped_case_id("DSP-BETA", "2026-11", "REC-001")
        c = scoped_case_id("DSP-ALPHA", "2026-12", "REC-001")
        self.assertEqual(len({a, b, c}), 3)
        with self.assertRaises(ValueError):
            period_id("DSP-ALPHA", "2026-13")

    def test_path_reuse_for_partner_report_blocked(self):
        self.raw["partners"][1]["reports"]["2026-11"]["DSP"] = self.raw["partners"][0]["reports"]["2026-11"]["DSP"]
        with self.assertRaises(ValueError):
            self.load()

    def test_shared_ssp_isolation(self):
        beta = self.registry.get("DSP-BETA")
        gamma = self.registry.get("DSP-GAMMA")
        rows, a = load_partner_report(self.root, self.registry, beta, "2026-11", "SSP")
        other, b = load_partner_report(self.root, self.registry, gamma, "2026-11", "SSP")
        self.assertEqual(set(rows["partner"]), {"dsp beta"})
        self.assertEqual(set(other["partner"]), {"dsp gamma"})
        self.assertEqual(a["revenue_usd"], "70000.00")
        self.assertEqual(b["revenue_usd"], "40000.00")
        self.assertEqual(a["sha256"], b["sha256"])

    def test_different_dsp_columns_dates_formats(self):
        beta = self.registry.get("DSP-BETA")
        rows, meta = load_partner_report(self.root, self.registry, beta, "2026-11", "DSP")
        self.assertEqual(meta["revenue_usd"], "66500.00")
        self.assertEqual(set(rows["ad_format"]), {"Display", "Video"})
        self.assertEqual(rows.iloc[0]["date"].strftime("%Y-%m-%d"), "2026-11-01")

    def test_missing_partner_does_not_stop_other_jobs(self):
        report = preflight(self.root, self.registry, "2026-11")
        self.assertEqual((report["ready"], report["blocked"]), (2, 1))
        self.assertEqual(self.result("DSP-GAMMA")["report_checks"]["DSP"]["status"], "MISSING")

    def test_missing_report_arrives(self):
        create_demo_reports(self.root, include_gamma=True)
        report = preflight(self.root, self.registry, "2026-11")
        self.assertEqual((report["ready"], report["blocked"]), (3, 0))

    def test_wrong_partner_blocked(self):
        self.write("data/raw/DSP_sample_Nov2026.csv",
                   "report_date,buyer_name,media_type,billable_imps,spend_usd\n"
                   "2026-11-01,Beta Exchange,banner,1000,10.00\n")
        self.assertEqual(self.result("DSP-ALPHA")["report_checks"]["DSP"]["status"], "INVALID")

    def test_unknown_alias_in_shared_file_blocked(self):
        path = self.root / "data/synthetic/stage9/SSP_portfolio_2026-11.csv"
        with path.open("a", encoding="utf-8") as file:
            file.write("2026-11-03,Unknown,Display,1000,1.00\n")
        self.assertEqual(self.result("DSP-BETA")["report_checks"]["SSP"]["status"], "INVALID")

    def test_wrong_month_blocked(self):
        path = self.root / "data/raw/DSP_sample_Nov2026.csv"
        path.write_text(path.read_text().replace("2026-11-01", "2026-12-01"), encoding="utf-8")
        self.assertEqual(self.result("DSP-ALPHA")["report_checks"]["DSP"]["status"], "INVALID")

    def test_duplicate_normalized_keys_blocked(self):
        path = self.root / "data/raw/SSP_sample_Nov2026.csv"
        with path.open("a", encoding="utf-8") as file:
            file.write("2026-11-01,DSP ALPHA,banner,1000,10.00\n")
        self.assertEqual(self.result("DSP-ALPHA")["report_checks"]["SSP"]["status"], "INVALID")

    def test_duplicate_header_blocked(self):
        self.write("data/raw/DSP_sample_Nov2026.csv",
                   "report_date,buyer_name,media_type,billable_imps,spend_usd,spend_usd\n"
                   "2026-11-01,DSP Alpha,banner,1000,10,10\n")
        self.assertEqual(self.result("DSP-ALPHA")["report_checks"]["DSP"]["status"], "INVALID")

    def test_impression_overflow_blocked(self):
        path = self.root / "data/raw/DSP_sample_Nov2026.csv"
        path.write_text(path.read_text().replace("1000", str(2**63)), encoding="utf-8")
        self.assertEqual(self.result("DSP-ALPHA")["report_checks"]["DSP"]["status"], "INVALID")

    def test_disabled_and_unconfigured_period(self):
        self.raw["partners"][0]["enabled"] = False
        self.raw["partners"][1]["reports"] = {}
        registry = self.load()
        report = preflight(self.root, registry, "2026-11")
        self.assertEqual(report["disabled"], 1)
        self.assertEqual(report["no_job"], 1)

    def test_demo_refuses_changed_file(self):
        path = self.root / "data/synthetic/stage9/DSP_beta_2026-11.csv"
        path.write_text("changed", encoding="utf-8")
        with self.assertRaises(ValueError):
            create_demo_reports(self.root)
        self.assertEqual(path.read_text(), "changed")

    def test_preflight_no_financial_writes(self):
        sentinel = self.write("data/database/synthetic_finance_demo.db", "opaque financial state")
        raw = self.root / "data/raw/SSP_sample_Nov2026.csv"
        before = raw.read_bytes()
        report = preflight(self.root, self.registry, "2026-11")
        path = export_preflight(self.root, report)
        self.assertEqual(sentinel.read_text(), "opaque financial state")
        self.assertEqual(raw.read_bytes(), before)
        self.assertFalse(json.loads(path.read_text())["financial_approval_performed"])


if __name__ == "__main__":
    unittest.main()
