"""Stage 10A: local, read-only operational dashboard for synthetic reconciliation."""
from dataclasses import dataclass
from decimal import Decimal
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit, quote
import re
import sqlite3
import secrets
import csv

from orchestration.portfolio_reporting import build_portfolio, ReadOnlyStore, PRIORITIES
from orchestration.registry import PartnerRegistry, validate_month
from orchestration.storage import RUN_PATTERN

CSS = Path(__file__).with_name("dashboard.css")
CASE_KEY = re.compile(r"CASE-[0-9a-f]{64}")
VIEWS = {"overview": "Overview", "partners": "Partners", "cases": "Investigations",
         "evidence": "Evidence", "history": "Run history", "registry": "Partner registry", "quick": "Quick reconciliation", "ingestion": "Report intake", "investigation": "Case workspace", "finance": "Finance workspace", "billing": "Billing workspace"}
HEADERS = {
    "Cache-Control": "no-store",
    "Content-Security-Policy": "default-src 'none'; style-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin",
}


@dataclass(frozen=True)
class DashboardSource:
    root: Path
    config: Path
    store: Path
    finance: Path

    def load(self, month):
        registry = PartnerRegistry.load(self.config)
        report = build_portfolio(self.store, self.finance, registry, month)
        history = ReadOnlyStore(self.store).history(month)
        # Only named, published folders are considered; not incomplete staging dirs.
        parent = self.root / "data/processed/stage9/runs" / month
        published = {p.name for p in parent.iterdir() if p.is_dir() and RUN_PATTERN.fullmatch(p.name)} if parent.is_dir() else set()
        imported = {r["run_id"] for r in history}
        return report, history, sorted(published - imported)


def h(value):
    return escape(str(value) if value is not None else "Unknown", quote=True)


def usd(value):
    if value is None:
        return "Unknown"
    d = Decimal(str(value))
    if not d.is_finite():
        raise ValueError("Invalid amount")
    return ("−" if d < 0 else "") + f"${abs(d):,.2f}"


def number(value):
    return "Unknown" if value is None else f"{int(value):,}"


def pct(value):
    return "Unknown" if value is None else f"{Decimal(str(value)):.2f}%"


def words(value):
    return str(value).replace("_", " ").title() if value is not None else "Unknown"


def tag(value):
    palette = {"P0":"danger","P1":"warn","P2":"blue","P3":"neutral","NONE":"good",
               "CLOSED":"good","MATCHED":"good","RECONCILED":"good","COMPLETED":"good",
               "OPEN":"warn","IN_REVIEW":"blue","UNAVAILABLE":"danger","MISMATCH":"danger",
               "FAILED":"danger","BLOCKED":"danger","NOT_REGISTERED":"neutral"}
    return f'<span class="pill {palette.get(value, "neutral")}">{h(value if value in PRIORITIES and value != "NONE" else "No action" if value == "NONE" else words(value))}</span>'


def link(month, view="overview", partner="", priority="", case=""):
    args = {"month": month, "view": view}
    for name, val in (("partner", partner), ("priority", priority), ("case", case)):
        if val:
            args[name] = val
    return "/?" + h(urlencode(args))


def table(headers, rows, empty="No records in this selection."):
    if not rows:
        return f'<div class="empty">{h(empty)}</div>'
    return '<div class="table-wrap"><table><thead><tr>' + "".join(f'<th scope="col">{h(x)}</th>' for x in headers) + '</tr></thead><tbody>' + "".join(
        '<tr>' + "".join(f'<td>{cell}</td>' for cell in row) + '</tr>' for row in rows) + '</tbody></table></div>'


def panel(title, content, note=""):
    return f'<section class="panel"><div class="panel-head"><h2>{h(title)}</h2>{f"<p>{h(note)}</p>" if note else ""}</div>{content}</section>'


def metric(label, value, note="", tone=""):
    return f'<article class="metric {tone}"><p>{h(label)}</p><strong>{h(value)}</strong><small>{h(note)}</small></article>'


def option(value, selected, label=None):
    return f'<option value="{h(value)}"{" selected" if value == selected else ""}>{h(label if label is not None else value)}</option>'


def layout(month, view, content, ingestion=False, investigations=False, finance=False):
    # Reconcile collapsible sidebar: preserve the original feature gates.
    primary_keys = ("overview", "quick")
    nav_items = {}
    for k, v in VIEWS.items():
        if k in {"registry","ingestion","quick"} and not ingestion:
            continue
        if k=="investigation" and not investigations:
            continue
        if k in {"finance","billing"} and not finance:
            continue
        active = " active" if view == k else ""
        current = ' aria-current="page"' if view == k else ""
        nav_items[k] = f'<a class="nav{active}" href="{link(month,k)}"{current}>{h(v)}</a>'
    nav = "".join(nav_items[k] for k in primary_keys if k in nav_items)
    other_keys = [k for k in nav_items if k not in primary_keys]
    if other_keys:
        opened = " open" if view in other_keys else ""
        selected = " has-current" if view in other_keys else ""
        other_links = "".join(nav_items[k] for k in other_keys)
        nav += (
            f'<details class="nav-other{selected}"{opened}>'
            '<summary class="nav nav-toggle">Other<span class="nav-chevron" aria-hidden="true"></span></summary>'
            f'<div class="nav-other-links">{other_links}</div></details>'
        )
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>SSP Reconciliation | {h(VIEWS.get(view, "Dashboard"))}</title>
<link rel="stylesheet" href="/dashboard.css"></head><body>
<aside><a class="brand" href="{link(month)}"><span class="brand-icon">R</span><span>Reconcile<span class="brand-sub">SSP workspace</span></span></a>
<nav aria-label="Workspace">{nav}</nav><div class="side-bottom"><span class="dot"></span> Local · {'Finance enabled' if finance else 'workflows enabled' if investigations else 'intake enabled' if ingestion else 'read-only'}<br><small>Synthetic data only</small></div></aside>
<main><header><div><p class="eyebrow">RECONCILIATION / {h(month)}</p><h1>{h(VIEWS.get(view, "Dashboard"))}</h1></div>
<span class="environment">Synthetic · USD</span></header>{content}
<footer>{'Synthetic financial and billing actions require explicit review; no external sends or payment actions.' if finance else 'Financial approvals, invoices and ledger records cannot be changed from this dashboard.'}</footer></main></body></html>"""


def filters(report, view, partner, priority):
    options = option("",partner,"All partners") + "".join(option(p["partner_id"],partner,p["partner"].title()) for p in sorted(report["partners"], key=lambda p:p["partner_id"]))
    priorities = option("",priority,"All priorities") + "".join(option(p,priority,"No action" if p=="NONE" else p) for p in PRIORITIES)
    return f'<form class="filters" action="/" method="get"><input type="hidden" name="view" value="{h(view)}"><label>Month<input name="month" type="month" value="{h(report["month"])}" required></label><label>Partner<select name="partner">{options}</select></label><label>Priority<select name="priority">{priorities}</select></label><button type="submit">Apply / refresh</button><a href="{link(report["month"],view)}">Reset filters</a></form>'


def partner_rows(partners, month):
    return [[f'<a class="strong-link" href="{link(month,"partners",p["partner_id"])}">{h(p["partner"].title())}</a>',
             tag(p["priority"]), tag(p["job_status"]), h(usd(p["original_ssp_revenue_usd"])),
             h(usd(p["original_dsp_revenue_usd"])), h(usd(p["original_net_gap_usd"])), h(usd(p["original_absolute_row_gap_usd"])), h(pct(p["original_gap_pct"])),
             tag(p["finance_status"]), h(p["next_action"])] for p in partners]


def finance_rows(partners):
    return [[h(p["partner"].title()), h(usd(p["provisional_net_gap_usd"])), h(usd(p["recorded_remaining_net_gap_usd"])),
             h(usd(p["recorded_closed_revenue_usd"])), h(usd(p["approved_deductions_usd"])),
             h(usd(p["approved_corrections_usd"])), tag(p["invoice_status"]), tag(p["billing_status"])] for p in partners]


def case_rows(cases, month, partner="", priority=""):
    return [[f'<a class="strong-link" href="{link(month,"cases",partner,priority,c["case_key"])}">{h(c["scoped_case_id"])}</a>',
             h(c["anomaly_type"]), h(c["start_date"])+" – "+h(c["end_date"]), h(usd(c["amount_usd"])),
             tag(c["state"]), h(c["missing_evidence_count"]), h(c["owner"]), h(c["next_action"])] for c in cases]


def render_dashboard(source, month, view="overview", partner="", priority="", case="", ingestion=False, investigations=False, finance=False):
    report, history, unsynced = source.load(month)
    if partner and partner not in {p["partner_id"] for p in report["partners"]}:
        raise ValueError("Unknown partner filter")
    rows = [p for p in report["partners"] if (not partner or p["partner_id"]==partner) and (not priority or p["priority"]==priority)]
    periods = {p["period_id"] for p in rows}
    cases = [c for c in report["case_queue"] if c["period_id"] in periods]
    evidence = [e for e in report["evidence_queue"] if e["period_id"] in periods]
    t, c = report["totals"], report["coverage"]
    body = filters(report,view,partner,priority)
    body += f'<div class="freshness">Snapshot generated {h(report["generated_at"])} · {number(c["analyzed"])} / {number(c["periods"])} periods analyzed. Source files are not rechecked here.</div>'
    if not c["periods"]:
        body += '<div class="alert">No configured or imported periods for this month.</div>'
    if c["unknown_exposure_periods"] or report["priorities"]["P0"] or c["analyzed"] != c["periods"]:
        body += f'<div class="alert danger"><strong>Review required.</strong> {number(report["priorities"]["P0"])} P0 blockers; {number(c["unknown_exposure_periods"])} periods with unknown exposure. Known totals may be incomplete.</div>'
    if unsynced:
        body += f'<div class="alert"><strong>{len(unsynced)} published run(s) not imported.</strong> Dashboard may be stale. Sync through Stage 9C before relying on this view.</div>'
    if view == "overview":
        body += '<h2 class="section-title">Portfolio totals <small>All partners · unaffected by filters</small></h2><div class="metrics">' + "".join([
            metric("SSP reported revenue",usd(t["original_ssp_revenue_usd"]),"Latest completed analyses"),
            metric("DSP reported revenue",usd(t["original_dsp_revenue_usd"]),"Latest completed analyses"),
            metric("Original net discrepancy",usd(t["original_net_gap_usd"]),"SSP minus DSP · before adjustments","amber"),
            metric("Recorded closed revenue",usd(t["recorded_closed_revenue_usd"]),"Authoritative readable ledger","green"),
            metric("Provisional unregistered gap",usd(t["provisional_unregistered_net_gap_usd"]),"Not approved or final","amber"),
            metric("Open ledger net gap",usd(t["recorded_open_ledger_net_gap_usd"]),"Recorded open periods only"),
            metric("Active investigation cases",number(c["active_case_count"]),"Analytical cases, not approvals"),
            metric("Billing reconciled",f'{c["billing_reconciled"]} / {c["closed"]}',"Closed periods with billing reconciled"),
        ])+'</div>'
        body += '<div class="two-col">'
        priority_cards = "".join(f'<a class="priority-row" href="{link(month,"partners",priority=p)}">{tag(p)}<span>{h(label)}</span><b>{number(report["priorities"][p])}</b></a>' for p,label in [("P0","Blockers"),("P1","Investigate / finance"),("P2","Discrepancy review"),("P3","Matched, review contract"),("NONE","No current action")])
        body += panel("Action priorities",priority_cards,"All partner periods")
        amounts=[abs(Decimal(str(p["original_net_gap_usd"]))) for p in rows if p["original_net_gap_usd"] is not None]
        maximum=max(amounts,default=Decimal(0)) or Decimal(1)
        bars=[]
        for p in rows:
            val=p["original_net_gap_usd"]
            bar=f'<progress aria-label="Absolute net gap" max="100" value="{h(abs(Decimal(str(val)))/maximum*100)}"></progress>' if val is not None else ''
            bars.append(f'<div class="gap-row"><div><span>{h(p["partner"].title())}</span><b>{h(usd(val))}</b></div>{bar}</div>')
        body += panel("Original gap by partner","".join(bars) or '<div class="empty">No partners match filters.</div>',"Bar length = absolute net gap; signed amount shown. Selected partners.")+'</div>'
        body += panel("Partner action queue",table(["Partner","Priority","Analysis","SSP revenue","DSP revenue","Net gap","Absolute row gap","Gap %","Finance","Next action"],partner_rows(rows,month)),"Sorted by Stage 9D priority. Tolerance is not financial approval.")
    elif view == "partners":
        body += panel("Source reconciliation",table(["Partner","Priority","Analysis","SSP revenue","DSP revenue","Net gap","Absolute row gap","Gap %","Finance","Next action"],partner_rows(rows,month)))
        body += panel("Financial and billing position",table(["Partner","Provisional gap","Ledger residual","Closed revenue","Approved IVT","Approved correction","Invoice","Billing"],finance_rows(rows)),"Unknown / not applicable ledger amounts are never treated as zero.")
        body += panel("Pending adjustments and review coverage",table(["Partner","Pending IVT","Pending correction","Pending adjustments","Active cases","Held / historical cases"],[[h(p["partner"].title()),h(usd(p["pending_deductions_usd"])),h(usd(p["pending_corrections_usd"])),h(number(p["pending_adjustment_count"])),h(number(p["active_cases"])),h(number(p["held_or_historical_cases"]))] for p in rows]),"Pending amounts are not approved deductions or recoveries.")
        body += panel("Impression discrepancies and provenance",table(["Partner","Absolute impression gap","Missing records","Configuration","Analysis run","Closed baseline"],[[h(p["partner"].title()),h(number(p["absolute_impression_gap"])),h(number(p["missing_records"])),tag(p["configuration_state"]),f'<code>{h(p["analysis_run_id"])}</code>',h("Matches" if p["closed_baseline_match"] is True else "Mismatch" if p["closed_baseline_match"] is False else "Not applicable")] for p in rows]))
    elif view == "cases":
        body += panel("Active investigation queue",table(["Case","Anomaly","Period","Net gap","Review state","Evidence gaps","Owner","Next action"],case_rows(cases,month,partner,priority)),"Held or historical cases are excluded from the active queue.")
        if case:
            selected=next((x for x in cases if x["case_key"]==case),None)
            if selected is None:
                body += '<div class="alert">Case is not in the current active selection. Refresh the queue.</div>'
            else:
                hist=ReadOnlyStore(source.store).case_history(case)
                if investigations:
                    body += f'<p><a class="strong-link" href="{link(month,"investigation",case=case)}">Open case workspace →</a></p>'
                body += panel(selected["scoped_case_id"],f'<div class="details"><p>Case key <code>{h(case)}</code></p><p>Selected version <code>{h(selected["version_sha256"])}</code></p><p>{h(selected["anomaly_type"])} · {h(selected["ad_formats"])} · {h(usd(selected["amount_usd"]))}</p></div>'+table(["Evidence required","Status"],[[h(e["evidence_needed"]),h(words(e["status"]))] for e in evidence if e["case_key"]==case],"No listed evidence requirements; this is not verification."))
                body += panel("Recorded review actions",table(["When (UTC)","Actor","From","To","Notes"],[[h(a["created_at"]),h(a["actor"]),tag(a["from_state"]),tag(a["to_state"]),h(a["notes"])] for a in reversed(hist["actions"])],"No recorded review actions."))
                body += panel("Case observation history",table(["Run ID","Version","Disposition"],[[f'<code>{h(a["run_id"])}</code>',f'<code>{h(a["version_sha256"])}</code>',tag(a["disposition"])] for a in reversed(hist["observations"])]),"Historical observations may differ from the selected current version.")
    elif view == "evidence":
        body += panel("Evidence requirements",table(["Case","Required evidence","Review state","Evidence status","Actual request sent","Owner"],[[f'<a href="{link(month,"cases",partner,priority,e["case_key"])}">{h(e["scoped_case_id"])}</a>',h(e["evidence_needed"]),tag(e["case_state"]),tag(e["status"]),h(e["actual_request_sent"]),h(e["owner"])] for e in evidence]),"These are draft requirements, not verified evidence or sent emails.")
    elif view == "history":
        body += panel("Imported runs",table(["Run ID","Imported at (UTC)","Manifest SHA-256"],[[f'<code>{h(r["run_id"])}</code>',h(r["imported_at"]),f'<code>{h(r["manifest_sha256"])}</code>'] for r in reversed(history)]),"All runs for selected month; partner and priority filters do not apply.")
        body += panel("Published runs awaiting import",table(["Run ID"],[[f'<code>{h(r)}</code>'] for r in reversed(unsynced)],"No unimported published runs detected."))
    return layout(month,view,body,ingestion=ingestion,investigations=investigations,finance=finance)


def parse_query(query, default_month):
    args = parse_qs(query, keep_blank_values=True, strict_parsing=True, max_num_fields=5)
    allowed = {"month","view","partner","priority","case"}
    if set(args)-allowed or any(len(x)!=1 for x in args.values()):
        raise ValueError("Invalid query")
    values = {k:v[0] for k,v in args.items()}
    month=validate_month(values.get("month",default_month))
    view=values.get("view","overview")
    partner=values.get("partner","")
    priority=values.get("priority","")
    case=values.get("case","")
    if view not in VIEWS or (priority and priority not in PRIORITIES) or (case and (view not in {"cases","investigation"} or not CASE_KEY.fullmatch(case))) or len(partner)>128:
        raise ValueError("Invalid selection")
    return month, view, partner, priority, case


def handler_for(source, default_month, enable_ingestion=False, enable_investigations=False, enable_finance=False):
    token=secrets.token_urlsafe(32)
    jobs=None
    quick_cache=None
    if enable_ingestion:
        from orchestration.quick_reconciliation import QuickCache
        quick_cache=QuickCache()
    if enable_investigations:
        from orchestration.investigation_workspace import AIJobs
        jobs=AIJobs()
    class Handler(BaseHTTPRequestHandler):
        def send_content(self, status, content, mime="text/html; charset=utf-8"):
            data=content.encode("utf-8")
            self.send_response(status)
            for k,v in HEADERS.items():
                self.send_header(k,v)
            self.send_header("Content-Type",mime)
            self.send_header("Content-Length",str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            port=self.server.server_address[1]
            if self.headers.get_all("Host") not in ([f"127.0.0.1:{port}"],[f"localhost:{port}"]) or self.headers.get("Sec-Fetch-Site") == "cross-site":
                self.send_content(403,"Forbidden","text/plain; charset=utf-8")
                return
            if len(self.path)>2048:
                self.send_content(414,"Request too long","text/plain; charset=utf-8")
                return
            try:
                url=urlsplit(self.path)
                if url.scheme or url.netloc or url.fragment:
                    raise ValueError("Invalid URL")
                if url.path=="/dashboard.css" and not url.query:
                    self.send_content(200,CSS.read_text(encoding="utf-8"),"text/css; charset=utf-8")
                    return
                if url.path=="/quick/download" and enable_ingestion:
                    args=parse_qs(url.query,strict_parsing=True,max_num_fields=2)
                    if set(args)!={"id","file"} or any(len(v)!=1 for v in args.values()):
                        raise ValueError("Invalid report selection")
                    try:
                        filename=args["file"][0]
                        files=quick_cache.get(args["id"][0])["files"]
                        if filename not in files: raise ValueError("Unknown report")
                        data=files[filename]
                    except (ValueError,KeyError):
                        self.send_content(404,"Report expired or unavailable","text/plain; charset=utf-8")
                        return
                    self.send_response(200)
                    for k,v in HEADERS.items(): self.send_header(k,v)
                    self.send_header("Content-Type","application/zip" if filename.endswith(".zip") else "text/csv; charset=utf-8" if filename.endswith(".csv") else "application/json")
                    self.send_header("Content-Disposition",f'attachment; filename="{filename}"')
                    self.send_header("Content-Length",str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if url.path=="/billing/export" and enable_finance:
                    args=parse_qs(url.query,strict_parsing=True,max_num_fields=1)
                    if set(args)!={"month"} or len(args["month"])!=1:
                        raise ValueError("Invalid billing export selection")
                    month=validate_month(args["month"][0])
                    try:
                        from orchestration.dashboard_billing import month_end_csv
                        data=month_end_csv(source,month).encode("utf-8-sig")
                    except (ValueError,KeyError,TypeError,OSError,ArithmeticError,sqlite3.Error,csv.Error):
                        self.send_content(503,"Export unavailable","text/plain; charset=utf-8")
                        return
                    self.send_response(200)
                    for k,v in HEADERS.items(): self.send_header(k,v)
                    self.send_header("Content-Type","text/csv; charset=utf-8")
                    self.send_header("Content-Disposition",f'attachment; filename="month_end_reconciliation_{month}.csv"')
                    self.send_header("Content-Length",str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if url.path=="/investigation/attachment" and enable_investigations:
                    from orchestration.investigation_workspace import InvestigationWorkspace,Scope
                    args=parse_qs(url.query,strict_parsing=True,max_num_fields=5)
                    if set(args)!={"month","case","version","run","event"} or any(len(v)!=1 for v in args.values()):
                        raise ValueError("Invalid attachment selection")
                    try:
                        filename,data=InvestigationWorkspace(source).attachment(Scope(*(args[k][0] for k in ("month","case","version","run"))),args["event"][0])
                    except (ValueError,KeyError,TypeError,OSError,ArithmeticError,sqlite3.Error):
                        self.send_content(404,"Attachment unavailable","text/plain; charset=utf-8")
                        return
                    self.send_response(200)
                    for k,v in HEADERS.items(): self.send_header(k,v)
                    self.send_header("Content-Type","application/octet-stream")
                    self.send_header("Content-Disposition","attachment; filename*=UTF-8''"+quote(filename,safe=""))
                    self.send_header("Content-Length",str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                if url.path!="/":
                    self.send_content(404,"Not found","text/plain; charset=utf-8")
                    return
                params=parse_query(url.query,default_month)
            except ValueError:
                self.send_content(400,"Invalid dashboard request","text/plain; charset=utf-8")
                return
            try:
                if params[1]=="quick":
                    if not enable_ingestion:
                        self.send_content(404,"Quick reconciliation is not enabled","text/plain; charset=utf-8")
                        return
                    from orchestration.dashboard_quick import render_quick
                    self.send_content(200,render_quick(params[0],token,enable_ingestion,enable_investigations,enable_finance))
                elif params[1]=="billing":
                    if not enable_finance:
                        self.send_content(404,"Billing workspace is not enabled","text/plain; charset=utf-8")
                        return
                    from orchestration.dashboard_billing import render_billing
                    self.send_content(200,render_billing(source,params[0],params[2],token,enable_ingestion,enable_investigations))
                elif params[1]=="finance":
                    if not enable_finance:
                        self.send_content(404,"Finance workspace is not enabled","text/plain; charset=utf-8")
                        return
                    from orchestration.dashboard_finance import render_finance
                    self.send_content(200,render_finance(source,params[0],params[2],token,enable_ingestion,enable_investigations))
                elif params[1] in {"registry","ingestion"}:
                    if not enable_ingestion:
                        self.send_content(404,"Ingestion is not enabled","text/plain; charset=utf-8")
                        return
                    from orchestration.dashboard_ingestion import render_workspace
                    self.send_content(200,render_workspace(source,params[0],params[1],token,investigations=enable_investigations,finance=enable_finance))
                elif params[1]=="investigation":
                    if not enable_investigations:
                        self.send_content(404,"Investigation workspace is not enabled","text/plain; charset=utf-8")
                        return
                    from orchestration.dashboard_investigations import render_investigations
                    self.send_content(200,render_investigations(source,params[0],params[4],token,jobs,enable_ingestion,finance=enable_finance))
                else:
                    self.send_content(200,render_dashboard(source,*params,ingestion=enable_ingestion,investigations=enable_investigations,finance=enable_finance))
            except (ValueError, KeyError, TypeError, OSError, ArithmeticError, sqlite3.Error, csv.Error) as exc:
                # Do not render underlying DB paths, stack traces or arbitrary exception text.
                print(f"Dashboard blocked: {type(exc).__name__}: {exc}",flush=True)
                self.send_content(503,layout(params[0],params[1],'<div class="alert danger"><strong>Dashboard data unavailable.</strong> Check the local terminal, verify the databases and sync Stage 9C. No data was changed.</div>'))

        def reject_write(self):
            self.send_content(405,"Read-only dashboard","text/plain; charset=utf-8")
        def do_POST(self):
            review_routes={"/investigation/review","/investigation/receive","/investigation/assess","/investigation/draft","/investigation/sent","/investigation/ai"}
            is_review=enable_investigations and self.path in review_routes
            is_intake=enable_ingestion and self.path in {"/ingestion/upload","/ingestion/activate","/ingestion/register"}
            is_finance=enable_finance and self.path in {"/finance/"+a for a in ("register","propose","verify","approve","reject","close")}
            is_billing=enable_finance and self.path in {"/billing/"+a for a in ("terms","draft","confirm","invoice","upload")}
            is_quick=enable_ingestion and self.path=="/quick/run"
            if not (is_review or is_intake or is_finance or is_billing or is_quick):
                self.reject_write()
                return
            port=self.server.server_address[1]
            host=self.headers.get("Host")
            if self.headers.get_all("Host") not in ([f"127.0.0.1:{port}"],[f"localhost:{port}"]) or self.headers.get_all("Origin") != [f"http://{host}"] or self.headers.get("Sec-Fetch-Site") == "cross-site":
                # Do not accept null/absent origins: reload the form under the same-origin referrer policy.
                print("Ingestion request rejected: local Host/Origin or fetch-site check failed "
                      f"(Origin: {'missing' if not self.headers.get_all('Origin') else 'null' if self.headers.get('Origin') == 'null' else 'present'}).",flush=True)
                self.send_content(403,"Forbidden: open the dashboard directly at http://127.0.0.1:"
                                  f"{port}/ and reload the Report intake page before submitting. "
                                  "No upload was processed.","text/plain; charset=utf-8")
                return
            if is_quick:
                from orchestration.dashboard_quick import handle_post, render_quick, MAX_BODY
            elif is_billing:
                from orchestration.dashboard_billing import handle_post, render_billing, MAX_BODY
            elif is_finance:
                from orchestration.dashboard_finance import handle_post, render_finance, MAX_BODY
            elif is_review:
                from orchestration.dashboard_investigations import handle_post, render_investigations, MAX_BODY
            else:
                from orchestration.dashboard_ingestion import handle_post, render_workspace, MAX_BODY
            try:
                if self.headers.get("Transfer-Encoding") or len(self.headers.get_all("Content-Length",[]))!=1:
                    raise ValueError("Invalid request length")
                length=int(self.headers["Content-Length"])
                if not 0<length<=MAX_BODY:
                    self.send_content(413,"Upload exceeds size limit","text/plain; charset=utf-8")
                    return
                self.connection.settimeout(30)
                data=self.rfile.read(length)
                if len(data)!=length:
                    raise ValueError("Incomplete request")
                if is_quick:
                    month,key,result=handle_post(token,self.headers.get("Content-Type",""),data,quick_cache)
                    self.send_content(200,render_quick(month,token,enable_ingestion,enable_investigations,enable_finance,result,key))
                elif is_billing:
                    month,partner,notice=handle_post(source,self.path,token,self.headers.get("Content-Type",""),data)
                    self.send_content(200,render_billing(source,month,partner,token,enable_ingestion,enable_investigations,notice))
                elif is_finance:
                    month,partner,notice=handle_post(source,self.path,token,self.headers.get("Content-Type",""),data)
                    self.send_content(200,render_finance(source,month,partner,token,enable_ingestion,enable_investigations,notice))
                elif is_review:
                    month,case_key,notice=handle_post(source,self.path,token,self.headers.get("Content-Type",""),data,jobs)
                    self.send_content(200,render_investigations(source,month,case_key,token,jobs,enable_ingestion,notice,finance=enable_finance))
                else:
                    month,view,notice=handle_post(source,self.path,token,self.headers.get("Content-Type",""),data)
                    self.send_content(200,render_workspace(source,month,view,token,notice,investigations=enable_investigations,finance=enable_finance))
            except (ValueError,KeyError,TypeError,OSError,ArithmeticError,sqlite3.Error,csv.Error) as exc:
                print(f"Ingestion blocked or incomplete: {type(exc).__name__}: {exc}",flush=True)
                # Display validation errors safely, but avoid leaking underlying OS/DB details.
                message=str(exc) if isinstance(exc,(ValueError,csv.Error)) else "Check terminal details."
                view="quick" if is_quick else "billing" if is_billing else "finance" if is_finance else "investigation" if is_review else "registry" if self.path.endswith("/register") else "ingestion"
                self.send_content(400,layout(default_month,view,f'<div class="alert danger">Request not completed: {h(message)}. Refresh and inspect the current workspace and activity before retrying.</div><p><a href="{link(default_month,view)}">Return to workspace</a></p>',ingestion=enable_ingestion,investigations=enable_investigations,finance=enable_finance))
        do_PUT=do_PATCH=do_DELETE=do_HEAD=do_OPTIONS=reject_write

        def log_message(self, format, *args):
            pass  # Avoid logging potentially sensitive case keys and queries.
    return Handler


def create_server(source, month="2026-11", port=8765, enable_ingestion=False, enable_investigations=False, enable_finance=False):
    validate_month(month)
    # Never bind to a public network interface.
    return ThreadingHTTPServer(("127.0.0.1",port),handler_for(source,month,enable_ingestion,enable_investigations,enable_finance))
