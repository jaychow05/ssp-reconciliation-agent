"""Stage 10B: isolated integration fixtures and real HTTP form submissions."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
from http.client import HTTPConnection
from urllib.parse import urlencode
import re
import unittest
import shutil

import test_portfolio_reporting as fixtures
from orchestration.ingestion import IngestionWorkspace, MAX_CSV
from orchestration.dashboard import DashboardSource, create_server
from orchestration.dashboard_ingestion import parse_form, render_workspace
from orchestration.registry import PartnerRegistry
from orchestration.preflight import preflight
from orchestration.incremental import run_incremental
from orchestration.portfolio_reporting import build_portfolio

MONTH="2026-11"
GAMMA="DSP-GAMMA"
BETA="DSP-BETA"


class WorkspaceTests(unittest.TestCase):
    def setUp(self):
        f=fixtures.ReportingTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        self.f=f
        self.config=f.root/"config/partners.synthetic.json"
        self.config.parent.mkdir()
        shutil.copyfile(fixtures.CONFIG,self.config)
        self.ws=IngestionWorkspace(f.root,self.config,f.finance)
        self.registry=self.ws.registry()
        self.gamma=f.root/self.registry.get(GAMMA).reports[MONTH]["DSP"]
        self.shared=f.root/self.registry.get(GAMMA).reports[MONTH]["SSP"]
        self.source=DashboardSource(f.root,self.config,f.store.db_path,f.finance)

    def stage_gamma(self,revised=True):
        data=self.gamma.read_bytes()
        if revised: data=data.replace(b"18000.00",b"17000.00",1)
        return self.ws.stage(GAMMA,MONTH,"DSP","gamma.csv",data)

    def fields(self):
        return {"partner":"DSP-DELTA","name":"DSP Delta","month":MONTH,"template":GAMMA,"ssp_alias":"Delta Demand","dsp_alias":"Delta DSP",
                "contract":"SYN-DELTA","tolerance":"5","billing":"CONTRACT_SPECIFIC","invoice":"CONTRACT_SPECIFIC","liability":"CASE_SPECIFIC"}

    def test_stage_does_not_change_original(self):
        before=self.gamma.read_bytes(),self.config.read_bytes(),self.f.finance.read_bytes()
        row,created=self.stage_gamma()
        self.assertTrue(created)
        self.assertEqual(row["summaries"][0]["revenue_usd"],"35000.00")
        self.assertEqual(before,(self.gamma.read_bytes(),self.config.read_bytes(),self.f.finance.read_bytes()))
        self.assertEqual(self.ws.list_uploads(MONTH),[row])

    def test_duplicate_upload(self):
        row,_=self.stage_gamma()
        again,created=self.stage_gamma()
        self.assertFalse(created)
        self.assertEqual(row,again)

    def test_same_as_active_no_config_change(self):
        row,_=self.stage_gamma(False)
        before=self.config.read_bytes()
        self.assertEqual(self.ws.activate(row["upload_id"])["status"],"IDENTICAL_CURRENT")
        self.assertEqual(self.config.read_bytes(),before)

    def test_activation_keeps_original_and_history(self):
        original=self.gamma.read_bytes()
        row,_=self.stage_gamma()
        self.assertEqual(self.ws.activate(row["upload_id"])["status"],"COMMITTED")
        p=self.ws.registry().get(GAMMA).reports[MONTH]["DSP"]
        self.assertEqual((self.f.root/p).read_bytes(),original.replace(b"18000.00",b"17000.00",1))
        self.assertEqual(self.gamma.read_bytes(),original)
        self.assertEqual(self.ws.events()[0]["action"],"ACTIVATE_REPORT")
        self.assertEqual(self.ws.activate(row["upload_id"])["status"],"ALREADY_ACTIVE")

    def test_closed_period_blocks_activation(self):
        self.f.close_alpha_fixture()
        path=self.f.dsp
        row,_=self.ws.stage("DSP-ALPHA",MONTH,"DSP","alpha.csv",path.read_bytes().replace(b"30000.00",b"29000.00"))
        before=self.config.read_bytes(),self.f.finance.read_bytes(),path.read_bytes()
        with self.assertRaisesRegex(ValueError,"unregistered"):
            self.ws.activate(row["upload_id"])
        self.assertEqual(before,(self.config.read_bytes(),self.f.finance.read_bytes(),path.read_bytes()))

    def test_open_ledger_blocks_activation(self):
        from finance.ledger import FinancialLedger
        FinancialLedger(self.f.finance).create_period(period_id="DSP-GAMMA-2026-11",partner="dsp gamma",month=MONTH,ssp_revenue="40000",dsp_revenue="36000",actor="fixture",is_synthetic=True)
        row,_=self.stage_gamma()
        with self.assertRaisesRegex(ValueError,"unregistered"):
            self.ws.activate(row["upload_id"])

    def test_unavailable_finance_blocks(self):
        row,_=self.stage_gamma()
        self.ws.finance=self.f.root/"missing.db"
        with self.assertRaisesRegex(ValueError,"readable"):
            self.ws.activate(row["upload_id"])
        self.assertFalse(self.ws.finance.exists())

    def test_shared_report_all_dependencies(self):
        data=self.shared.read_bytes().replace(b"20000.00",b"21000.00")
        row,_=self.ws.stage(BETA,MONTH,"SSP","shared.csv",data)
        self.assertEqual(row["partner_ids"],[BETA,GAMMA])
        duplicate,created=self.ws.stage(GAMMA,MONTH,"SSP","shared.csv",data)
        self.assertFalse(created)
        self.assertEqual(row,duplicate)
        # Force a genuine valid revision if the original string was not present.
        if row["original_sha256"]==row["sha256"]:
            lines=data.decode().splitlines()
            fields=lines[1].split(",")
            fields[-1]="12345.00"
            lines[1]=",".join(fields)
            row,_=self.ws.stage(BETA,MONTH,"SSP","shared.csv",("\n".join(lines)+"\n").encode())
        self.ws.activate(row["upload_id"])
        r=self.ws.registry()
        self.assertEqual(r.get(BETA).reports[MONTH]["SSP"],r.get(GAMMA).reports[MONTH]["SSP"])
        self.assertNotEqual(r.get(BETA).reports[MONTH]["SSP"],self.registry.get(BETA).reports[MONTH]["SSP"])

    def test_shared_activation_blocked_by_one_registered_dependency(self):
        from finance.ledger import FinancialLedger
        FinancialLedger(self.f.finance).create_period(period_id="DSP-BETA-2026-11",partner="dsp beta",month=MONTH,ssp_revenue="70000",dsp_revenue="66500",actor="fixture",is_synthetic=True)
        row,_=self.ws.stage(GAMMA,MONTH,"SSP","shared.csv",self.shared.read_bytes()+b"\n")
        before=self.config.read_bytes()
        with self.assertRaisesRegex(ValueError,"unregistered"):
            self.ws.activate(row["upload_id"])
        self.assertEqual(before,self.config.read_bytes())

    def test_invalid_upload_does_not_create_revision(self):
        with self.assertRaises(ValueError):
            self.ws.stage(GAMMA,MONTH,"DSP","bad.csv",b"wrong,header\n1,2")
        self.assertFalse(self.ws.list_uploads(MONTH))

    def test_registry_history_tamper_detected(self):
        self.ws.register(self.fields())
        event=self.ws.events()[0]
        (self.ws.directory("registry_events")/event["event_id"]/"before.json").write_bytes(b"corrupted")
        with self.assertRaisesRegex(ValueError,"history hash"):
            self.ws.events()

    def test_missing_shared_partner_rejected(self):
        data=self.shared.read_text()
        lines=[x for x in data.splitlines() if "Gamma Demand" not in x]
        with self.assertRaises(ValueError):
            self.ws.stage(BETA,MONTH,"SSP","shared.csv",("\n".join(lines)+"\n").encode())

    def test_wrong_partner_rejected(self):
        with self.assertRaises(ValueError):
            self.ws.stage(GAMMA,MONTH,"DSP","wrong.csv",self.gamma.read_bytes().replace(b"Gamma DSP",b"Beta Exchange"))

    def test_wrong_month_rejected(self):
        with self.assertRaises(ValueError):
            self.ws.stage(GAMMA,MONTH,"DSP","wrong.csv",self.gamma.read_bytes().replace(b"2026-11",b"2026-12"))

    def test_missing_columns_rejected(self):
        with self.assertRaises(ValueError):
            self.ws.stage(GAMMA,MONTH,"DSP","wrong.csv",b"Day,DSP\n2026-11-01,Gamma DSP\n")

    def test_duplicate_rows_rejected(self):
        data=self.gamma.read_bytes()
        with self.assertRaises(ValueError):
            self.ws.stage(GAMMA,MONTH,"DSP","wrong.csv",data+b"\n"+data.splitlines()[1]+b"\n")

    def test_unsafe_name_and_size(self):
        for name,data in [("../gamma.csv",b"x"),("gamma.xlsx",b"x"),("gamma.csv",b"x"*(MAX_CSV+1)),("gamma.csv",b"\x00")]:
            with self.subTest(name=name),self.assertRaises(ValueError):
                self.ws.stage(GAMMA,MONTH,"DSP",name,data)

    def test_tamper_detected(self):
        row,_=self.stage_gamma()
        (self.ws.upload_path(row["upload_id"])/"report.csv").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError,"hash mismatch"):
            self.ws.activate(row["upload_id"])

    def test_original_changed_after_stage(self):
        row,_=self.stage_gamma()
        self.gamma.write_bytes(self.gamma.read_bytes()+b"\n")
        with self.assertRaisesRegex(ValueError,"changed"):
            self.ws.activate(row["upload_id"])
        newer,_=self.stage_gamma()
        self.assertNotEqual(row["upload_id"],newer["upload_id"])

    def test_registry_changed_after_stage(self):
        row,_=self.stage_gamma()
        self.config.write_bytes(self.config.read_bytes()+b"\n")
        with self.assertRaisesRegex(ValueError,"changed"):
            self.ws.activate(row["upload_id"])

    def test_register_new_partner_missing_reports(self):
        result=self.ws.register(self.fields())
        self.assertEqual(result["status"],"COMMITTED")
        p=self.ws.registry().get("DSP-DELTA")
        self.assertEqual(p.sources["SSP"].file_scope,"PARTNER")
        self.assertEqual(p.sources["DSP"].aliases,("delta dsp",))
        checks=preflight(self.f.root,self.ws.registry(),MONTH)["partners"]
        delta=next(x for x in checks if x["partner_id"]=="DSP-DELTA")
        self.assertEqual(delta["status"],"BLOCKED")
        self.assertEqual(delta["report_checks"]["SSP"]["status"],"MISSING")

    def test_register_reject_duplicate_alias(self):
        fields=self.fields()
        fields["dsp_alias"]="Gamma DSP"
        before=self.config.read_bytes()
        with self.assertRaises(ValueError):
            self.ws.register(fields)
        self.assertEqual(before,self.config.read_bytes())

    def test_register_reject_invalid_rules(self):
        fields=self.fields()
        fields["tolerance"]="101"
        with self.assertRaises(ValueError):
            self.ws.register(fields)

    def test_register_then_activate_missing_report(self):
        self.ws.register(self.fields())
        data=self.gamma.read_bytes().replace(b"Gamma DSP",b"Delta DSP")
        row,_=self.ws.stage("DSP-DELTA",MONTH,"DSP","delta.csv",data)
        self.assertIsNone(row["original_sha256"])
        self.ws.activate(row["upload_id"])
        path=self.ws.registry().get("DSP-DELTA").reports[MONTH]["DSP"]
        self.assertEqual((self.f.root/path).read_bytes(),data)

    def test_integration_incremental_report(self):
        self.f.close_alpha_fixture()
        self.f.import_new()
        row,_=self.stage_gamma()
        self.ws.activate(row["upload_id"])
        _,folder=run_incremental(self.f.root,self.ws.registry(),MONTH,self.f.finance)
        self.f.store.import_run(folder)
        report=build_portfolio(self.f.store.db_path,self.f.finance,self.ws.registry(),MONTH)
        self.assertEqual(report["totals"]["recorded_closed_revenue_usd"],"45000.00")
        self.assertEqual(report["totals"]["original_dsp_revenue_usd"],"144500.00")

    def test_workspace_pages(self):
        html=render_workspace(self.source,MONTH,"registry","token")
        self.assertIn("Register a new synthetic partner",html)
        self.assertIn("DSP-GAMMA",html)
        self.assertIn("Report intake",html)
        html=render_workspace(self.source,MONTH,"ingestion","token")
        self.assertIn("multipart/form-data",html)
        self.assertIn("Current report readiness",html)

    def test_invalid_upload_id(self):
        with self.assertRaises(ValueError):
            self.ws.read_upload("../file")


class FormTests(unittest.TestCase):
    def test_duplicate_field(self):
        with self.assertRaises(ValueError):
            parse_form("application/x-www-form-urlencoded",b"x=1&x=2")

    def test_multipart_binary_preservation(self):
        data=b"Day,DSP\r\n2026-11-01,Gamma DSP\r\n"
        body=b'--b\r\nContent-Disposition: form-data; name="month"\r\n\r\n2026-11\r\n--b\r\nContent-Disposition: form-data; name="report"; filename="a.csv"\r\nContent-Type: text/csv\r\n\r\n'+data+b'\r\n--b--\r\n'
        fields,upload=parse_form("multipart/form-data; boundary=b",body)
        self.assertEqual(fields,{"month":MONTH})
        self.assertEqual(upload,("a.csv",data))

    def test_http_upload_and_activation(self):
        f=WorkspaceTests()
        f.setUp()
        self.addCleanup(f.doCleanups)
        with create_server(f.source,MONTH,0,True) as server:
            t=Thread(target=server.serve_forever,daemon=True)
            t.start()
            try:
                host=f"127.0.0.1:{server.server_address[1]}"
                def request(method,path,data=None,ctype=None,origin=True):
                    conn=HTTPConnection(host,timeout=10)
                    headers={"Origin":("http://"+host if origin is True else origin)} if origin else {}
                    if ctype: headers["Content-Type"]=ctype
                    try:
                        conn.request(method,path,data,headers)
                        r=conn.getresponse()
                        if method=="GET" and r.status==200:
                            self.assertEqual(r.getheader("Referrer-Policy"),"same-origin")
                        return r.status,r.read().decode()
                    finally: conn.close()
                status,html=request("GET","/?view=ingestion&month="+MONTH)
                self.assertEqual(status,200)
                token=re.search(r'name="csrf" value="([^"]+)"',html).group(1)
                raw=f.gamma.read_bytes().replace(b"18000.00",b"17000.00",1)
                parts=[]
                for k,v in {"csrf":token,"month":MONTH,"partner":GAMMA,"source":"DSP"}.items():
                    parts.append(f'--B\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
                parts.append(b'--B\r\nContent-Disposition: form-data; name="report"; filename="gamma.csv"\r\nContent-Type: text/csv\r\n\r\n'+raw+b'\r\n--B--\r\n')
                body=b"".join(parts)
                self.assertEqual(request("POST","/ingestion/upload",body,"multipart/form-data; boundary=B",False)[0],403)
                self.assertEqual(request("POST","/ingestion/upload",body,"multipart/form-data; boundary=B","null")[0],403)
                self.assertEqual(request("POST","/ingestion/upload",body,"multipart/form-data; boundary=B","https://example.invalid")[0],403)
                self.assertEqual(f.ws.list_uploads(MONTH),[])
                status,html=request("POST","/ingestion/upload",body,"multipart/form-data; boundary=B")
                self.assertEqual(status,200,html)
                self.assertIn("Validated and staged",html)
                uid=f.ws.list_uploads(MONTH)[0]["upload_id"]
                fields={"csrf":"wrong","month":MONTH,"upload_id":uid,"confirm":"yes"}
                self.assertEqual(request("POST","/ingestion/activate",urlencode(fields),"application/x-www-form-urlencoded")[0],400)
                fields["csrf"]=token
                fields.pop("confirm")
                self.assertEqual(request("POST","/ingestion/activate",urlencode(fields),"application/x-www-form-urlencoded")[0],400)
                fields["confirm"]="yes"
                status,html=request("POST","/ingestion/activate",urlencode(fields),"application/x-www-form-urlencoded")
                self.assertEqual(status,200,html)
                self.assertIn("COMMITTED",html)
                self.assertEqual(request("POST","/","x=1","application/x-www-form-urlencoded")[0],405)
                reg=f.fields()
                reg.update(csrf=token,confirm="yes")
                status,html=request("POST","/ingestion/register",urlencode(reg),"application/x-www-form-urlencoded")
                self.assertEqual(status,200,html)
                self.assertIn("Partner registration: COMMITTED",html)
                self.assertIn("DSP-DELTA",f.ws.registry().partners)
            finally:
                server.shutdown()
                t.join()


if __name__=="__main__": unittest.main()
