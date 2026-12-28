"""Stage 10C integration tests using existing synthetic batch/ledger fixtures."""
from pathlib import Path
from threading import Thread, Event
from http.client import HTTPConnection
from urllib.parse import urlencode
import hashlib
import re
import shutil
import sqlite3
import unittest

import test_portfolio_reporting as fixtures
from orchestration.dashboard import DashboardSource, create_server
from orchestration.dashboard_investigations import render_investigations, handle_post
from orchestration.investigation_workspace import InvestigationWorkspace,Scope,AIJobs
from orchestration.portfolio_reporting import ReadOnlyStore
from agent.hybrid import HybridInvestigationAgent
MONTH="2026-11"


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        f=fixtures.ReportingTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        f.close_alpha_fixture()
        self.f=f
        self.config=f.root/"config/partners.synthetic.json"
        self.config.parent.mkdir()
        shutil.copyfile(fixtures.CONFIG,self.config)
        f.import_new()
        self.source=DashboardSource(f.root,self.config,f.store.db_path,f.finance)
        self.ws=InvestigationWorkspace(self.source)
        self.row=f.gamma_case()
        self.scope=Scope(MONTH,self.row["case_key"],self.row["version_sha256"],self.row["observation_run_id"])

    def receipt(self,attachment=None):
        return self.ws.receive(self.scope,"AdOps","PARTNER_RESPONSE","SYN-EMAIL-001","Partner claims reporting discrepancy",attachment)

    def test_current_context(self):
        row,partner,obs,_=self.ws.guard(self.scope)
        self.assertEqual(partner["partner_id"],"DSP-GAMMA")
        self.assertEqual(row["amount_usd"],"2000.00")
        self.assertTrue(obs["policy_draft"]["context"]["is_synthetic"])

    def test_get_no_new_database(self):
        self.assertEqual(self.ws.events(self.scope.case_key),[])
        self.assertFalse(self.ws.db.exists())
        page=render_investigations(self.source,MONTH,self.scope.case_key,"token",AIJobs())
        self.assertIn("Deterministic policy investigation",page)
        self.assertFalse(self.ws.db.exists())

    def test_review_transition_and_existing_audit(self):
        result=self.ws.review(self.scope,"OPEN","IN_REVIEW","AdOps","Reviewing source reports")
        self.assertEqual(result["state"],"IN_REVIEW")
        self.assertFalse(result["financial_approval_performed"])
        hist=ReadOnlyStore(self.source.store).case_history(self.scope.case_key)
        self.assertEqual(hist["actions"][-1]["notes"],"Reviewing source reports")

    def test_invalid_review_state(self):
        with self.assertRaises(ValueError):
            self.ws.review(self.scope,"OPEN","CLOSED","AdOps","Do not approve")
        with self.assertRaises(ValueError):
            self.ws.review(self.scope,"IN_REVIEW","EVIDENCE_REQUESTED","AdOps","Wrong current state")

    def test_unverified_evidence_receipt(self):
        receipt,created=self.receipt(("evidence.txt",b"unverified response"))
        self.assertTrue(created)
        item=self.ws.events(self.scope.case_key)[0]
        self.assertEqual(item["event_id"],receipt)
        self.assertEqual(item["payload"]["status"],"RECEIVED_UNVERIFIED")
        self.assertFalse(item["payload"]["financial_approval_performed"])
        self.assertEqual(self.ws.attachment(self.scope,receipt),("evidence.txt",b"unverified response"))

    def test_duplicate_receipt(self):
        a,_=self.receipt()
        b,created=self.receipt()
        self.assertEqual(a,b)
        self.assertFalse(created)
        self.assertEqual(len(self.ws.events(self.scope.case_key)),1)

    def test_attachment_invalid(self):
        for filename,data in (("../x.txt",b"x"),("x.exe",b"x"),("x.pdf",b"not pdf"),("x.txt",b"\x00binary")):
            with self.subTest(filename=filename),self.assertRaises(ValueError):
                self.receipt((filename,data))

    def test_receipt_assessment_remains_unverified(self):
        receipt,_=self.receipt()
        self.ws.assess(self.scope,receipt,"Reviewer","REVIEWED_FOR_RELEVANCE","Relevant dates; figures not verified")
        event=self.ws.events(self.scope.case_key)[-1]
        self.assertEqual(event["event_type"],"EVIDENCE_REVIEW")
        self.assertEqual(event["payload"]["status"],"UNVERIFIED")

    def test_draft_does_not_send(self):
        uid,created=self.ws.draft(self.scope)
        self.assertTrue(created)
        event=self.ws.events(self.scope.case_key)[0]
        self.assertEqual(event["payload"]["status"],"DRAFT_NOT_SENT")
        self.assertIn("USD 2000.00",event["payload"]["body"])
        self.assertIn("no proposed adjustment is approved",event["payload"]["body"])
        self.assertEqual(self.ws.draft(self.scope),(uid,False))

    def test_manual_send_requires_draft(self):
        with self.assertRaises(ValueError):
            self.ws.record_sent(self.scope,"a"*64,"AdOps","email-ref")
        uid,_=self.ws.draft(self.scope)
        self.ws.record_sent(self.scope,uid,"AdOps","external-synthetic-email")
        self.assertEqual(self.ws.events(self.scope.case_key)[-1]["payload"]["status"],"SENT_RECORDED_BY_USER")
        self.assertEqual(self.ws.current(self.scope)[0]["state"],"OPEN")

    def test_partner_case_isolation(self):
        other=next(c for c in self.source.load(MONTH)[0]["case_queue"] if c["case_key"]!=self.scope.case_key)
        other_scope=Scope(MONTH,other["case_key"],other["version_sha256"],other["observation_run_id"])
        uid,_=self.receipt(("evidence.csv",b"a,b\n1,2"))
        draft,_=self.ws.draft(self.scope)
        self.assertEqual(self.ws.events(other_scope.case_key),[])
        with self.assertRaises(ValueError): self.ws.assess(other_scope,uid,"AdOps","NEEDS_MORE_INFORMATION","note")
        with self.assertRaises(ValueError): self.ws.record_sent(other_scope,draft,"AdOps","reference")
        with self.assertRaises(ValueError): self.ws.attachment(other_scope,uid)

    def test_stale_version_and_run(self):
        for s in (Scope(MONTH,self.scope.case_key,"a"*64,self.scope.run_id),Scope(MONTH,self.scope.case_key,self.scope.version,"20261101T000000000000Z-aaaaaaaaaaaa")):
            with self.assertRaises(ValueError): self.ws.draft(s)

    def test_raw_report_changed_blocks(self):
        self.f.modify_gamma()
        with self.assertRaisesRegex(ValueError,"Source report changed"):
            self.ws.draft(self.scope)

    def test_evidence_input_changed_blocks(self):
        p=self.f.root/"data/synthetic/partner_responses.json"
        p.write_text("[]\n",encoding="utf-8")
        with self.assertRaisesRegex(ValueError,"Evidence inputs changed"):
            self.ws.draft(self.scope)

    def test_registry_changed_blocks(self):
        self.config.write_bytes(self.config.read_bytes()+b"\n")
        with self.assertRaisesRegex(ValueError,"not active"): self.ws.draft(self.scope)

    def test_unsynced_new_run_blocks(self):
        self.f.run_folder()
        with self.assertRaisesRegex(ValueError,"awaiting import"): self.ws.draft(self.scope)

    def test_live_ledger_registration_blocks(self):
        from finance.ledger import FinancialLedger
        FinancialLedger(self.f.finance).create_period(period_id="DSP-GAMMA-2026-11",partner="dsp gamma",month=MONTH,ssp_revenue="40000",dsp_revenue="36000",actor="fixture",is_synthetic=True)
        with self.assertRaises(ValueError): self.receipt()

    def test_finance_unavailable_blocks(self):
        source=DashboardSource(self.f.root,self.config,self.f.store.db_path,self.f.root/"not-found.db")
        with self.assertRaises(ValueError): InvestigationWorkspace(source).draft(self.scope)

    def test_closed_case_blocked(self):
        closed=next(c for c in self.f.store.get_cases(MONTH) if c["period_id"]=="DSP-ALPHA-2026-11")
        with self.assertRaises(ValueError):
            self.ws.draft(Scope(MONTH,closed["case_key"],closed["version_sha256"],closed["observation_run_id"]))

    def test_unchanged_version_keeps_receipt_across_runs(self):
        uid,_=self.receipt()
        self.f.import_new()
        fresh=self.f.gamma_case()
        new=Scope(MONTH,fresh["case_key"],fresh["version_sha256"],fresh["observation_run_id"])
        self.assertEqual(new.version,self.scope.version)
        self.assertEqual(self.ws.receive(new,"AdOps","PARTNER_RESPONSE","SYN-EMAIL-001","Partner claims reporting discrepancy"),(uid,False))

    def test_revised_case_receipts_historical(self):
        uid,_=self.receipt()
        self.f.modify_gamma()
        self.f.import_new()
        same=next(c for c in self.f.store.get_cases(MONTH,True) if c["case_key"]==self.scope.case_key)
        self.assertNotEqual(same["version_sha256"],self.scope.version)
        new=Scope(MONTH,same["case_key"],same["version_sha256"],same["observation_run_id"])
        self.assertEqual(self.ws.events(new.case_key)[0]["event_id"],uid)
        page=render_investigations(self.source,MONTH,new.case_key,"token",AIJobs())
        self.assertIn("Previous case-version activity",page)
        self.assertIn("No unverified evidence receipts for this case version",page)

    def test_immutable_event_table(self):
        uid,_=self.receipt()
        with sqlite3.connect(self.ws.db) as conn:
            with self.assertRaises(sqlite3.IntegrityError):
                conn.execute("DELETE FROM investigation_events WHERE event_id=?",(uid,))

    def test_finance_bytes_unchanged(self):
        before=self.f.finance.read_bytes()
        self.ws.review(self.scope,"OPEN","IN_REVIEW","AdOps","review")
        self.receipt()
        self.ws.draft(self.scope)
        self.assertEqual(before,self.f.finance.read_bytes())
        self.assertEqual(self.source.load(MONTH)[0]["totals"]["recorded_closed_revenue_usd"],"45000.00")

    def test_escaped_html(self):
        self.ws.receive(self.scope,"<script>","OTHER","test","<img src=x onerror=alert(1)>")
        page=render_investigations(self.source,MONTH,self.scope.case_key,"token",AIJobs())
        self.assertIn("&lt;img",page)
        self.assertNotIn("<img src=x",page)

    def test_missing_policy_context_allows_manual_draft_not_ai(self):
        (self.f.root/"data/synthetic/partner_responses.json").unlink()
        self.f.import_new()
        current=self.f.gamma_case()
        scope=Scope(MONTH,current["case_key"],current["version_sha256"],current["observation_run_id"])
        self.assertIsNone(self.ws.current(scope)[2]["policy_draft"])
        self.ws.draft(scope)
        self.assertIn("Detailed source reporting breakdown",self.ws.events(scope.case_key)[0]["payload"]["body"])
        with self.assertRaisesRegex(ValueError,"No validated policy context"):
            AIJobs().start(self.ws,scope)

    def test_ai_success_mock(self):
        class Mock:
            def investigate(self,context):
                result=HybridInvestigationAgent(use_ai=False).investigate(context)
                result.update(ai_status="Generated - requires human review",execution_mode="hybrid",ai_draft={"summary":"Mock validated result"},model="qwen2.5:3b")
                return result
        jobs=AIJobs(lambda:Mock())
        t=jobs.start(self.ws,self.scope)
        t.join(10)
        self.assertFalse(t.is_alive())
        event=self.ws.events(self.scope.case_key)[0]
        self.assertEqual(event["event_type"],"AI_DRAFT")
        self.assertFalse(event["payload"]["financial_approval_performed"])

    def test_ai_failure_fallback(self):
        def fail(): raise RuntimeError("Ollama offline")
        jobs=AIJobs(fail)
        jobs.start(self.ws,self.scope).join(10)
        event=self.ws.events(self.scope.case_key)[0]
        self.assertEqual(event["payload"]["mode"],"policy_fallback")
        self.assertEqual(event["payload"]["status"],"Failed")

    def test_ai_single_job_and_stale_result(self):
        entered=Event(); release=Event()
        class Mock:
            def investigate(self,context):
                entered.set()
                release.wait(5)
                return HybridInvestigationAgent(use_ai=False).investigate(context)
        jobs=AIJobs(lambda:Mock())
        t=jobs.start(self.ws,self.scope)
        try:
            self.assertTrue(entered.wait(5))
            with self.assertRaises(ValueError): jobs.start(self.ws,self.scope)
            self.f.modify_gamma()
        finally:
            release.set(); t.join(10)
        self.assertIn("Not saved",jobs.status(self.scope))
        self.assertEqual(self.ws.events(self.scope.case_key),[])


class HTTPTests(unittest.TestCase):
    def test_http_forms_attachment_and_origin(self):
        f=WorkspaceTests(); f.setUp(); self.addCleanup(f.doCleanups)
        with create_server(f.source,MONTH,0,True,True) as server:
            thread=Thread(target=server.serve_forever,daemon=True);thread.start()
            try:
                host=f"127.0.0.1:{server.server_address[1]}"
                def request(method,path,data=None,ctype=None,origin=True):
                    c=HTTPConnection(host,timeout=15)
                    headers={"Origin":"http://"+host} if origin else {}
                    if ctype: headers["Content-Type"]=ctype
                    try:
                        c.request(method,path,data,headers)
                        r=c.getresponse()
                        return r.status,dict(r.getheaders()),r.read()
                    finally:c.close()
                url="/?"+urlencode({"month":MONTH,"view":"investigation","case":f.scope.case_key})
                status,headers,body=request("GET",url)
                self.assertEqual(status,200,body)
                self.assertEqual(headers["Referrer-Policy"],"same-origin")
                token=re.search(rb'name="csrf" value="([^"]+)"',body).group(1).decode()
                fields={"csrf":token,"month":MONTH,"case":f.scope.case_key,"version":f.scope.version,"run":f.scope.run_id,"confirm":"yes"}
                def post(route,fields,origin=True):
                    return request("POST",route,urlencode(fields),"application/x-www-form-urlencoded",origin)
                self.assertEqual(post("/investigation/draft",fields,False)[0],403)
                self.assertEqual(post("/investigation/draft",{**fields,"csrf":"bad"})[0],400)
                self.assertEqual(post("/investigation/draft",fields)[0],200)
                data={**fields,"from_state":"OPEN","to_state":"IN_REVIEW","actor":"AdOps","notes":"Test review"}
                self.assertEqual(post("/investigation/review",data)[0],200)
                parts=[]
                for k,v in {**fields,"actor":"AdOps","kind":"PARTNER_RESPONSE","reference":"SYN-001","notes":"Response received"}.items():
                    parts.append(f'--B\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
                parts.append(b'--B\r\nContent-Disposition: form-data; name="report"; filename="response.txt"\r\nContent-Type: text/plain\r\n\r\nhello\r\n--B--\r\n')
                status,_,body=request("POST","/investigation/receive",b"".join(parts),"multipart/form-data; boundary=B")
                self.assertEqual(status,200,body)
                receipt=next(x for x in f.ws.events(f.scope.case_key) if x["event_type"]=="EVIDENCE_RECEIVED")
                path="/investigation/attachment?"+urlencode({"month":MONTH,"case":f.scope.case_key,"version":f.scope.version,"run":f.scope.run_id,"event":receipt["event_id"]})
                status,headers,body=request("GET",path)
                self.assertEqual(status,200)
                self.assertEqual(body,b"hello")
                self.assertIn("attachment",headers["Content-Disposition"])
                self.assertEqual(post("/investigation/assess",{**fields,"receipt_id":receipt["event_id"],"actor":"AdOps","assessment":"NEEDS_MORE_INFORMATION","notes":"Missing details"})[0],200)
                draft=next(x for x in f.ws.events(f.scope.case_key) if x["event_type"]=="REQUEST_DRAFT")
                self.assertEqual(post("/investigation/sent",{**fields,"draft_id":draft["event_id"],"actor":"AdOps","reference":"SYN-SENT-1"})[0],200)
            finally:server.shutdown();thread.join()

    def test_opt_in_required(self):
        f=WorkspaceTests(); f.setUp(); self.addCleanup(f.doCleanups)
        with create_server(f.source,MONTH,0,False,False) as server:
            t=Thread(target=server.serve_forever,daemon=True);t.start()
            try:
                c=HTTPConnection("127.0.0.1",server.server_address[1],timeout=10)
                c.request("GET","/?view=investigation")
                r=c.getresponse();self.assertEqual(r.status,404);r.read();c.close()
                c=HTTPConnection("127.0.0.1",server.server_address[1],timeout=10)
                c.request("POST","/investigation/draft","x=1")
                r=c.getresponse();self.assertEqual(r.status,405);r.read();c.close()
            finally:server.shutdown();t.join()


if __name__=="__main__": unittest.main()
