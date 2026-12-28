"""Anonymous, in-memory two-file reconciliation; no ledger, registry or network writes."""
from decimal import Decimal
from datetime import datetime
from io import BytesIO, StringIO
from threading import Lock
from time import monotonic
from secrets import token_urlsafe
from zipfile import ZipFile, ZIP_DEFLATED
import csv
import hashlib
import json
import pandas as pd
from engine.normalization import normalize_report, SSP_COLUMN_MAP, DSP_COLUMN_MAP, STANDARD_COLUMNS
from engine.reconciliation import build_reconciliation_reports, safe_percentage
from engine.decomposition import decompose_revenue, summarize_decomposition
from engine.anomaly_detection import detect_anomalies, cluster_anomalies
from orchestration.registry import require

MAX_FILE=8*1024*1024
MAX_ROWS=25000
MAX_IMPRESSIONS=2**53-1  # Existing outer join can temporarily use float64.
MAX_BODY=2*MAX_FILE+65536
DATES=("%Y-%m-%d","%m/%d/%Y","%d/%m/%Y","%Y%m%d","%d-%m-%Y","%m-%d-%Y")
FIELDS=tuple(STANDARD_COLUMNS)
ZERO=Decimal("0")

def read_report(data,source,mapping=None,date_format="%Y-%m-%d"):
    require(source in {"SSP","DSP"},"Unknown source")
    require(isinstance(data,bytes) and 0<len(data)<=MAX_FILE,f"{source}: CSV must be 1 byte to 8 MiB")
    require(date_format in DATES,f"{source}: unsupported date format")
    require(b"\x00" not in data,f"{source}: contains binary data")
    try: content=data.decode("utf-8-sig")
    except UnicodeDecodeError as exc: raise ValueError(f"{source}: use a UTF-8 CSV") from exc
    reader=csv.reader(StringIO(content,newline=""),strict=True)
    header=next(reader,[])
    require(header and len(header)<=200 and len(set(header))==len(header),f"{source}: missing, repeated or too many columns")
    header=[h.strip() for h in header]
    require(all(header) and len(set(header))==len(header),f"{source}: invalid header")
    default=SSP_COLUMN_MAP if source=="SSP" else DSP_COLUMN_MAP
    if mapping:
        require(set(mapping.values())==set(FIELDS) and len(mapping)==len(FIELDS),f"{source}: map all five required columns")
        columns=mapping
    elif set(default)<=set(header): columns=default
    elif set(FIELDS)<=set(header): columns={f:f for f in FIELDS}
    else: raise ValueError(f"{source}: columns not recognized. Open Custom report columns and enter all five column names.")
    require(set(columns)<=set(header),f"{source}: selected headers not found")
    indices={std:header.index(raw) for raw,std in columns.items()}
    data_rows=[]
    total_imps=0
    total_revenue=ZERO
    for row in reader:
        if not row: continue
        require(len(row)==len(header),f"{source}: malformed CSV row")
        require(len(data_rows)<MAX_ROWS,f"{source}: limit is {MAX_ROWS:,} rows")
        r={std:row[index].strip() for std,index in indices.items()}
        require(all(r.values()) and all(len(v)<=300 for v in r.values()),f"{source}: missing or oversized field")
        try:
            dt=datetime.strptime(r["date"],date_format)
            require(dt.strftime(date_format)==r["date"],f"{source}: date does not match selected format")
            r["date"]=dt.strftime("%Y-%m-%d")
        except ValueError as exc: raise ValueError(f"{source}: invalid date or selected format") from exc
        try:
            count=Decimal(r["impressions"]); revenue=Decimal(r["revenue_usd"])
            require(count.is_finite() and 0<=count<=MAX_IMPRESSIONS and count==count.to_integral_value(),f"{source}: invalid impression count")
            require(revenue.is_finite() and 0<=revenue<=Decimal("1000000000000") and -8<=revenue.as_tuple().exponent<=12,
                    f"{source}: invalid revenue; nonnegative USD with up to 8 fractional digits")
        except ArithmeticError as exc: raise ValueError(f"{source}: invalid numeric value") from exc
        total_imps+=int(count); total_revenue+=revenue
        require(total_imps<=MAX_IMPRESSIONS and total_revenue<=Decimal("1000000000000"),f"{source}: report totals exceed safe range")
        r["impressions"]=int(count); r["revenue_usd"]=revenue
        data_rows.append(r)
    require(data_rows,f"{source}: no data rows")
    return pd.DataFrame(data_rows,columns=FIELDS)

def csv_bytes(frame):
    stream=StringIO(newline="")
    writer=csv.writer(stream)
    writer.writerow(frame.columns)
    for row in frame.itertuples(index=False,name=None):
        out=[]
        for value in row:
            if value is None or pd.isna(value): value=""
            elif isinstance(value,Decimal): value=format(value,"f")
            elif isinstance(value,str) and value.lstrip().startswith(("=","+","-","@")): value="'"+value
            out.append(value)
        writer.writerow(out)
    return stream.getvalue().encode("utf-8-sig")

def recommendations(case):
    if case["missing_records"]:
        return "Request missing dates/formats and confirm reporting time zone, scope and report completeness."
    if abs(case["volume_effect"])>abs(case["pricing_effect"]):
        return "Compare impression counting definitions and delivery logs; request IVT evidence if a deduction is claimed."
    if abs(case["pricing_effect"])>abs(case["volume_effect"]):
        return "Check contractual pricing, gross/net revenue and fee treatment; request revised DSP report if applicable."
    return "Compare counting and pricing methods, reporting cutoffs and partner evidence."

def run_quick(ssp_bytes,dsp_bytes,tolerance="5",ssp_mapping=None,dsp_mapping=None,
              ssp_date="%Y-%m-%d",dsp_date="%Y-%m-%d",common_partner=""):
    try: tol=Decimal(str(tolerance))
    except ArithmeticError as exc: raise ValueError("Invalid tolerance") from exc
    require(tol.is_finite() and 0<=tol<=100 and -4<=tol.as_tuple().exponent<=2,"Tolerance must be 0 to 100 percent")
    s=read_report(ssp_bytes,"SSP",ssp_mapping,ssp_date); d=read_report(dsp_bytes,"DSP",dsp_mapping,dsp_date)
    original_names={"SSP":sorted(set(s["partner"].str.casefold())),"DSP":sorted(set(d["partner"].str.casefold()))}
    if common_partner.strip():
        require(len(common_partner.strip())<=120 and len(original_names["SSP"])==len(original_names["DSP"])==1,
                "Common partner name requires exactly one partner in each report")
        s["partner"]=common_partner.strip(); d["partner"]=common_partner.strip()
    s=normalize_report(s,{},"SSP"); d=normalize_report(d,{},"DSP")
    require(set(s["partner"]) & set(d["partner"]),"No matching partner names. Check files or explicitly enter a common name if both contain the same single partner.")
    reports=build_reconciliation_reports(s,d,tol)
    detail=decompose_revenue(reports["detail"])
    detail["impression_review"]=detail["impression_gap"].ne(0)|detail["missing_records"].ne(0)
    flagged=detect_anomalies(detail,reports["daily"])
    cases=cluster_anomalies(flagged)
    cases["recommended_action"]=[recommendations(row) for row in cases.to_dict("records")]
    # Currency is explicitly USD. Counts are integers, not converted with floats.
    s_rev=sum(s["revenue_usd"],ZERO); d_rev=sum(d["revenue_usd"],ZERO)
    s_imp=sum(int(n) for n in s["impressions"]); d_imp=sum(int(n) for n in d["impressions"])
    require(sum(detail["ssp_revenue"],ZERO)==s_rev and sum(detail["dsp_revenue"],ZERO)==d_rev
            and sum(int(n) for n in detail["ssp_impressions"])==s_imp and sum(int(n) for n in detail["dsp_impressions"])==d_imp,
            "Source totals do not reconcile")
    monthly=reports["monthly"].copy()
    counts=detail.groupby(["month","partner"],as_index=False)["impression_review"].sum().rename(columns={"impression_review":"impression_review_rows"})
    monthly=monthly.merge(counts,on=["month","partner"],validate="one_to_one")
    decomposition=summarize_decomposition(detail,["month","partner"])
    monthly=monthly.merge(decomposition[["month","partner","volume_effect","pricing_effect","unallocated_effect"]],on=["month","partner"],validate="one_to_one")
    monthly["financial_status"]="NOT_APPROVED"
    monthly["final_reconciled_revenue_usd"]=None
    summary=dict(ssp_revenue=s_rev,dsp_revenue=d_rev,revenue_gap=s_rev-d_rev,
                 revenue_gap_pct=safe_percentage(s_rev-d_rev,s_rev),absolute_revenue_gap=sum(detail["absolute_revenue_gap"],ZERO),
                 ssp_impressions=s_imp,dsp_impressions=d_imp,impression_gap=s_imp-d_imp,
                 missing_records=int(detail["missing_records"].sum()),impression_review_rows=int(detail["impression_review"].sum()),
                 volume_effect=sum(detail["volume_effect"],ZERO),pricing_effect=sum(detail["pricing_effect"],ZERO),
                 unallocated_effect=sum(detail["unallocated_effect"],ZERO),cases=len(cases),
                 case_gap=sum(cases["revenue_gap"],ZERO),outside_case_gap=s_rev-d_rev-sum(cases["revenue_gap"],ZERO),
                 tolerance_pct=tol,financial_approval_performed=False,financial_status="NOT_APPROVED",currency="USD")
    frames={"monthly_summary.csv":monthly,"daily_summary.csv":reports["daily"],"ad_format_summary.csv":reports["ad_format"],
            "reconciliation_detail.csv":detail,"revenue_decomposition.csv":decomposition,
            "investigation_cases.csv":cases}
    manifest=dict(summary=summary,original_partner_names=original_names,common_partner=common_partner.strip(),
                  input_sha256={"SSP":hashlib.sha256(ssp_bytes).hexdigest(),"DSP":hashlib.sha256(dsp_bytes).hexdigest()},
                  input_rows={"SSP":len(s),"DSP":len(d)},date_format={"SSP":ssp_date,"DSP":dsp_date},
                  scope="ANALYTICAL_PREVIEW",ai_used=False,root_causes_verified=False)
    files={name:csv_bytes(frame) for name,frame in frames.items()}
    files["summary.json"]=json.dumps(manifest,default=str,indent=2,ensure_ascii=False).encode("utf-8")
    buffer=BytesIO()
    with ZipFile(buffer,"w",ZIP_DEFLATED) as z:
        for name,data in files.items(): z.writestr(name,data)
    files["reconciliation_reports.zip"]=buffer.getvalue()
    # The HTML preview caps row counts; downloads retain every row.
    return {"summary":summary,"monthly":monthly.head(100).to_dict("records"),"monthly_count":len(monthly),
            "cases":cases.head(100).to_dict("records"),"manifest":manifest,"files":files}

class QuickCache:
    """Short-lived per-server result store; uploads are never written to disk."""
    def __init__(self,ttl=1800,max_items=4,max_bytes=96*1024*1024):
        self.ttl=ttl; self.max_items=max_items; self.max_bytes=max_bytes
        self.items={}; self.lock=Lock()
    def _expire(self):
        for key,(time,_) in list(self.items.items()):
            if monotonic()-time>self.ttl: del self.items[key]
    @staticmethod
    def size(result):
        return sum(len(v) for v in result["files"].values())
    def put(self,result):
        size=self.size(result)
        require(size<=self.max_bytes,"Result too large; split inputs into smaller reports")
        with self.lock:
            self._expire()
            while self.items and (len(self.items)>=self.max_items or sum(self.size(v) for _,v in self.items.values())+size>self.max_bytes):
                del self.items[next(iter(self.items))]
            key=token_urlsafe(24); self.items[key]=(monotonic(),result)
            return key
    def get(self,key):
        with self.lock:
            self._expire()
            require(key in self.items,"Result expired or unavailable; upload reports again")
            return self.items[key][1]
