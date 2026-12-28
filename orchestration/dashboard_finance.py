"""Opt-in local forms for synthetic financial approval and closure."""
import secrets
from orchestration.dashboard import h, usd, tag, table, panel, layout, option
from orchestration.dashboard_ingestion import form, hidden, input_field, parse_form
from orchestration.finance_workspace import FinanceWorkspace, MAX_PROOF
from orchestration.registry import require
from finance.ledger import from_cents

MAX_BODY=MAX_PROOF+32768

def render_finance(source,month,partner,token,ingestion=False,investigations=False,notice=""):
    report,_,unsynced=source.load(month)
    body='<form class="filters" method="get" action="/">'+hidden("view","finance")+input_field("month","Month",month,"month")+'<label>Partner<select name="partner" required>'+option("",partner,"Choose partner")+''.join(option(p["partner_id"],partner,p["partner"].title()) for p in report["partners"])+'</select></label><button>Load period</button></form>'
    if notice: body+='<div class="alert">'+h(notice)+'</div>'
    body+=panel("Financial periods",table(["Partner","Original SSP","Original DSP","Remaining ledger gap","Closed revenue","Status"],[
        [h(p["partner"]),h(usd(p["original_ssp_revenue_usd"])),h(usd(p["original_dsp_revenue_usd"])),h(usd(p["recorded_remaining_net_gap_usd"])),h(usd(p["recorded_closed_revenue_usd"])),tag(p["finance_status"])] for p in report["partners"]]))
    if not partner: return layout(month,"finance",body,ingestion,investigations,True)
    ws=FinanceWorkspace(source); p,queue,_=ws.select(month,partner)
    state,version=ws.state(p["period_id"])
    def fields(action, target=""):
        return hidden("month",month)+hidden("partner",partner)+hidden("version",p["analysis_run_id"] if action=="register" else version)+hidden("target",target)+input_field("actor","Your name",extra='maxlength="120"')+input_field("notes","Decision / evidence notes",extra='maxlength="2000"')+'<label><input type="checkbox" name="confirm" value="yes" required> Confirm synthetic action and review of supporting information, including applicable contract for approval</label>'
    if state["closure"] or p["finance_status"]=="CLOSED":
        body+=panel("Closed period",h(usd(p["recorded_closed_revenue_usd"]))+" · Immutable historical closure. No financial actions available.")
    elif unsynced or p["configuration_state"]!="CURRENT" or p["job_status"]!="COMPLETED":
        body+=panel("Blocked","Sync current analysis before using Finance.")
    elif not state["period"]:
        body+=panel("Register for Finance",table(["Case","Discrepancy","Review state"],[[h(c["scoped_case_id"]),h(usd(c["amount_usd"])),tag(c["state"])] for c in queue]),
                    "All active cases must request Finance review. Only fully covered positive DSP correction cases qualify.")
        if queue and all(c["state"]=="FINANCE_REVIEW_REQUESTED" for c in queue) and p["finance_status"]=="NOT_REGISTERED":
            body+=form("/finance/register",token,fields("register"),"Register immutable baseline")
    else:
        try: b=ws.baseline(state)
        except ValueError:
            body+=panel("Historical ledger","Legacy financial records are read-only in this workspace.")
        else:
            body+=panel("Registered contract",h(b["contract_ref"]),"Human reviewer must confirm contract-specific acceptance; report consistency does not establish liability.")
            body+=panel("Financial balances",table(["Original gap","Approved corrections","Remaining gap","Pending adjustments"],[[h(usd(p["original_net_gap_usd"])),h(usd(p["approved_corrections_usd"])),h(usd(p["recorded_remaining_net_gap_usd"])),h(p["pending_adjustment_count"])]]))
            for c in b["cases"]:
                active=[a for a in state["adjustments"] if a["case_id"]==c["case_id"] and a["status"]!="REJECTED"]
                content=h(c["description"])+" · "+h(usd(from_cents(c["gap_cents"])))+" · "+h(", ".join(k[0]+" "+k[2] for k in c["scope"]))
                if not active:
                    receipt_options=option("","","Upload new revised CSV")+''.join(option(e["event_id"],"",e["payload"]["reference"]+" — "+e["payload"]["attachment_name"]) for e in ws.receipts(c))
                    content+=form("/finance/propose",token,fields("propose",c["case_id"])+
                        '<label>Evidence receipt<select name="receipt">'+receipt_options+'</select></label><label>Partner claim reference (required for new upload)<input name="reference" maxlength="300"></label><label>Full case-specific revised DSP CSV<input type="file" name="report" accept=".csv"></label>',
                        "Propose full correction",True)
                for a in active:
                    content+='<p>'+tag(a["status"])+' '+h(usd(from_cents(a["amount_cents"])))+' · Proposed by '+h(a["proposed_by"])+' · Verified by '+h(a["verified_by"])+' · Approved by '+h(a["approved_by"])+'</p>'
                    content+='<p>Evidence: '+h(a["evidence_ref"])+' · Verification: '+h(a["verification_ref"])+'</p>'
                    for action,label in (("verify","Verify revised report"),("approve","Approve correction"),("reject","Reject adjustment")):
                        if (action=="verify" and a["status"]=="PROPOSED") or (action=="approve" and a["status"]=="VERIFIED") or (action=="reject" and a["status"] in {"PROPOSED","VERIFIED"}):
                            content+=form("/finance/"+action,token,fields(action,a["adjustment_id"]),label)
                body+=panel(c["description"],content)
            ready=all(any(a["case_id"]==c["case_id"] and a["status"]=="APPROVED" for a in state["adjustments"]) for c in b["cases"]) and not any(a["status"] in {"PROPOSED","VERIFIED"} for a in state["adjustments"])
            body+=panel("Month-end closure",form("/finance/close",token,fields("close"),"Close period permanently") if ready else "Blocked until every case is balanced by approved adjustments and no pending adjustments remain.","Closure rechecks original reports, evidence and approval decisions.")
    body+=panel("Financial activity",table(["Event","Actor","Date","Record"],[[h(a["event_type"]),h(a["actor"]),h(a["created_at"]),h(a["entity_id"])] for a in state["audits"]]))
    return layout(month,"finance",body,ingestion,investigations,True)

def handle_post(source,route,token,content_type,data):
    fields,upload=parse_form(content_type,data,max_parts=12)
    require(secrets.compare_digest(fields.get("csrf",""),token),"Invalid session token")
    action=route.rsplit("/",1)[-1]
    common={"csrf","month","partner","version","target","actor","notes","confirm"}
    require(set(fields)==(common|{"receipt","reference"} if action=="propose" else common),"Unexpected or missing form fields")
    require(fields["confirm"]=="yes","Explicit confirmation required")
    ws=FinanceWorkspace(source)
    month,partner=fields["month"],fields["partner"]
    if action=="register":
        require(upload is None,"Unexpected upload")
        ws.register(month,partner,fields["version"],fields["actor"],fields["notes"])
    else:
        require(action=="propose" or upload is None,"Unexpected upload")
        ws.action(month,partner,fields["version"],action,fields["actor"],fields["notes"],fields["target"],upload,fields.get("receipt",""),fields.get("reference",""))
    return month,partner,"Financial action recorded. Inspect current status and audit history."
