"""Stage 10C HTML workflow, with explicit local-only mutation endpoints."""
from urllib.parse import urlencode
import secrets
import json
from decimal import Decimal, InvalidOperation

from orchestration.dashboard import h, layout, panel, table, tag, usd, link
from orchestration.dashboard_ingestion import hidden, input_field, select_field, form, parse_form, month_control
from orchestration.investigation_workspace import InvestigationWorkspace, Scope, EVIDENCE_TYPES
from orchestration.registry import require
from orchestration.storage import TRANSITIONS

ROUTES={"/investigation/review","/investigation/receive","/investigation/assess","/investigation/draft","/investigation/sent","/investigation/ai"}
MAX_BODY=8*1024*1024+65536


def metric_money(value):
    try:
        return usd(value) if value is not None and Decimal(str(value)).is_finite() else "Unknown"
    except (InvalidOperation,ValueError):
        return "Unknown"


def scope_fields(scope):
    return "".join(hidden(k,v) for k,v in (("month",scope.month),("case",scope.case_key),("version",scope.version),("run",scope.run_id)))


def area(name,label):
    return f'<label>{h(label)}<textarea name="{h(name)}" required maxlength="2000" rows="3"></textarea></label>'


def confirm(label):
    return f'<label class="confirm"><input type="checkbox" name="confirm" value="yes" required> {h(label)}</label>'


def actor():
    return input_field("actor","Reviewer / operator",extra='maxlength="120"')


def wrap(scope,route,token,fields,button,multipart=False):
    return form(route,token,scope_fields(scope)+fields,button,multipart)


def attachment_link(scope,event_id):
    return "/investigation/attachment?"+h(urlencode({"month":scope.month,"case":scope.case_key,"version":scope.version,"run":scope.run_id,"event":event_id}))


def render_investigations(source,month,case_key,token,jobs,ingestion=False,notice="",finance=False):
    ws=InvestigationWorkspace(source)
    report,_,unsynced=source.load(month)
    cases=report["case_queue"]
    body=month_control(month,"investigation")
    if notice:
        body+=f'<div class="alert" role="status">{h(notice)}</div>'
    body+='<div class="freshness">Operational case review only. Draft requests are not sent automatically; evidence receipts and assessments are not financial verification.</div>'
    if unsynced:
        body+=f'<div class="alert">{len(unsynced)} published run(s) await import. Sync before acting on affected cases.</div>'
    body+=panel("Investigation workspace",table(["Case","Anomaly","Gap","Review state","Next action"],[[f'<a class="strong-link" href="{link(month,"investigation",case=c["case_key"])}">{h(c["scoped_case_id"])}</a>',h(c["anomaly_type"]),h(usd(c["amount_usd"])),tag(c["state"]),h(c["next_action"])] for c in cases],"No current active analytical cases."))
    if not case_key:
        return layout(month,"investigation",body,ingestion=ingestion,investigations=True,finance=finance)
    row=next((c for c in cases if c["case_key"]==case_key),None)
    if row is None:
        return layout(month,"investigation",body+'<div class="alert">Case is no longer active. Use existing case history for historical observations.</div>',ingestion=ingestion,investigations=True,finance=finance)
    scope=Scope(month,case_key,row["version_sha256"],row["observation_run_id"])
    _,partner,obs,history=ws.current(scope)
    draft=obs["policy_draft"]
    context=draft["context"] if draft else None
    policy=draft["investigation"]["policy_investigation"] if draft else None
    actions=sorted(TRANSITIONS.get(row["state"],set()))
    body+=panel(row["scoped_case_id"],f'<div class="details"><p>{tag(row["state"])} · {h(usd(row["amount_usd"]))} · {h(row["ad_formats"])} · {h(row["start_date"])} – {h(row["end_date"])}</p><p>Case version <code>{h(scope.version)}</code></p><p>Observation run <code>{h(scope.run_id)}</code></p><p><a href="{link(month,"cases",case=case_key)}">View prior analytical observations</a></p></div>')
    enabled=True
    try:
        ws.guard(scope)
    except (OSError,ValueError,KeyError,TypeError) as exc:
        enabled=False
        body+=f'<div class="alert danger">Actions blocked: {h(str(exc))}. Refresh after correcting the source or syncing.</div>'
    if policy:
        metrics=draft["investigation"]["financial_metrics"]
        body+=panel("Deterministic policy investigation",f'<div class="details"><p>{h(policy["summary"])}</p><p><b>Impression gap:</b> {h(metrics["impression_gap"])} · <b>Volume effect:</b> {h(metric_money(metrics["volume_effect_usd"]))} · <b>Pricing effect:</b> {h(metric_money(metrics["pricing_effect_usd"]))}</p><p><b>Financial recommendation:</b> {h(policy["financial_recommendation"])}</p></div>'+
            table(["Finding","Classification","Evidence IDs"],[[h(f["statement"]),h(f["category"]),h(", ".join(f["evidence_ids"]))] for f in policy["findings"]])+
            table(["Hypothesis","Reasoning","Verification required"],[[h(f["cause"]),h(f["reasoning"]),h(f["verification_required"])] for f in policy["hypotheses"]])+
            table(["Priority","Owner","Required action"],[[h(a["priority"]),h(a["owner"]),h(a["action"])] for a in policy["recommended_actions"]]),"Hypotheses are not verified root causes.")
        missing=list(dict.fromkeys(context["missing_evidence"]+policy["missing_evidence"]))
        body+=panel("Evidence requirements",table(["Required evidence","Status"],[[h(x),tag("UNVERIFIED_REQUIREMENT")] for x in missing],"No specific evidence listed; this is not proof of verification."))
        body+=panel("Imported evidence references",table(["Evidence ID","Stored content"],[[h(e["evidence_id"]),f'<pre>{h(json.dumps(e,indent=2,ensure_ascii=False))}</pre>'] for e in context["evidence"]],"No imported supporting evidence."),"Only the existing synthetic policy context is supplied to optional AI.")
    else:
        body+='<div class="alert">Policy context unavailable. Obtain source reports and supporting evidence; AI is disabled for this case.</div>'
    if enabled and actions:
        fields=hidden("from_state",row["state"])+actor()+select_field("to_state","Next review state",[(a,a) for a in actions])+area("notes","Review notes")+confirm("Record this operational review transition.")
        body+=panel("Change review state",wrap(scope,"/investigation/review",token,fields,"Save review action"),"Uses existing Stage 9C state machine; not financial approval or proof that an email was sent.")
    body+=panel("Recorded review actions",table(["When UTC","Actor","From","To","Notes"],[[h(a["created_at"]),h(a["actor"]),tag(a["from_state"]),tag(a["to_state"]),h(a["notes"])] for a in reversed(history["actions"])],"No recorded review actions."))
    if enabled:
        fields=actor()+select_field("kind","Evidence type",[(x,x) for x in sorted(EVIDENCE_TYPES)])+input_field("reference","Source / message reference",extra='maxlength="300"')+area("notes","Evidence receipt notes")
        fields+='<label>Optional attachment (TXT, CSV or PDF)<input type="file" name="report" accept=".txt,.csv,.pdf"></label>'+confirm("This is synthetic evidence; receipt is not verification.")
        body+=panel("Record received evidence",wrap(scope,"/investigation/receive",token,fields,"Save unverified receipt",True),"Attachments are archived with hashes, not parsed or passed to AI. Limit 8 MiB.")
        body+=panel("Draft partner evidence request",wrap(scope,"/investigation/draft",token,confirm("Generate a draft only; do not send."),"Generate request draft"))
    events=ws.events(case_key)
    current=[e for e in events if e["version_sha256"]==scope.version]
    previous=[e for e in events if e["version_sha256"]!=scope.version]
    receipts=[]
    for e in current:
        p=e["payload"]
        if e["event_type"]!="EVIDENCE_RECEIVED": continue
        attachment=f'<a href="{attachment_link(scope,e["event_id"])}">{h(p["attachment_name"])} (download)</a><br><code>{h(p["attachment_sha256"])}</code>' if p.get("attachment_name") else "No attachment"
        assessments=[x["payload"] for x in current if x["event_type"]=="EVIDENCE_REVIEW" and x["payload"]["receipt_id"]==e["event_id"]]
        assessed=assessments[-1]["assessment"] if assessments else "NOT_ASSESSED"
        action=""
        if enabled:
            fields=hidden("receipt_id",e["event_id"])+actor()+select_field("assessment","Assessment",[(v,v) for v in ("REVIEWED_FOR_RELEVANCE","NEEDS_MORE_INFORMATION","NOT_RELEVANT")])+area("notes","Assessment notes")+confirm("Not financial verification.")
            action=wrap(scope,"/investigation/assess",token,fields,"Record assessment")
        receipts.append([h(e["created_at"]),h(p["kind"]),h(p["reference"]),h(p["actor"]),h(p["notes"]),attachment,tag("RECEIVED_UNVERIFIED"),tag(assessed),action])
    body+=panel("Evidence receipts",table(["Received UTC","Type","Reference","Actor","Notes","Attachment","Status","Assessment","Action"],receipts,"No unverified evidence receipts for this case version."))
    for e in reversed(current):
        p=e["payload"]
        if e["event_type"]!="REQUEST_DRAFT": continue
        sent=[x for x in current if x["event_type"]=="REQUEST_SENT_RECORDED" and x["payload"]["draft_id"]==e["event_id"]]
        text=f'<div class="details">{tag("SENT_RECORDED_BY_USER" if sent else "DRAFT_NOT_SENT")}<p><strong>{h(p["subject"])}</strong></p><pre>{h(p["body"])}</pre></div>'
        if enabled and not sent:
            fields=hidden("draft_id",e["event_id"])+actor()+input_field("reference","Actual external send reference",extra='maxlength="300"')+confirm("I sent the request outside this dashboard.")
            text+=wrap(scope,"/investigation/sent",token,fields,"Record external send")
        body+=panel("Partner communication draft",text,"Copy manually if appropriate. The dashboard never sends a message.")
    if enabled and context:
        body+=panel("Optional local AI investigation",f'<div class="details"><p>{h(jobs.status(scope))}</p><p><a href="{link(month,"investigation",case=case_key)}">Refresh AI status</a></p></div>'+
                    wrap(scope,"/investigation/ai",token,confirm("Run local qwen2.5:3b on the stored synthetic policy context."),"Generate AI draft"),"One background job at a time. Policy findings remain authoritative. Uploaded documents are not included.")
    for e in reversed(current):
        if e["event_type"]!="AI_DRAFT": continue
        p=e["payload"]
        body+=panel("Saved AI result — human review required",f'<div class="details">{tag(p["status"])}<p>{h(p["mode"])}</p><pre>{h(json.dumps(p["ai_draft"],ensure_ascii=False,indent=2))}</pre><p>{h(p.get("ai_error") or "")}</p></div>',"Advisory only. Failed Ollama calls preserve the policy fallback.")
    body+=panel("Operational activity",table(["When UTC","Event","Actor","Status / reference","Notes / assessment","Version"],[[h(e["created_at"]),tag(e["event_type"]),h(e["payload"].get("actor","System")),h(e["payload"].get("reference",e["payload"].get("status",""))),h(" · ".join(str(e["payload"][k]) for k in ("assessment","notes","draft_id","receipt_id") if k in e["payload"])),f'<code>{h(e["version_sha256"])}</code>'] for e in reversed(current)]))
    body+=panel("Previous case-version activity",table(["When UTC","Event","Reference","Recorded notes / subject","Version"],[[h(e["created_at"]),tag(e["event_type"]),h(e["payload"].get("reference",e["payload"].get("status",""))),h(e["payload"].get("notes",e["payload"].get("subject",""))),f'<code>{h(e["version_sha256"])}</code>'] for e in reversed(previous)],"No previous-version events."),"Historical receipts and drafts do not count as current evidence or communications.")
    return layout(month,"investigation",body,ingestion=ingestion,investigations=True,finance=finance)


def handle_post(source,route,token,content_type,data,jobs):
    require(route in ROUTES,"Unknown investigation action")
    fields,attachment=parse_form(content_type,data,max_parts=12,max_field_bytes=8192)
    require(secrets.compare_digest(fields.pop("csrf",""),token),"Invalid form token; refresh")
    require(fields.pop("confirm","")=="yes","Explicit confirmation required")
    scope=Scope(fields.pop("month",None),fields.pop("case",None),fields.pop("version",None),fields.pop("run",None)).validate()
    ws=InvestigationWorkspace(source)
    # Empty optional browser file input is not an attachment.
    if attachment==("",b""): attachment=None
    if route!="/investigation/receive":
        require(attachment is None,"Unexpected attachment")
    if route=="/investigation/review":
        require(set(fields)=={"from_state","to_state","actor","notes"},"Invalid review fields")
        result=ws.review(scope,fields["from_state"],fields["to_state"],fields["actor"],fields["notes"])
        notice="Review state updated: "+result["state"]+". No financial approval."
    elif route=="/investigation/receive":
        require(set(fields)=={"actor","kind","reference","notes"},"Invalid evidence fields")
        _,created=ws.receive(scope,fields["actor"],fields["kind"],fields["reference"],fields["notes"],attachment)
        notice="Evidence receipt saved — unverified." if created else "Duplicate receipt reused."
    elif route=="/investigation/assess":
        require(set(fields)=={"receipt_id","actor","assessment","notes"},"Invalid evidence assessment fields")
        ws.assess(scope,fields["receipt_id"],fields["actor"],fields["assessment"],fields["notes"])
        notice="Evidence assessment recorded; not financial verification."
    elif route=="/investigation/draft":
        require(not fields,"Invalid draft fields")
        _,created=ws.draft(scope)
        notice="Request draft saved; no email sent." if created else "Existing request draft reused; no email sent."
    elif route=="/investigation/sent":
        require(set(fields)=={"draft_id","actor","reference"},"Invalid sent fields")
        ws.record_sent(scope,fields["draft_id"],fields["actor"],fields["reference"])
        notice="External send recorded as reported by operator; no email sent by this dashboard."
    else:
        require(not fields,"Invalid AI request fields")
        jobs.start(ws,scope)
        notice="Local AI job started. Refresh the case to check its status."
    return scope.month,scope.case_key,notice
