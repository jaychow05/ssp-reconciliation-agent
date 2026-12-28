"""Stage 10E final MVP: isolated UI/service and end-to-end synthetic billing."""
import json
import unittest
from urllib.parse import urlencode
from pathlib import Path
from hashlib import sha256
from finance.database import connect
from finance.ledger import FinancialLedger
from finance.closure import CLOSURE_SCHEMA, canonical_bytes
from orchestration.billing_workspace import BillingWorkspace
from orchestration.dashboard_billing import render_billing, handle_post, month_end_csv
from orchestration.dashboard import DashboardSource
import test_finance_workspace as ft

M,P,PID=ft.M,ft.P,ft.PID

class BillingTests(unittest.TestCase):
    def setUp(self):
        case=ft.FinanceTests(); case.setUp(); self.addCleanup(case.doCleanups)
        self.f=case; self.source=case.source; self.ws=BillingWorkspace(self.source)
    def close_gamma(self):
        b=self.f.register()
        for c in b["cases"]:
            aid=self.f.proposal(c,ft.DISPLAY if c["scope"][0][2]=="Display" else ft.VIDEO)
            self.f.action("verify","verifier",aid)
            self.f.action("approve","finance",aid)
        self.f.action("close","finance")
        return b
    def call(self,action,fields=None,upload=None,partner=P,version=None):
        return self.ws.action(M,partner,version or self.ws.state(partner+"-"+M)[3],action,"billing reviewer",fields or {},upload)
    def terms(self,b,kind="SELF_BILLING"):
        return self.call("terms",{"invoice_type":kind,"contract_ref":b["contract_ref"],"notes":"Synthetic contract reviewed"})
    def invoice(self,amount="40000.00",kind="SELF_BILLING",ref="GAMMA-TEST"):
        return {"invoice_reference":ref,"invoice_type":kind,"issuer":"dsp gamma" if kind=="SELF_BILLING" else "SSP",
                "recipient":"SSP" if kind=="SELF_BILLING" else "dsp gamma","net_media_revenue_usd":amount}
    def test_full_mvp(self):
        b=self.close_gamma(); self.terms(b)
        original=self.f.ws.state(PID)
        alpha=self.ws.state("DSP-ALPHA-"+M)
        bad=self.call("invoice",self.invoice("39000.00"))
        self.assertEqual(bad["status"],"MISMATCH")
        self.assertEqual(bad["invoice_discrepancy_usd"],"-1000.00")
        good=self.call("invoice",self.invoice(ref="GAMMA-CORRECTED"))
        self.assertEqual(good["status"],"MATCHED")
        self.assertEqual(self.ws.service.get_summary(PID)["billing_status"],"RECONCILED")
        self.assertEqual(self.f.ws.state(PID),original)
        self.assertEqual(self.ws.state("DSP-ALPHA-"+M),alpha)
        self.assertIn("Billing reconciled",render_billing(self.source,M,P,"token"))
        report=self.source.load(M)[0]
        self.assertEqual(next(p for p in report["partners"] if p["partner_id"]==P)["billing_status"],"RECONCILED")
    def test_unclosed_blocked(self):
        with self.assertRaises(ValueError): self.call("invoice",self.invoice())
        self.assertIn("Billing blocked",render_billing(self.source,M,P,"token"))
    def test_terms_required(self):
        self.close_gamma()
        with self.assertRaises(ValueError): self.call("invoice",self.invoice())
        self.assertIn("Confirm billing terms",render_billing(self.source,M,P,"token"))
    def test_wrong_contract_blocked(self):
        self.close_gamma()
        with self.assertRaises(ValueError): self.call("terms",{"invoice_type":"SELF_BILLING","contract_ref":"other","notes":"test"})
    def test_terms_immutable(self):
        b=self.close_gamma(); self.terms(b)
        with self.assertRaises(ValueError): self.terms(b,"SSP_ISSUED")
        self.assertEqual(self.ws.terms(PID)["invoice_type"],"SELF_BILLING")
    def test_ssp_issued(self):
        b=self.close_gamma(); self.terms(b,"SSP_ISSUED")
        self.assertEqual(self.call("invoice",self.invoice(kind="SSP_ISSUED"))["status"],"MATCHED")
    def test_wrong_invoice_type(self):
        b=self.close_gamma(); self.terms(b)
        self.assertEqual(self.call("invoice",self.invoice(kind="SSP_ISSUED"))["status"],"MISMATCH")
    def test_wrong_issuer(self):
        b=self.close_gamma(); self.terms(b)
        invoice=self.invoice(); invoice["issuer"]="Other"
        self.assertEqual(self.call("invoice",invoice)["status"],"MISMATCH")
    def test_json_upload(self):
        b=self.close_gamma(); self.terms(b)
        invoice={**self.invoice(),"is_synthetic":True,"period_id":PID,"partner":"dsp gamma","month":M,"currency":"USD"}
        self.assertEqual(self.call("upload",upload=("invoice.json",json.dumps(invoice).encode()))["status"],"MATCHED")
    def test_cross_partner_upload_blocked(self):
        b=self.close_gamma(); self.terms(b)
        invoice={**self.invoice(),"is_synthetic":True,"period_id":PID,"partner":"dsp beta","month":M,"currency":"USD"}
        with self.assertRaises(ValueError): self.call("upload",upload=("invoice.json",json.dumps(invoice).encode()))
        self.assertFalse(self.ws.service.get_audit_log(PID))
    def test_nonsynthetic_invoice_blocked(self):
        b=self.close_gamma(); self.terms(b)
        invoice={**self.invoice(),"is_synthetic":False,"period_id":PID,"partner":"dsp gamma","month":M,"currency":"USD"}
        with self.assertRaises(ValueError): self.call("upload",upload=("invoice.json",json.dumps(invoice).encode()))
    def test_duplicate_json_keys_blocked(self):
        b=self.close_gamma(); self.terms(b)
        with self.assertRaises(ValueError): self.call("upload",upload=("invoice.json",b'{"is_synthetic":true,"is_synthetic":true}'))
    def test_duplicate_match_blocked(self):
        b=self.close_gamma(); self.terms(b); self.call("invoice",self.invoice())
        original=self.ws.state(PID)
        with self.assertRaises(ValueError): self.call("invoice",self.invoice())
        self.assertEqual(original,self.ws.state(PID))
    def test_stale_form(self):
        b=self.close_gamma(); version=self.ws.state(PID)[3]; self.terms(b)
        with self.assertRaises(ValueError): self.call("invoice",self.invoice(),version=version)
    def test_alpha_read_only(self):
        alpha=self.ws.state("DSP-ALPHA-"+M)
        self.assertIn("Billing reconciled",render_billing(self.source,M,"DSP-ALPHA","token"))
        with self.assertRaises(ValueError): self.call("draft",partner="DSP-ALPHA")
        self.assertEqual(alpha,self.ws.state("DSP-ALPHA-"+M))
    def test_get_does_not_write(self):
        self.close_gamma()
        before=Path(self.source.finance).read_bytes()
        render_billing(self.source,M,P,"token")
        self.assertEqual(before,Path(self.source.finance).read_bytes())
    def test_export_preserves_unknown_and_closed_amounts(self):
        import csv
        from io import StringIO
        values={r["partner_id"]:r for r in csv.DictReader(StringIO(month_end_csv(self.source,M)))}
        self.assertEqual(values["DSP-ALPHA"]["recorded_closed_revenue_usd"],"45000.00")
        self.assertEqual(values["DSP-GAMMA"]["recorded_closed_revenue_usd"],"")
        self.assertEqual(values["DSP-BETA"]["recorded_remaining_net_gap_usd"],"")
    def test_export_after_billing(self):
        import csv
        from io import StringIO
        b=self.close_gamma(); self.terms(b); self.call("invoice",self.invoice())
        values={r["partner_id"]:r for r in csv.DictReader(StringIO(month_end_csv(self.source,M)))}
        self.assertEqual(values["DSP-GAMMA"]["recorded_closed_revenue_usd"],"40000.00")
        self.assertEqual(values["DSP-GAMMA"]["billing_status"],"RECONCILED")
        self.assertEqual(values["DSP-BETA"]["recorded_closed_revenue_usd"],"")
    def test_csrf(self):
        with self.assertRaises(ValueError): handle_post(self.source,"/billing/terms","token","application/x-www-form-urlencoded",urlencode({"csrf":"wrong"}).encode())
    def test_http_opt_in_and_origin(self):
        from orchestration.dashboard import create_server
        from http.client import HTTPConnection
        from threading import Thread
        import re
        b=self.close_gamma()
        for enabled in (False,True):
            with create_server(self.source,M,0,enable_finance=enabled) as server:
                thread=Thread(target=server.serve_forever,daemon=True); thread.start()
                try:
                    port=server.server_address[1]
                    conn=HTTPConnection("127.0.0.1",port,timeout=5)
                    conn.request("GET","/?month="+M+"&view=billing&partner="+P)
                    r=conn.getresponse(); body=r.read().decode(); self.assertEqual(r.status,200 if enabled else 404)
                    conn.request("GET","/billing/export?month="+M)
                    r=conn.getresponse(); payload=r.read()
                    self.assertEqual(r.status,200 if enabled else 404)
                    if enabled:
                        self.assertIn("month_end_reconciliation_",r.getheader("Content-Disposition"))
                        self.assertIn(b"DSP-GAMMA",payload)
                        token=re.search(r'name="csrf" value="([^"]+)"',body).group(1)
                        data=urlencode(dict(csrf=token,month=M,partner=P,version=self.ws.state(PID)[3],actor="reviewer",confirm="yes",invoice_type="SELF_BILLING",contract_ref=b["contract_ref"],notes="synthetic review"))
                        for origin,status in (("https://example.com",403),(f"http://127.0.0.1:{port}",200)):
                            conn.request("POST","/billing/terms",data,{"Content-Type":"application/x-www-form-urlencoded","Origin":origin})
                            r=conn.getresponse(); r.read(); self.assertEqual(r.status,status)
                    conn.close()
                finally: server.shutdown(); thread.join()
        self.assertEqual(self.ws.terms(PID)["invoice_type"],"SELF_BILLING")

class LegacyBillingTests(unittest.TestCase):
    """Real Stage 8D service with an independently constructed closure fixture."""
    def setUp(self):
        f=ft.fixtures.ReportingTests(); f.setUp(); self.addCleanup(f.doCleanups)
        self.pid="DSP-ALPHA-"+M; self.f=f
        ledger=FinancialLedger(f.finance)
        ledger.create_period(self.pid,"dsp alpha",M,"50000","43000","fixture",is_synthetic=True)
        contract=f.write("data/synthetic/partner_contracts.json",json.dumps([{"contract_id":"CONTRACT-001","invoice_type":"SSP issued","is_synthetic":True}]))
        adjustments=[]
        for i,kind,amount,decision in ((1,"IVT_DEDUCTION","5000","SSP_ABSORBS_IVT"),(2,"DSP_REVENUE_CORRECTION","2000","DSP_CORRECTION_CONFIRMED")):
            aid=f"A-{i}"; cid=f"C-{i}"; vref=f"V-{i}"
            ledger.create_case(cid,self.pid,amount,"fixture","fixture")
            ledger.propose_adjustment(aid,cid,kind,amount,f"claim-{i}","fixture","analyst")
            ledger.verify_adjustment(aid,vref,"fixture","verifier")
            ledger.approve_adjustment(aid,"fixture","finance")
            adjustments.append(dict(adjustment_id=aid,case_id=cid,adjustment_type=kind,verification_ref=vref,
                                    approval_record=dict(contract_ref="CONTRACT-001",amount_usd=amount,decision=decision,adjustment_type=kind),
                                    source_hashes={p.relative_to(f.root).as_posix():sha256(p.read_bytes()).hexdigest() for p in (contract,f.ssp,f.dsp)}))
        snap=dict(period_id=self.pid,partner="dsp alpha",month=M,currency="USD",is_synthetic=True,closure_status="CLOSED",
                  closed_by="fixture",closed_at="2026-12-01",original_ssp_revenue_usd="50000.00",original_dsp_revenue_usd="43000.00",
                  adjusted_ssp_revenue_usd="45000.00",adjusted_dsp_revenue_usd="45000.00",final_reconciled_revenue_usd="45000.00",
                  remaining_discrepancy_usd="0.00",unallocated_discrepancy_usd="0.00",approved_deductions_usd="5000.00",approved_adjustments=adjustments)
        content=canonical_bytes(snap)
        conn=connect(f.finance)
        try:
            conn.executescript(CLOSURE_SCHEMA)
            conn.execute("INSERT INTO period_closures VALUES(?,?,?,?,?,?,?)",(self.pid,4500000,"fixture","2026-12-01",content.decode(),sha256(content).hexdigest(),1))
            conn.commit()
        finally: conn.close()
        f.import_new()
        self.source=DashboardSource(f.root,ft.fixtures.CONFIG,f.store.db_path,f.finance)
        self.ws=BillingWorkspace(self.source)
    def call(self,action,fields=None):
        return self.ws.action(M,"DSP-ALPHA",self.ws.state(self.pid)[3],action,"reviewer",fields or {})
    def test_legacy_notice_then_invoice(self):
        original=self.ws.finance.state(self.pid)
        draft=self.call("draft")
        self.assertFalse(draft["sent"])
        self.assertIn("must not be applied again",draft["notice"]["message"])
        self.call("confirm",{"notice_hash":draft["notice_sha256"],"reference":"simulated delivery"})
        result=self.call("invoice",{"invoice_reference":"A-INV","invoice_type":"SSP_ISSUED","issuer":"SSP","recipient":"dsp alpha","net_media_revenue_usd":"45000.00"})
        self.assertEqual(result["status"],"MATCHED")
        self.assertEqual(self.ws.service.get_summary(self.pid)["billing_status"],"RECONCILED")
        self.assertEqual(original,self.ws.finance.state(self.pid))
    def test_invoice_before_notice_blocked(self):
        with self.assertRaises(ValueError):
            self.call("invoice",{"invoice_reference":"A-INV","invoice_type":"SSP_ISSUED","issuer":"SSP","recipient":"dsp alpha","net_media_revenue_usd":"45000.00"})
    def test_notice_hash_required(self):
        self.call("draft")
        with self.assertRaises(ValueError): self.call("confirm",{"notice_hash":"bad","reference":"simulated"})
