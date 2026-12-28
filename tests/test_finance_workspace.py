"""Stage 10D isolated synthetic ledger tests."""
import unittest
from pathlib import Path
import sys
sys.path.insert(0,str(Path(__file__).parent))
import test_portfolio_reporting as fixtures
from orchestration.dashboard import DashboardSource
from orchestration.finance_workspace import FinanceWorkspace
from orchestration.dashboard_finance import render_finance,handle_post
from finance.ledger import FinancialLedger
from orchestration.investigation_workspace import InvestigationWorkspace, Scope
from urllib.parse import urlencode

M="2026-11"; P="DSP-GAMMA"; PID=P+"-"+M
DISPLAY=b"Day,DSP,Type,Imps,Revenue\n2026-11-01,Gamma DSP,display,2000000,20000.00\n2026-11-02,Gamma DSP,video,1800000,18000.00\n"
VIDEO=b"Day,DSP,Type,Imps,Revenue\n2026-11-01,Gamma DSP,display,1800000,18000.00\n2026-11-02,Gamma DSP,video,2000000,20000.00\n"

class FinanceTests(unittest.TestCase):
    def setUp(self):
        f=fixtures.ReportingTests(); f.setUp(); self.addCleanup(f.doCleanups); self.f=f
        f.close_alpha_fixture(); f.import_new()
        # Registry identity hashes the exact file bytes. Text-mode copying
        # can translate LF into CRLF on Windows and invalidate the imported run.
        config=f.root / "config/partners.synthetic.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_bytes(fixtures.CONFIG.read_bytes())
        self.assertEqual(config.read_bytes(), fixtures.CONFIG.read_bytes())
        self.source=DashboardSource(f.root,config,f.store.db_path,f.finance)
        self.ws=FinanceWorkspace(self.source)
        self.alpha=self.ws.state("DSP-ALPHA-2026-11")
        self.p,self.queue,_=self.ws.select(M,P)
    def review(self):
        for c in self.queue:
            for state in ("IN_REVIEW","FINANCE_REVIEW_REQUESTED"):
                self.f.store.record_action(c["case_key"],c["version_sha256"],state,"adops","fixture review")
    def register(self):
        self.review()
        self.ws.register(M,P,self.p["analysis_run_id"],"operator","fixture baseline")
        return self.ws.baseline(self.ws.state(PID)[0])
    def action(self,action,actor="analyst",target="",**kw):
        return self.ws.action(M,P,self.ws.state(PID)[1],action,actor,"fixture evidence review",target,**kw)
    def proposal(self,c,proof):
        self.action("propose",target=c["case_id"],upload=("revised.csv",proof),reference="DSP claim")
        return next(a["adjustment_id"] for a in self.ws.state(PID)[0]["adjustments"] if a["case_id"]==c["case_id"])
    def test_full_closure(self):
        b=self.register()
        for c in b["cases"]:
            aid=self.proposal(c,DISPLAY if c["scope"][0][2]=="Display" else VIDEO)
            self.action("verify","verifier",aid)
            self.action("approve","finance",aid)
        self.action("close","finance")
        state,_=self.ws.state(PID)
        self.assertEqual(state["closure"]["final_revenue_cents"],4000000)
        self.assertEqual(self.alpha,self.ws.state("DSP-ALPHA-2026-11"))
        self.assertIn("Immutable historical closure",render_finance(self.source,M,P,"token"))
    def test_registration_requires_review(self):
        with self.assertRaises(ValueError): self.ws.register(M,P,self.p["analysis_run_id"],"actor","notes")
        self.assertIsNone(self.ws.state(PID)[0]["period"])
    def test_no_case_registration_blocked(self):
        p,_,_=self.ws.select(M,"DSP-BETA")
        with self.assertRaises(ValueError): self.ws.register(M,"DSP-BETA",p["analysis_run_id"],"actor","notes")
    def test_stale_registration(self):
        self.review()
        with self.assertRaises(ValueError): self.ws.register(M,P,"stale","actor","notes")
    def test_duplicate_registration(self):
        self.register()
        with self.assertRaises(ValueError): self.ws.register(M,P,self.p["analysis_run_id"],"actor","notes")
    def test_approval_before_verification(self):
        b=self.register(); a=self.proposal(b["cases"][0],DISPLAY)
        with self.assertRaises(ValueError): self.action("approve","finance",a)
    def test_closure_pending(self):
        self.register()
        with self.assertRaises(ValueError): self.action("close","finance")
    def test_wrong_scope(self):
        b=self.register(); c=next(c for c in b["cases"] if c["scope"][0][2]=="Display")
        a=self.proposal(c,VIDEO)
        with self.assertRaises(ValueError): self.action("verify","verifier",a)
    def test_separation(self):
        b=self.register(); c=next(c for c in b["cases"] if c["scope"][0][2]=="Display")
        a=self.proposal(c,DISPLAY)
        with self.assertRaises(ValueError): self.action("verify","ANALYST",a)
        self.action("verify","verifier",a)
        with self.assertRaises(ValueError): self.action("approve","VERIFIER",a)
    def test_tamper_original(self):
        b=self.register(); self.f.modify_gamma()
        with self.assertRaises(ValueError): self.action("close","finance")
    def test_receipt_bridge(self):
        c=next(c for c in self.queue if c["ad_formats"]=="Display")
        scope=Scope(M,c["case_key"],c["version_sha256"],c["observation_run_id"])
        InvestigationWorkspace(self.source).receive(scope,"adops","REVISED_REPORT","DSP ticket","revised",("revised.csv",DISPLAY))
        b=self.register(); case=next(x for x in b["cases"] if x["case_key"]==c["case_key"])
        receipt=self.ws.receipts(case)[0]
        self.action("propose",target=case["case_id"],receipt=receipt["event_id"])
        a=self.ws.state(PID)[0]["adjustments"][0]
        self.action("verify","verifier",a["adjustment_id"])
        self.assertEqual(self.ws.state(PID)[0]["adjustments"][0]["status"],"VERIFIED")
    def test_render_read_only(self):
        html=render_finance(self.source,M,"DSP-ALPHA","token")
        self.assertIn("$45,000.00",html)
        self.assertNotIn("/finance/close",html)
        self.assertEqual(self.alpha,self.ws.state("DSP-ALPHA-2026-11"))
    def test_csrf(self):
        with self.assertRaises(ValueError): handle_post(self.source,"/finance/register","token","application/x-www-form-urlencoded",urlencode({"csrf":"bad"}).encode())
    def test_stale_form(self):
        b=self.register(); old=self.ws.state(PID)[1]; self.proposal(b["cases"][0],DISPLAY)
        with self.assertRaises(ValueError): self.ws.action(M,P,old,"close","finance","notes")
    def test_partial_correction(self):
        b=self.register(); c=next(c for c in b["cases"] if c["scope"][0][2]=="Display")
        a=self.proposal(c,DISPLAY.replace(b"20000.00",b"19000.00"))
        with self.assertRaises(ValueError): self.action("verify","verifier",a)
    def test_tamper_proof_after_verification(self):
        b=self.register(); c=next(c for c in b["cases"] if c["scope"][0][2]=="Display")
        a=self.proposal(c,DISPLAY); self.action("verify","verifier",a)
        row=self.ws.state(PID)[0]["adjustments"][0]
        (self.ws.folder/"proofs"/row["evidence_ref"]/"report.csv").write_bytes(VIDEO)
        with self.assertRaises(ValueError): self.action("approve","finance",a)
    def test_duplicate_proposal(self):
        b=self.register(); c=b["cases"][0]; self.proposal(c,DISPLAY)
        with self.assertRaises(ValueError): self.proposal(c,DISPLAY)
    def test_reject_preserves_gap(self):
        b=self.register(); a=self.proposal(b["cases"][0],DISPLAY)
        self.action("reject","finance",a)
        self.assertEqual(self.ws.state(PID)[0]["adjustments"][0]["status"],"REJECTED")
        with self.assertRaises(ValueError): self.action("close","finance")
    def test_closed_alpha_action_blocked(self):
        with self.assertRaises(ValueError):
            self.ws.action(M,"DSP-ALPHA",self.alpha[1],"close","finance","no changes")
        self.assertEqual(self.alpha,self.ws.state("DSP-ALPHA-2026-11"))
    def test_http_opt_in_and_origin(self):
        from orchestration.dashboard import create_server
        from http.client import HTTPConnection
        from threading import Thread
        import re
        self.review()
        for enabled in (False,True):
            with create_server(self.source,M,0,enable_finance=enabled) as server:
                thread=Thread(target=server.serve_forever,daemon=True); thread.start()
                try:
                    port=server.server_address[1]
                    conn=HTTPConnection("127.0.0.1",port,timeout=5)
                    conn.request("GET","/?month="+M+"&view=finance&partner="+P)
                    response=conn.getresponse(); body=response.read().decode()
                    self.assertEqual(response.status,200 if enabled else 404)
                    if enabled:
                        token=re.search(r'name="csrf" value="([^"]+)"',body).group(1)
                        data=urlencode(dict(csrf=token,month=M,partner=P,version=self.p["analysis_run_id"],target="",actor="analyst",notes="test",confirm="yes"))
                        for origin,status in (("https://example.com",403),(f"http://127.0.0.1:{port}",200)):
                            conn.request("POST","/finance/register",data,{"Content-Type":"application/x-www-form-urlencoded","Origin":origin})
                            response=conn.getresponse(); response.read()
                            self.assertEqual(response.status,status)
                    conn.close()
                finally:
                    server.shutdown(); thread.join()
        self.assertIsNotNone(self.ws.state(PID)[0]["period"])
