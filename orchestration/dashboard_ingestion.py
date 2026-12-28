"""HTML forms for the opt-in local ingestion workspace; no JavaScript."""
from email import policy
from email.parser import BytesParser
from urllib.parse import parse_qs
import secrets

from orchestration.dashboard import h, layout, panel, table, option, tag, usd, number, link
from orchestration.ingestion import IngestionWorkspace, MAX_CSV
from orchestration.registry import SOURCES, BILLING_BASES, INVOICE_TYPES, LIABILITY_RULES, require, validate_month
from orchestration.preflight import preflight
from orchestration.financial_view import read_financial_views

MAX_BODY=MAX_CSV+32768


def input_field(name,label,value="",kind="text",extra=""):
    return f'<label>{h(label)}<input name="{h(name)}" type="{kind}" value="{h(value)}" required {extra}></label>'


def select_field(name,label,choices):
    return f'<label>{h(label)}<select name="{h(name)}" required><option value="">Choose…</option>'+''.join(option(v,"",label) for v,label in choices)+"</select></label>"


def hidden(name,value):
    return f'<input type="hidden" name="{h(name)}" value="{h(value)}">'


def form(route,token,inputs,button,multipart=False):
    encoding=' enctype="multipart/form-data"' if multipart else ""
    return f'<form class="filters ingestion-form" method="post" action="{route}"{encoding}>'+hidden("csrf",token)+inputs+f'<button type="submit">{h(button)}</button></form>'


def month_control(month,view):
    return f'<form class="filters" method="get" action="/">{hidden("view",view)}{input_field("month","Month",month,"month")}<button>Load month</button></form>'


def workspace(source):
    return IngestionWorkspace(source.root,source.config,source.finance)


def render_workspace(source,month,view,token,notice="",error=False,investigations=False,finance=False):
    ws=workspace(source)
    registry=ws.registry()
    body=month_control(month,view)
    if notice:
        body+=f'<div class="alert{" danger" if error else ""}" role="status">{h(notice)}</div>'
    body+='<div class="freshness">Synthetic CSV and USD only. Report activation changes configuration, never finance. Run Stage 9E with --sync after a registry change.</div>'
    if view=="registry":
        rows=[]
        for p in registry.partners.values():
            rules=p.rules
            rows.append([h(p.partner_id),h(p.canonical_partner),tag("ENABLED" if p.enabled else "DISABLED"),
                         h(", ".join(sorted(p.reports))),h(rules.contract_ref),h(str(rules.tolerance_pct)+"%"),
                         h(rules.billing_basis),h(rules.invoice_type),h(rules.ivt_liability)])
        body+=panel("Partner registry",table(["Partner ID","Name","Status","Months","Contract","Tolerance","Billing basis","Invoice type","IVT liability"],rows),"Finance approval is mandatory for every partner.")
        mapping=[]
        for p in registry.partners.values():
            for src,cfg in p.sources.items():
                mapping.append([h(p.partner_id),h(src),h(", ".join(cfg.aliases)),h(cfg.file_scope),
                    h(cfg.date_format),h(cfg.delivery_channel),h("; ".join(f"{k} → {v}" for k,v in cfg.column_map.items())),
                    h(p.reports.get(month,{}).get(src,"No job"))])
        body+=panel("Configured input mappings",table(["Partner","Source","Aliases","Scope","Date format","Delivery","Column mapping","Configured path"],mapping))
        options=[(p.partner_id,p.partner_id) for p in registry.partners.values()]
        inputs=input_field("partner","New partner ID","",extra='placeholder="DSP-DELTA" maxlength="64"')+input_field("name","Canonical partner name")+input_field("month","First reporting month",month,"month")
        inputs+=select_field("template","Source column mapping template",options)+input_field("ssp_alias","Alias in SSP report")+input_field("dsp_alias","Alias in DSP report")
        inputs+=input_field("contract","Contract reference")+input_field("tolerance","Tolerance (%)","5","number",'min="0" max="100" step="0.01"')
        inputs+=select_field("billing","Billing basis",[(v,v) for v in sorted(BILLING_BASES)])+select_field("invoice","Invoice type",[(v,v) for v in sorted(INVOICE_TYPES)])+select_field("liability","IVT liability",[(v,v) for v in sorted(LIABILITY_RULES)])
        inputs+='<label class="confirm"><input type="checkbox" name="confirm" value="yes" required> I confirm this synthetic partner, mappings and financial rules.</label>'
        body+=panel("Register a new synthetic partner",form("/ingestion/register",token,inputs,"Register partner"),"Copies only source-format mappings. Creates missing SSP/DSP jobs, not financial records. Existing rules are not editable here.")
    else:
        pf=preflight(source.root,registry,month)
        finance=read_financial_views(source.finance,registry.partners.values(),month)
        checks=[]
        for p in pf["partners"]:
            for src,c in p["report_checks"].items():
                checks.append([h(p["partner_id"]),h(src),tag(c["status"]),tag(finance[p["partner_id"]]["status"]),h(c.get("path")),h(number(c.get("records"))),h(usd(c.get("revenue_usd"))),h(c.get("error",""))])
        body+=panel("Current report readiness",table(["Partner","Source","Status","Finance","Configured file","Records","Revenue","Issue"],checks),f'{pf["ready"]} ready · {pf["blocked"]} blocked · {pf["no_job"]} no job. Validates current input files, not imported case totals.')
        choices=[(p.partner_id,p.partner_id) for p in registry.partners.values() if p.enabled and month in p.reports]
        if choices:
            inputs=hidden("month",month)+select_field("partner","Partner",choices)+select_field("source","Source",[(s,s) for s in SOURCES])
            inputs+='<label>CSV report (max 8 MiB)<input type="file" name="report" accept=".csv,text/csv" required></label>'
            body+=panel("Stage and validate a report",form("/ingestion/upload",token,inputs,"Validate upload",True),"For shared SSP input, select one dependent partner and upload the complete shared report. The existing file is not replaced.")
        rows=[]
        for r in ws.list_uploads(month):
            relative=f'data/synthetic/ingestion/uploads/{r["upload_id"]}/report.csv'
            active=all(registry.partners.get(k) and registry.partners[k].reports.get(month,{}).get(r["source"])==relative for k in r["partner_ids"])
            unchanged=r["original_sha256"]==r["sha256"]
            status="ACTIVE" if active else "IDENTICAL_CURRENT_AT_UPLOAD" if unchanged else "VALIDATED" if r["registry_sha256"]==registry.config_sha256 else "STALE_CONFIGURATION"
            action=""
            if not active and status=="VALIDATED" and not all(finance.get(k,{}).get("status")=="NOT_REGISTERED" for k in r["partner_ids"]):
                action="Blocked: ledger registered or unavailable"
            elif not active and status=="VALIDATED":
                action=form("/ingestion/activate",token,hidden("month",month)+hidden("upload_id",r["upload_id"])+'<label class="confirm"><input type="checkbox" required name="confirm" value="yes"> Confirm input revision</label>',"Activate")
            totals="<br>".join(h(x["partner_id"])+": "+h(usd(x["revenue_usd"]))+" / "+h(number(x["records"]))+" rows" for x in r["summaries"])
            rows.append([h(r["created_at"]),h(r["filename"]),h(r["source"]),h(", ".join(r["partner_ids"])),totals,tag(status),f'<code>{h(r["sha256"])}</code>',action])
        body+=panel("Validated uploads",table(["Uploaded UTC","Filename","Source","Affected partners","Validated totals","Status","SHA-256","Action"],rows),"Identical uploads are archived once. Activation is blocked for any affected ledger-registered period.")
        events=ws.events()
        body+=panel("Registry change history",table(["Time UTC","Action","Status","Scope","Before hash","After hash"],[[h(r["prepared_at"]),h(r["action"]),tag(r["status"]),h(r["details"]),f'<code>{h(r["before_sha256"])}</code>',f'<code>{h(r["after_sha256"])}</code>'] for r in events]),"All months; registry snapshots are retained.")
    return layout(month,view,body,ingestion=True,investigations=investigations,finance=finance)


def parse_form(content_type,data,max_parts=8,max_field_bytes=2048):
    require(isinstance(content_type,str) and "\r" not in content_type and "\n" not in content_type,"Invalid content type")
    if content_type.split(";")[0].strip().lower()=="application/x-www-form-urlencoded":
        fields=parse_qs(data.decode("utf-8"),strict_parsing=True,keep_blank_values=True,max_num_fields=16)
        require(all(len(v)==1 for v in fields.values()),"Duplicate form fields")
        return {k:v[0] for k,v in fields.items()},None
    require(content_type.lower().startswith("multipart/form-data;"),"Expected multipart form")
    message=BytesParser(policy=policy.default).parsebytes(b"Content-Type: "+content_type.encode("ascii")+b"\r\nMIME-Version: 1.0\r\n\r\n"+data)
    require(message.is_multipart() and not message.defects,"Malformed upload")
    fields={}
    upload=None
    parts=list(message.iter_parts())
    require(len(parts)<=max_parts,"Too many form parts")
    for part in parts:
        name=part.get_param("name",header="content-disposition")
        require(part.get_content_disposition()=="form-data" and name and not part.defects and not part.is_multipart(),"Malformed form part")
        require(part.get("Content-Transfer-Encoding") is None,"Unsupported form encoding")
        payload=part.get_payload(decode=True)
        filename=part.get_filename()
        if filename is not None:
            require(name=="report" and upload is None,"Unexpected file part")
            upload=(filename,payload)
        else:
            require(name not in fields and len(payload)<=max_field_bytes,"Duplicate or oversized field")
            fields[name]=payload.decode("utf-8")
    return fields,upload


def handle_post(source,route,token,content_type,data):
    fields,upload=parse_form(content_type,data)
    supplied=fields.pop("csrf","")
    require(secrets.compare_digest(supplied,token),"Invalid form token; refresh the page")
    month=validate_month(fields.get("month"))
    ws=workspace(source)
    if route=="/ingestion/upload":
        require(set(fields)=={"month","partner","source"} and upload is not None,"Choose a report, partner and source")
        row,created=ws.stage(fields["partner"],month,fields["source"],*upload)
        msg=("Validated and staged." if created else "Duplicate upload: existing validated revision reused.")+" Original input and financial records unchanged."
        return month,"ingestion",msg
    require(fields.pop("confirm","")=="yes" and upload is None,"Explicit confirmation required")
    if route=="/ingestion/activate":
        require(set(fields)=={"month","upload_id"},"Invalid activation fields")
        require(ws.read_upload(fields["upload_id"])["month"]==month,"Upload month mismatch")
        result=ws.activate(fields["upload_id"])
        return month,"ingestion",f'Activation result: {result["status"]}. Run incremental processing with --sync after a committed change.'
    require(route=="/ingestion/register","Unknown action")
    result=ws.register(fields)
    return month,"registry",f'Partner registration: {result["status"]}. Upload both configured reports before reconciliation.'
