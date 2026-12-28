"""Stage 10A: exercise the actual read-only reporting and local HTTP boundary."""
from contextlib import contextmanager
from hashlib import sha256
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
import unittest
import shutil
from unittest.mock import patch

import test_portfolio_reporting as fixtures
from orchestration.dashboard import DashboardSource, create_server, render_dashboard, parse_query, usd, h
from orchestration.portfolio_reporting import ReadOnlyStore

MONTH = "2026-11"


class DashboardTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        f = fixtures.ReportingTests()
        f.setUp()
        cls.addClassCleanup(f.doCleanups)
        f.close_alpha_fixture()
        f.import_new()
        case = f.gamma_case()
        f.store.record_action(case["case_key"],case["version_sha256"],"IN_REVIEW","reviewer","Checking source totals")
        cls.f = f
        cls.source = DashboardSource(f.root, fixtures.CONFIG, f.store.db_path, f.finance)

    def render(self, view="overview", partner="", priority="", case=""):
        return render_dashboard(self.source, MONTH, view, partner, priority, case)

    def test_portfolio_totals(self):
        page=self.render()
        for value in ("$160,000.00","$145,500.00","$14,500.00","$45,000.00","$7,500.00"):
            self.assertIn(value,page)

    def test_case_count(self):
        self.assertEqual(len(self.source.load(MONTH)[0]["case_queue"]),2)
        page=self.render("cases")
        self.assertIn("DSP-GAMMA-2026-11:REC-001",page)
        self.assertIn("DSP-GAMMA-2026-11:REC-002",page)
        self.assertNotIn("DSP-ALPHA-2026-11:REC",page)

    def test_existing_review_state_visible(self):
        case = next(c for c in self.source.load(MONTH)[0]["case_queue"] if c["state"]=="IN_REVIEW")
        self.assertIn("Checking source totals",self.render("cases",case=case["case_key"]))
        self.assertIn("In Review",self.render("cases"))
    
    def test_financial_separation(self):
        page=self.render("partners")
        for value in ("$5,000.00","$2,000.00","$45,000.00","Provisional gap","Ledger residual","Closed revenue","Matched","Reconciled"):
            self.assertIn(value,page)

    def test_filter_keeps_portfolio_totals(self):
        page=self.render(partner="DSP-GAMMA")
        self.assertIn("$160,000.00",page)
        self.assertIn("$40,000.00",page)
        self.assertNotIn("$70,000.00",page)

    def test_priority_filter(self):
        page=self.render("partners",priority="P2")
        self.assertIn("$70,000.00",page)
        self.assertNotIn("$40,000.00",page)

    def test_empty_filtered_result(self):
        self.assertIn("No records in this selection",self.render("cases",partner="DSP-BETA"))

    def test_evidence_detail(self):
        page=self.render("evidence")
        self.assertIn("Evidence requirements",page)
        self.assertIn("not verified evidence or sent emails",page)

    def test_case_history(self):
        case=self.source.load(MONTH)[0]["case_queue"][0]
        page=self.render("cases",case=case["case_key"])
        self.assertIn(case["version_sha256"],page)
        self.assertIn("Case observation history",page)

    def test_case_outside_selection(self):
        case=self.source.load(MONTH)[0]["case_queue"][0]
        self.assertIn("not in the current active selection",self.render("cases",partner="DSP-BETA",case=case["case_key"]))

    def test_history(self):
        report,history,unsynced=self.source.load(MONTH)
        self.assertFalse(unsynced)
        self.assertIn(history[0]["run_id"],self.render("history"))

    def test_unsynced_warning(self):
        folder=self.f.run_folder()
        self.addCleanup(shutil.rmtree,folder)
        self.assertIn(folder.name,self.source.load(MONTH)[2])
        self.assertIn("Dashboard may be stale",self.render())
        self.assertIn(folder.name,self.render("history"))

    def test_missing_finance_unknown_not_zero(self):
        source=DashboardSource(self.f.root,fixtures.CONFIG,self.f.store.db_path,self.f.root/"not-found.db")
        page=render_dashboard(source,MONTH)
        self.assertIn("Review required",page)
        self.assertIn("Unknown",page)
        self.assertNotIn("$45,000.00",page)

    def test_absent_month(self):
        page=render_dashboard(self.source,"2026-12")
        self.assertIn("No configured or imported periods",page)

    def test_readonly_database_bytes(self):
        paths=(self.f.finance,self.f.store.db_path)
        before=[sha256(p.read_bytes()).hexdigest() for p in paths]
        for view in ("overview","partners","cases","evidence","history"):
            self.render(view)
        self.assertEqual(before,[sha256(p.read_bytes()).hexdigest() for p in paths])
        with self.assertRaises(ValueError):
            ReadOnlyStore(self.f.store.db_path).connection(write=True)

    def test_money_and_html(self):
        self.assertEqual(usd(None),"Unknown")
        self.assertEqual(usd("-25.01"),"−$25.01")
        self.assertEqual(usd("0"),"$0.00")
        self.assertEqual(h('<script>"'),"&lt;script&gt;&quot;")

    def test_untrusted_case_notes_escaped(self):
        # Inject a display-only fixture; don't write to the shared ledger/store.
        c=self.source.load(MONTH)[0]["case_queue"][0]
        hist=ReadOnlyStore(self.f.store.db_path).case_history(c["case_key"])
        hist["actions"].append({"created_at":"now","actor":"<script>","from_state":"OPEN","to_state":"IN_REVIEW","notes":"<img src=x onerror=alert(1)>"})
        with patch.object(ReadOnlyStore,"case_history",return_value=hist):
            page=self.render("cases",case=c["case_key"])
        self.assertIn("&lt;img",page)
        self.assertNotIn("<img src=x",page)

    def test_query_validation(self):
        for query in ("month=../x","month=2026-13","view=unknown","view=cases&case=abc","priority=P9","view=overview&view=cases","extra=x","bad"):
            with self.subTest(query=query),self.assertRaises(ValueError):
                parse_query(query,MONTH)
        self.assertEqual(parse_query("view=partners&priority=P1",MONTH),(MONTH,"partners","","P1",""))


class HTTPTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        f=fixtures.ReportingTests()
        f.setUp()
        cls.addClassCleanup(f.doCleanups)
        f.close_alpha_fixture()
        f.import_new()
        cls.source=DashboardSource(f.root,fixtures.CONFIG,f.store.db_path,f.finance)

    @contextmanager
    def server(self,source=None):
        with create_server(source or self.source,MONTH,0) as server:
            thread=Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                yield server
            finally:
                server.shutdown()
                thread.join(timeout=5)

    def request(self,server,path="/",method="GET",headers=None):
        conn=HTTPConnection("127.0.0.1",server.server_address[1],timeout=10)
        try:
            conn.request(method,path,headers=headers or {})
            r=conn.getresponse()
            return r.status,dict(r.getheaders()),r.read().decode()
        finally:
            conn.close()

    def test_local_http_overview_and_security_headers(self):
        with self.server() as server:
            self.assertEqual(server.server_address[0],"127.0.0.1")
            status,headers,body=self.request(server)
        self.assertEqual(status,200)
        self.assertEqual(headers["Cache-Control"],"no-store")
        self.assertIn("frame-ancestors 'none'",headers["Content-Security-Policy"])
        self.assertIn("$45,000.00",body)

    def test_stylesheet(self):
        with self.server() as server:
            status,headers,body=self.request(server,"/dashboard.css")
        self.assertEqual(status,200)
        self.assertIn("text/css",headers["Content-Type"])
        self.assertIn("@media",body)

    def test_write_methods_rejected(self):
        with self.server() as server:
            for method in ("POST","PUT","PATCH","DELETE"):
                self.assertEqual(self.request(server,method=method)[0],405)

    def test_host_and_external_site_rejected(self):
        with self.server() as server:
            self.assertEqual(self.request(server,headers={"Host":"evil.example"})[0],403)
            self.assertEqual(self.request(server,headers={"Sec-Fetch-Site":"cross-site"})[0],403)

    def test_unknown_path_rejected(self):
        with self.server() as server:
            self.assertEqual(self.request(server,"/data/database/portfolio_store.db")[0],404)
            self.assertEqual(self.request(server,"/?month=bad")[0],400)

    def test_missing_database_no_creation(self):
        missing=self.source.root/"not-created.db"
        source=DashboardSource(self.source.root,self.source.config,missing,self.source.finance)
        with self.server(source) as server:
            status,_,body=self.request(server)
        self.assertEqual(status,503)
        self.assertIn("Dashboard data unavailable",body)
        self.assertNotIn(str(missing),body)
        self.assertFalse(missing.exists())

    def test_http_filter_and_navigation(self):
        with self.server() as server:
            for view in ("overview","partners","cases","evidence","history"):
                status,_,body=self.request(server,"/?month=2026-11&view="+view+"&partner=DSP-GAMMA")
                self.assertEqual(status,200)
                self.assertIn("<h1>",body)


if __name__=="__main__":
    unittest.main()
