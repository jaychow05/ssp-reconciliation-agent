"""Local opt-in Billing workspace. Draft/confirm/reconcile are explicit POSTs."""
import secrets
import csv
from io import StringIO
from urllib.parse import urlencode
from orchestration.dashboard import h, usd, tag, table, panel, layout, option, link
from orchestration.dashboard_ingestion import form, hidden, input_field, parse_form
from orchestration.billing_workspace import BillingWorkspace, MAX_INVOICE
from orchestration.registry import require

MAX_BODY=MAX_INVOICE+32768
COMMON={"csrf","month","partner","version","actor","confirm"}
EXTRA={"terms":{"invoice_type","contract_ref","notes"},"draft":set(),"confirm":{"notice_hash","reference"},
       "invoice":{"invoice_reference","invoice_type","issuer","recipient","net_media_revenue_usd"},"upload":set()}

def kind_picker():
    return '<label>Invoice type<select name="invoice_type" required><option value="">Choose type</option><option value="SSP_ISSUED">SSP-issued</option><option value="SELF_BILLING">DSP self-billing</option></select></label>'


def month_end_csv(source,month):
    """One partner-level reconciliation statement; unknown amounts remain blank."""
    report,_,unsynced=source.load(month)
    columns=("period_id","partner_id","partner","month","original_ssp_revenue_usd","original_dsp_revenue_usd",
             "original_net_gap_usd","approved_deductions_usd","approved_corrections_usd",
             "recorded_remaining_net_gap_usd","recorded_closed_revenue_usd","finance_status",
             "deduction_communication_status","invoice_status","billing_status","configuration_state",
             "analysis_run_id","analysis_sync_status")
    out=StringIO(newline="")
    writer=csv.DictWriter(out,fieldnames=columns)
    writer.writeheader()
    for p in report["partners"]:
        row={k:p.get(k) for k in columns}
        row["analysis_sync_status"]="UNSYNCED_RUNS" if unsynced else "IMPORTED"
        # Avoid spreadsheet formula injection in partner names/IDs.
        for key in ("period_id","partner_id","partner","analysis_run_id"):
            value=row[key]
            if isinstance(value,str) and value.lstrip().startswith(("=","+","-","@")): row[key]="'"+value
        writer.writerow(row)
    return out.getvalue()

def render_billing(source,month,partner,token,ingestion=False,investigations=False,notice=""):
    report,_,_=source.load(month)
    body='<form class="filters" method="get" action="/">'+hidden("view","billing")+input_field("month","Month",month,"month")+'<label>Partner<select name="partner" required>'+option("",partner,"Choose partner")+''.join(option(p["partner_id"],partner,p["partner"].title()) for p in report["partners"])+'</select></label><button>Load period</button></form>'
    body+=f'<p><a class="strong-link" href="/billing/export?{h(urlencode({"month":month}))}">Download month-end reconciliation CSV</a></p>'
    if notice: body+='<div class="alert">'+h(notice)+'</div>'
    body+=panel("Billing overview",table(["Partner","Finance","Closed revenue","Deduction","Communication","Invoice","Billing"],[
        [f'<a href="{link(month,"billing",p["partner_id"])}">{h(p["partner"])}</a>',tag(p["finance_status"]),
         h(usd(p["recorded_closed_revenue_usd"])),h(usd(p["approved_deductions_usd"])),tag(p["deduction_communication_status"] or "UNKNOWN"),
         tag(p["invoice_status"] or "UNKNOWN"),tag(p["billing_status"])] for p in report["partners"]]))
    if not partner: return layout(month,"billing",body,ingestion,investigations,True)
    ws=BillingWorkspace(source); p=ws.select(month,partner)
    if p["finance_status"]!="CLOSED":
        body+=panel("Billing blocked","Complete financial approval and close this partner period before creating or reconciling invoices.")
        return layout(month,"billing",body,ingestion,investigations,True)
    pid=p["period_id"]
    state,events,terms,version=ws.state(pid)
    def fields():
        return hidden("month",month)+hidden("partner",partner)+hidden("version",version)+input_field("actor","Your name",extra='maxlength="120"')+'<label><input name="confirm" type="checkbox" value="yes" required> Confirm synthetic billing action and review of source document</label>'
    def action(name,content,label,multipart=False):
        return form("/billing/"+name,token,fields()+content,label,multipart)
    if p["billing_status"]=="RECONCILED":
        body+=panel("Billing reconciled",h(usd(p["recorded_closed_revenue_usd"]))+" · Historical billing is read-only. Payment is not tracked.")
    else:
        try:
            scope=ws.scope(pid)
            if scope and terms is None:
                baseline,_,_=scope
                body+=panel("Confirm billing terms",h(baseline["contract_ref"])+action("terms",kind_picker()+input_field("contract_ref","Reviewed contract reference",baseline["contract_ref"])+input_field("notes","Contract review notes / evidence reference",extra='maxlength="2000"'),"Record immutable billing terms"),"Finance must confirm who issues the invoice; do not guess.")
            else:
                ctx=ws.service.get_context(pid); summary=ws.service.get_summary(pid)
                body+=panel("Invoice expectation",table(["Contract","Type","Issuer","Recipient","Expected net revenue"],[[h(ctx["contract_ref"]),h(ctx["invoice_type"]),h(ctx["expected_issuer"]),h(ctx["expected_recipient"]),h(usd(ctx["expected_revenue_usd"]))]]))
                comm=summary["deduction_communication_status"]
                content='<p>'+tag(comm)+' · '+h(usd(ctx["approved_deduction_usd"]))+'</p>'
                if comm=="PENDING":
                    content+=action("draft","","Generate deduction notice")
                if comm=="DRAFTED":
                    draft=next(e for e in reversed(events) if e["event_type"]=="NOTICE_DRAFTED")
                    content+='<p><strong>'+h(draft["details"]["subject"])+'</strong></p><p>'+h(draft["details"]["message"])+'</p>'
                    content+=action("confirm",hidden("notice_hash",draft["fingerprint"])+input_field("reference","Simulated communication reference",extra='maxlength="300"'),"Record simulated send")
                if comm=="NOT_REQUIRED": content+="No approved deductions to communicate."
                body+=panel("Deduction communication",content,"Draft generation does not send an email. Confirmation records a simulated send only.")
                if summary["invoice_status"]=="MISMATCH":
                    latest=next(e["details"] for e in reversed(events) if e["event_type"]=="INVOICE_MISMATCH")
                    body+=panel("Invoice discrepancy",h(usd(latest["invoice_discrepancy_usd"]))+" · "+h("; ".join(latest["mismatches"])),"Invoice minus closed revenue; request corrected invoice. Original closure unchanged.")
                if summary["invoice_check_ready"]:
                    body+=panel("Reconcile invoice",action("invoice",input_field("invoice_reference","Invoice reference",extra='maxlength="300"')+kind_picker()+input_field("issuer","Actual issuer")+input_field("recipient","Actual recipient")+input_field("net_media_revenue_usd","Actual net media revenue (USD)",extra='inputmode="decimal"'),"Record and reconcile invoice")+
                               action("upload",'<label>Structured invoice JSON<input type="file" name="report" accept=".json" required></label>',"Upload and reconcile JSON",True),
                               "Enter actual values from the document; do not substitute the expected revenue. No invoice is issued or emailed.")
                else: body+=panel("Invoice blocked","Confirm deduction communication first.")
        except (ValueError,KeyError,TypeError,OSError,ArithmeticError) as e:
            body+=panel("Billing blocked",h(str(e)) if isinstance(e,ValueError) else "Required contract or closure evidence is unavailable.")
    rows=[]
    if terms:
        rows.append(["Billing terms recorded",h(terms["actor"]),h(terms["contract_ref"]),h(terms["invoice_type"]+" · "+terms["notes"])])
    for e in events:
        d=e["details"]
        detail=d.get("invoice_reference",d.get("delivery_reference",d.get("subject","")))
        if d.get("status")=="MISMATCH": detail+=" · "+", ".join(d.get("mismatches",[]))
        rows.append([h(e["event_type"]),h(e["actor"]),h(e["created_at"]),h(detail)])
    body+=panel("Billing audit history",table(["Event","Actor","Reference / time","Details"],rows))
    return layout(month,"billing",body,ingestion,investigations,True)

def handle_post(source,route,token,content_type,data):
    fields,upload=parse_form(content_type,data,max_parts=14)
    require(secrets.compare_digest(fields.get("csrf",""),token),"Invalid session token")
    action=route.rsplit("/",1)[-1]
    require(action in EXTRA and set(fields)==COMMON|EXTRA[action],"Invalid billing fields")
    require(fields["confirm"]=="yes","Explicit confirmation required")
    require((upload is not None)==(action=="upload"),"Unexpected or missing file")
    result=BillingWorkspace(source).action(fields["month"],fields["partner"],fields["version"],action,fields["actor"],fields,upload)
    notice="Billing action recorded. Financial closure unchanged."
    if action in {"invoice","upload"}:
        notice="Invoice "+result["status"]+". Financial closure unchanged."
    return fields["month"],fields["partner"],notice
