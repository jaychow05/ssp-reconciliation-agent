"""Two CSV uploads and immediate analytical results in the local dashboard."""
from email import policy
from email.parser import BytesParser
from urllib.parse import urlencode
import secrets
from orchestration.dashboard import h, usd, pct, number, tag, panel, table, layout, metric, option
from orchestration.dashboard_ingestion import hidden
from orchestration.quick_reconciliation import MAX_BODY, MAX_FILE, DATES, FIELDS, run_quick
from orchestration.registry import require, validate_month

def parse_pair(content_type,data):
    require(isinstance(content_type,str) and "\r" not in content_type and "\n" not in content_type and
            content_type.lower().startswith("multipart/form-data;"),"Choose two CSV files")
    msg=BytesParser(policy=policy.default).parsebytes(b"Content-Type: "+content_type.encode("ascii")+b"\r\nMIME-Version: 1.0\r\n\r\n"+data)
    require(msg.is_multipart() and not msg.defects,"Malformed form")
    parts=list(msg.iter_parts())
    require(len(parts)<=24,"Too many upload fields")
    fields={}; files={}
    for p in parts:
        name=p.get_param("name",header="content-disposition")
        require(p.get_content_disposition()=="form-data" and name and not p.defects and not p.is_multipart()
                and p.get("Content-Transfer-Encoding") is None,"Invalid form part")
        payload=p.get_payload(decode=True); filename=p.get_filename()
        require(name not in fields and name not in files,"Duplicate form field")
        if filename is not None:
            require(name in {"ssp","dsp"} and filename.lower().endswith(".csv") and 0<len(payload)<=MAX_FILE,"Choose SSP and DSP CSV files (up to 8 MiB each)")
            files[name]=payload
        else:
            require(len(payload)<=500,"Oversized form field")
            fields[name]=payload.decode("utf-8")
    require(set(files)=={"ssp","dsp"},"Upload both SSP and DSP reports")
    return fields,files

def handle_post(token,content_type,data,cache):
    fields,files=parse_pair(content_type,data)
    require(secrets.compare_digest(fields.get("csrf",""),token),"Invalid session token; refresh the page")
    base={"csrf","month","tolerance","ssp_date_format","dsp_date_format","common_partner","confirm"}
    advanced={f"{s}_{f}" for s in ("ssp","dsp") for f in FIELDS}
    require(set(fields)==base|advanced and fields["confirm"]=="yes","Select files and confirm anonymized comparable USD data")
    month=validate_month(fields["month"])
    def mapping(source):
        values={f:fields[f"{source}_{f}"].strip() for f in FIELDS}
        if not any(values.values()): return None
        require(all(values.values()) and len(set(values.values()))==len(FIELDS),f"{source.upper()}: complete all five distinct headers or leave all blank")
        return {v:k for k,v in values.items()}
    result=run_quick(files["ssp"],files["dsp"],fields["tolerance"],mapping("ssp"),mapping("dsp"),
                     fields["ssp_date_format"],fields["dsp_date_format"],fields["common_partner"])
    return month,cache.put(result),result

def render_quick(month,token,ingestion=True,investigations=False,finance=False,result=None,key=""):
    body='<div class="alert">Compare anonymized USD reports without registering a partner, changing the ledger, or running Ollama. Results are analytical, not approved revenue.</div>'
    def date_picker(src):
        labels=("YYYY-MM-DD","MM/DD/YYYY","DD/MM/YYYY","YYYYMMDD","DD-MM-YYYY","MM-DD-YYYY")
        return '<label>'+src.upper()+' date format<select name="'+src+'_date_format">'+''.join(option(v,DATES[0],label) for v,label in zip(DATES,labels))+'</select></label>'
    def custom(src):
        labels={"date":"Date","partner":"Partner","ad_format":"Ad format","impressions":"Impressions","revenue_usd":"Revenue (USD)"}
        return '<fieldset><legend>'+src.upper()+' column headers</legend>'+''.join(f'<label>{h(labels[f])}<input name="{src}_{f}" maxlength="300" placeholder="Automatic"></label>' for f in FIELDS)+'</fieldset>'
    upload='<form class="filters ingestion-form quick-form" method="post" enctype="multipart/form-data" action="/quick/run">'+hidden("csrf",token)+hidden("month",month)+           '<label>SSP report<input required type="file" name="ssp" accept=".csv"></label><label>DSP report<input required type="file" name="dsp" accept=".csv"></label>'+           '<label>Revenue tolerance (%)<input type="number" name="tolerance" value="5" min="0" max="100" step="0.01" required></label>'+           date_picker("ssp")+date_picker("dsp")+           '<details><summary>Custom report columns and partner names (optional)</summary><p>Leave headers blank for automatic sample/canonical schema. To override a report, enter all five exact header names.</p>'+custom("ssp")+custom("dsp")+           '<label>Common partner name (only if each report has one partner and both refer to the same partner)<input name="common_partner" maxlength="120" placeholder="Leave blank to match report names"></label></details>'+           '<label class="confirm"><input type="checkbox" name="confirm" value="yes" required> I confirm these are anonymized reports on the same revenue basis, in USD.</label><button type="submit">Reconcile reports</button></form>'
    body+=panel("Upload reports",upload,"UTF-8 CSV · Up to 8 MiB and 25,000 rows per file · Display/banner, video or native")
    if result is not None:
        s=result["summary"]; m=result["manifest"]
        if s["missing_records"]:
            body+='<div class="alert danger">Missing reporting records detected. Check date coverage, partner names and ad formats. Missing-side zeros are arithmetic placeholders, not confirmed zero revenue.</div>'
        if m["common_partner"]:
            body+='<div class="alert">Explicit partner mapping: '+h(", ".join(m["original_partner_names"]["SSP"]))+' / '+h(", ".join(m["original_partner_names"]["DSP"]))+' → '+h(m["common_partner"])+'</div>'
        body+='<h2 class="section-title">Reconciliation results</h2><div class="metrics">'+''.join([
            metric("SSP revenue",usd(s["ssp_revenue"]),"Original uploaded SSP"),
            metric("DSP revenue",usd(s["dsp_revenue"]),"Original uploaded DSP"),
            metric("Net revenue discrepancy",usd(s["revenue_gap"]),pct(s["revenue_gap_pct"])+" of SSP revenue","amber"),
            metric("Absolute row discrepancy",usd(s["absolute_revenue_gap"]),"No offsetting of positive and negative rows","amber"),
            metric("SSP impressions",number(s["ssp_impressions"])),
            metric("DSP impressions",number(s["dsp_impressions"])),
            metric("Impression discrepancy",number(s["impression_gap"]),str(s["impression_review_rows"])+" rows require impression review"),
            metric("Missing reporting rows",number(s["missing_records"])),
            metric("Volume effect",usd(s["volume_effect"])),
            metric("Pricing effect",usd(s["pricing_effect"])),
            metric("Unallocated effect",usd(s["unallocated_effect"])),
            metric("Investigation cases",number(s["cases"]),"Root causes unverified")])+ '</div>'
        body+=panel("Monthly partner summary",table(["Month","Partner","SSP revenue","DSP revenue","Gap","Gap %","Absolute gap","Impression gap","Missing","Status"],
            [[h(r["month"]),h(r["partner"]),h(usd(r["ssp_revenue"])),h(usd(r["dsp_revenue"])),h(usd(r["revenue_gap"])),h(pct(r["revenue_gap_pct"])),h(usd(r["absolute_revenue_gap"])),h(number(r["impression_gap"])),h(number(r["missing_records"])),tag(r["status"])] for r in result["monthly"]]),
            f"First {len(result['monthly'])} of {result['monthly_count']} rows. Tolerance {s['tolerance_pct']}%; within tolerance is not approved.")
        body+=panel("Investigation queue",table(["Case","Partner","Period","Type","Revenue gap","Suggested next action"],
             [[h(r["case_id"]),h(r["partner"]),h(str(r["start_date"])[:10]+" to "+str(r["end_date"])[:10]),h(r["anomaly_type"]),h(usd(r["revenue_gap"])),h(r["recommended_action"])] for r in result["cases"]]),
             f"First {len(result['cases'])} of {s['cases']} revenue cases. Impression-only differences are listed in detail. Suggested actions are deterministic, not proven causes.")
        def download(filename,label):
            return '<p><a class="strong-link" href="/quick/download?'+h(urlencode({"id":key,"file":filename}))+'">'+h(label)+'</a></p>'
        body+=panel("Download results",download("monthly_summary.csv","Download partner reconciliation CSV")+download("reconciliation_reports.zip","Download all six reports and summary (ZIP)")+download("investigation_cases.csv","Download investigation cases CSV"),
                    "Download before restarting the dashboard. Results expire after 30 minutes or cache eviction; original uploads are not saved.")
    return layout(month,"quick",body,ingestion,investigations,finance)
