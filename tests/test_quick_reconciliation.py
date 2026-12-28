"""Quick upload workflow: local, isolated, no financial or configuration mutation."""
import csv
import json
import re
import unittest
from io import BytesIO, StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile
from urllib.parse import urlencode
from threading import Thread
from http.client import HTTPConnection
from orchestration.quick_reconciliation import run_quick, QuickCache
from orchestration.dashboard_quick import handle_post, render_quick
from orchestration.dashboard import DashboardSource, create_server
from engine.normalization import STANDARD_COLUMNS

SSP=b"Date,Partner,Ad Format,Impressions,Gross Revenue (USD)\n2026-11-01,DSP Alpha,Display,1000000,10000.00\n"
DSP=b"report_date,buyer_name,media_type,billable_imps,spend_usd\n2026-11-01,DSP Alpha,banner,900000,9000.00\n"
M="2026-11"
def multipart(token,ssp=SSP,dsp=DSP,**overrides):
    fields=dict(csrf=token,month=M,tolerance="5",ssp_date_format="%Y-%m-%d",dsp_date_format="%Y-%m-%d",common_partner="",confirm="yes")
    fields.update({f"{s}_{f}":"" for s in ("ssp","dsp") for f in STANDARD_COLUMNS})
    fields.update(overrides)
    boundary="quick-form-test-boundary"
    parts=[]
    for k,v in fields.items():
        parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode())
    for name,data in (("ssp",ssp),("dsp",dsp)):
        if data is not None:
            parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{name}.csv"\r\nContent-Type: text/csv\r\n\r\n'.encode()+data+b"\r\n")
    return "multipart/form-data; boundary="+boundary,b"".join(parts)+f"--{boundary}--\r\n".encode()

class QuickTests(unittest.TestCase):
    def test_sample_reconcile(self):
        r=run_quick(SSP,DSP); t=r["summary"]
        self.assertEqual(t["ssp_revenue"],10000)
        self.assertEqual(t["dsp_revenue"],9000)
        self.assertEqual(t["revenue_gap"],1000)
        self.assertEqual(t["impression_gap"],100000)
        self.assertEqual(t["volume_effect"],1000)
        self.assertEqual(t["pricing_effect"],0)
        self.assertEqual(t["cases"],1)
        self.assertFalse(t["financial_approval_performed"])
        self.assertEqual(r["cases"][0]["root_cause"],"Unverified")
    def test_tolerance(self):
        r=run_quick(SSP,DSP,tolerance="10")
        self.assertEqual(r["monthly"][0]["status"],"Within tolerance")
        self.assertEqual(r["summary"]["cases"],0)
    def test_impression_only_visible(self):
        r=run_quick(SSP,DSP.replace(b"9000.00",b"10000.00"))
        self.assertEqual(r["summary"]["revenue_gap"],0)
        self.assertEqual(r["summary"]["impression_review_rows"],1)
    def test_missing_row(self):
        r=run_quick(SSP,DSP.replace(b"2026-11-01",b"2026-11-02"))
        self.assertEqual(r["summary"]["missing_records"],2)
        self.assertEqual(r["summary"]["absolute_revenue_gap"],19000)
    def test_offsetting_gaps(self):
        s=SSP+b"2026-11-02,DSP Alpha,Display,1000000,10000.00\n"
        d=DSP+b"2026-11-02,DSP Alpha,banner,1100000,11000.00\n"
        r=run_quick(s,d)
        self.assertEqual(r["summary"]["revenue_gap"],0)
        self.assertEqual(r["summary"]["absolute_revenue_gap"],2000)
    def test_custom_headers_and_dates(self):
        s=b"Day,Buyer,Format,Count,Money\n01/11/2026,DSP Alpha,display,1000000,10000\n"
        r=run_quick(s,DSP,ssp_mapping=dict(zip(["Day","Buyer","Format","Count","Money"],STANDARD_COLUMNS)),ssp_date="%d/%m/%Y")
        self.assertEqual(r["summary"]["revenue_gap"],1000)
    def test_canonical_headers(self):
        s=b"date,partner,ad_format,impressions,revenue_usd\n2026-11-01,DSP Alpha,display,1000000,10000\n"
        self.assertEqual(run_quick(s,DSP)["summary"]["revenue_gap"],1000)
    def test_duplicate_rows_blocked(self):
        with self.assertRaisesRegex(ValueError,"Duplicate"):
            run_quick(SSP+SSP.splitlines(keepends=True)[1],DSP)
    def test_duplicate_header_blocked(self):
        with self.assertRaises(ValueError): run_quick(SSP.replace(b",Partner",b",Date"),DSP)
    def test_invalid_numeric(self):
        for value in (b"-100",b"NaN",b"1.5"):
            with self.subTest(value=value),self.assertRaises(ValueError):
                run_quick(SSP.replace(b"1000000",value),DSP)
    def test_invalid_revenue(self):
        with self.assertRaises(ValueError): run_quick(SSP.replace(b"10000.00",b"-100"),DSP)
    def test_invalid_date(self):
        with self.assertRaises(ValueError): run_quick(SSP.replace(b"2026-11-01",b"01/11/2026"),DSP)
    def test_unmatched_partner(self):
        with self.assertRaisesRegex(ValueError,"No matching partner"):
            run_quick(SSP,DSP.replace(b"DSP Alpha",b"Another"))
    def test_explicit_common_partner(self):
        r=run_quick(SSP,DSP.replace(b"DSP Alpha",b"Alias Alpha"),common_partner="Alpha")
        self.assertEqual(r["summary"]["revenue_gap"],1000)
        self.assertEqual(r["manifest"]["original_partner_names"]["DSP"],["alias alpha"])
    def test_alias_not_for_portfolio(self):
        s=SSP+b"2026-11-01,DSP Beta,Display,100,10\n"
        with self.assertRaises(ValueError): run_quick(s,DSP,common_partner="Alpha")
    def test_multiple_months_and_partners(self):
        s=SSP+b"2026-12-01,DSP Beta,Display,100,10\n"
        d=DSP+b"2026-12-01,DSP Beta,banner,100,9\n"
        r=run_quick(s,d)
        self.assertEqual(r["monthly_count"],2)
        self.assertEqual(r["summary"]["revenue_gap"],1001)
    def test_csv_and_zip(self):
        r=run_quick(SSP,DSP)
        raw=r["files"]["monthly_summary.csv"].decode("utf-8-sig")
        row=next(csv.DictReader(StringIO(raw)))
        self.assertEqual(row["financial_status"],"NOT_APPROVED")
        self.assertEqual(row["final_reconciled_revenue_usd"],"")
        with ZipFile(BytesIO(r["files"]["reconciliation_reports.zip"])) as z:
            self.assertEqual(len(z.namelist()),7)
            self.assertIsNone(z.testzip())
            self.assertEqual(json.loads(z.read("summary.json"))["scope"],"ANALYTICAL_PREVIEW")
    def test_csv_formula_protection(self):
        r=run_quick(SSP.replace(b"DSP Alpha",b"=SUM(1)"),DSP.replace(b"DSP Alpha",b"=SUM(1)"))
        row=next(csv.DictReader(StringIO(r["files"]["monthly_summary.csv"].decode("utf-8-sig"))))
        self.assertTrue(row["partner"].startswith("'="))
    def test_cache_eviction(self):
        c=QuickCache(max_items=1); r=run_quick(SSP,DSP)
        first=c.put(r); second=c.put(r)
        self.assertIs(c.get(second),r)
        with self.assertRaises(ValueError): c.get(first)
    def test_missing_file_and_csrf(self):
        for args in (multipart("bad"),multipart("token",dsp=None)):
            with self.assertRaises(ValueError): handle_post("token",*args,QuickCache())
    def test_render_html(self):
        month,key,r=handle_post("token",*multipart("token"),QuickCache())
        page=render_quick(month,"token",result=r,key=key)
        self.assertIn("$1,000.00",page)
        self.assertIn("Download all six reports",page)
        self.assertIn("Unverified",page.replace("unverified","Unverified"))
    def test_http_roundtrip_no_database(self):
        with TemporaryDirectory() as tmp:
            root=Path(tmp)
            source=DashboardSource(root,root/"no-registry.json",root/"no-store.db",root/"no-ledger.db")
            for enabled in (False,True):
                with create_server(source,M,0,enable_ingestion=enabled) as server:
                    thread=Thread(target=server.serve_forever,daemon=True); thread.start()
                    try:
                        port=server.server_address[1]
                        conn=HTTPConnection("127.0.0.1",port,timeout=10)
                        conn.request("GET","/?view=quick&month="+M)
                        r=conn.getresponse(); page=r.read().decode()
                        self.assertEqual(r.status,200 if enabled else 404)
                        if enabled:
                            token=re.search(r'name="csrf" value="([^"]+)"',page).group(1)
                            ct,data=multipart(token)
                            for origin,status in (("https://example.com",403),(f"http://127.0.0.1:{port}",200)):
                                conn.request("POST","/quick/run",data,{"Origin":origin,"Content-Type":ct})
                                r=conn.getresponse(); page=r.read().decode()
                                self.assertEqual(r.status,status)
                            self.assertIn("$1,000.00",page)
                            uri=re.search(r'href="(/quick/download\?[^"]+file=reconciliation_reports.zip)"',page).group(1).replace("&amp;","&")
                            conn.request("GET",uri); r=conn.getresponse(); data=r.read()
                            self.assertEqual(r.status,200)
                            with ZipFile(BytesIO(data)) as z: self.assertIn("monthly_summary.csv",z.namelist())
                        conn.close()
                    finally: server.shutdown(); thread.join()
            self.assertEqual(list(root.iterdir()),[])
