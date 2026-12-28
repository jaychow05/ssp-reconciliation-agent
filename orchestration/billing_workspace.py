"""Stage 10E: billing from immutable financial closure, never from raw totals."""
import json
from pathlib import Path
from finance.billing import BillingService, BILLING_SCHEMA, money, money_text, normalize_invoice_type
from finance.closure import ClosureService
from finance.database import transaction
from orchestration.finance_workspace import FinanceWorkspace, identity, digest, write_once
from orchestration.investigation_workspace import text
from orchestration.incremental import month_lock, run_parent
from orchestration.portfolio_reporting import read_db
from orchestration.registry import PartnerRegistry, require, unique_object

MAX_INVOICE=1024*1024
INVOICE_FIELDS={"is_synthetic","period_id","partner","month","currency","invoice_type","issuer","recipient","invoice_reference","net_media_revenue_usd"}
TERMS_SCHEMA="""
CREATE TABLE IF NOT EXISTS billing_workspace_terms(
 period_id TEXT PRIMARY KEY REFERENCES period_closures(period_id),
 terms_json TEXT NOT NULL, terms_sha256 TEXT NOT NULL
);
CREATE TRIGGER IF NOT EXISTS billing_terms_no_update BEFORE UPDATE ON billing_workspace_terms
BEGIN SELECT RAISE(ABORT,'Billing terms are immutable'); END;
CREATE TRIGGER IF NOT EXISTS billing_terms_no_delete BEFORE DELETE ON billing_workspace_terms
BEGIN SELECT RAISE(ABORT,'Billing terms cannot be deleted'); END;
"""

class ReadClosure:
    def __init__(self,db_path):
        self.db_path=db_path
    def get_closure(self,pid):
        with read_db(self.db_path) as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='period_closures'").fetchone():
                return None
            return ClosureService._read_closure(self,conn,pid)

class WorkspaceBillingService(BillingService):
    """Use Stage 8D algorithms; adapt only scoped closure contract provenance."""
    def __init__(self,workspace):
        self.workspace=workspace
        self.db_path=workspace.source.finance
        self.root=Path(workspace.source.root)
        self.closure=ReadClosure(self.db_path)

    def get_audit_log(self,pid):
        with read_db(self.db_path) as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='billing_events'").fetchone():
                return []
            return self._events(conn,pid)

    def get_context(self,pid):
        scope=self.workspace.scope(pid)
        if scope is None:
            # Stage 8D legacy contract hash and invoice policy unchanged.
            return super().get_context(pid)
        baseline,snapshot,closure_hash=scope
        terms=self.workspace.terms(pid)
        require(terms is not None,"Record contract-specific billing terms first")
        require(terms["closure_sha256"]==closure_hash and terms["baseline_sha256"]==identity(baseline)
                and terms["contract_ref"]==baseline["contract_ref"],"Billing terms do not match closure")
        kind=normalize_invoice_type(terms["invoice_type"])
        partner=snapshot["partner"]
        return dict(snapshot=snapshot,period_id=pid,partner=partner,month=snapshot["month"],currency="USD",
                    contract_ref=baseline["contract_ref"],invoice_type=kind,
                    expected_issuer="SSP" if kind=="SSP_ISSUED" else partner,
                    expected_recipient=partner if kind=="SSP_ISSUED" else "SSP",
                    expected_revenue_usd=money_text(snapshot["final_reconciled_revenue_usd"]),
                    approved_deduction_usd=money_text(snapshot["approved_deductions_usd"]))

class BillingWorkspace:
    def __init__(self,source):
        self.source=source
        self.finance=FinanceWorkspace(source)
        self.service=WorkspaceBillingService(self)
        self.folder=Path(source.root)/"data/synthetic/billing_workspace"

    def select(self,month,partner):
        p,_,_=self.finance.select(month,partner)
        return p

    def scope(self,pid):
        state,_=self.finance.state(pid)
        require(state["period"] and state["closure"],"Financial closure required before billing")
        if not any(a["event_type"]=="FINANCE_BASELINE_REGISTERED" for a in state["audits"]):
            return None
        b=self.finance.baseline(state)
        snap=self.service.closure.get_closure(pid)
        require(snap and snap["is_synthetic"] is True and snap["closure_status"]=="CLOSED"
                and snap["partner"]==b["partner"] and snap["month"]==b["month"] and snap["currency"]=="USD"
                and money(snap["remaining_discrepancy_usd"])==money(snap["unallocated_discrepancy_usd"])==0
                and money(snap["final_reconciled_revenue_usd"])==money(snap["adjusted_ssp_revenue_usd"])==money(snap["adjusted_dsp_revenue_usd"])
                and money(snap["approved_deductions_usd"])==0,"Invalid scoped closure")
        # The baseline itself must be bound into every approved closure entry.
        adjustments=snap["approved_adjustments"]
        bp=(self.finance.folder/"baselines"/(identity(b)+".json")).relative_to(self.source.root).as_posix()
        require(adjustments and {a["case_id"] for a in adjustments}=={c["case_id"] for c in b["cases"]}
                and all(a["adjustment_type"]=="DSP_REVENUE_CORRECTION" and a["approval_record"]["contract_ref"]==b["contract_ref"]
                        and {k.replace("\\","/"):v for k,v in a["source_hashes"].items()}.get(bp)==identity(b) for a in adjustments),
                "Scoped closure provenance mismatch")
        return b,snap,state["closure"]["snapshot_sha256"]

    def terms(self,pid):
        with read_db(self.source.finance) as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='billing_workspace_terms'").fetchone():
                return None
            row=conn.execute("SELECT * FROM billing_workspace_terms WHERE period_id=?",(pid,)).fetchone()
        if row is None: return None
        require(digest(row["terms_json"].encode("utf-8"))==row["terms_sha256"],"Billing terms integrity mismatch")
        terms=json.loads(row["terms_json"])
        require(terms["period_id"]==pid and terms["is_synthetic"] is True,"Billing terms identity mismatch")
        return terms

    def state(self,pid):
        state,version=self.finance.state(pid)
        events=self.service.get_audit_log(pid)
        terms=self.terms(pid)
        return state,events,terms,identity({"financial_version":version,"events":events,"terms":terms})

    def init_tables(self):
        # Only POST calls this: reads never initialize a database.
        from finance.database import connect
        conn=connect(self.source.finance)
        try: conn.executescript(BILLING_SCHEMA+TERMS_SCHEMA); conn.commit()
        finally: conn.close()

    def record_terms(self,pid,actor,kind,reference,notes):
        scope=self.scope(pid)
        require(scope is not None,"Legacy contract terms are already verified")
        b,_,closure_hash=scope
        reg=PartnerRegistry.load(self.source.config)
        require(reg.config_sha256==b["config_sha256"],"Registry changed since financial registration")
        partner=reg.partners[b["partner_id"]]
        kind=normalize_invoice_type(kind)
        require(partner.rules.invoice_type in {kind,"CONTRACT_SPECIFIC"},"Invoice type conflicts with registered contract")
        require(reference==b["contract_ref"],"Contract reference must match registered case scope")
        terms={"period_id":pid,"closure_sha256":closure_hash,"baseline_sha256":identity(b),"contract_ref":reference,
               "invoice_type":kind,"actor":actor,"notes":text(notes,"Contract review notes"),"is_synthetic":True}
        from finance.billing import canonical_bytes
        content=canonical_bytes(terms)
        with transaction(self.source.finance) as conn:
            require(not conn.execute("SELECT 1 FROM billing_workspace_terms WHERE period_id=?",(pid,)).fetchone(),"Billing terms already recorded")
            conn.execute("INSERT INTO billing_workspace_terms VALUES (?,?,?)",(pid,content.decode("utf-8"),digest(content)))
        return terms

    def action(self,month,partner,version,action,actor,fields,upload=None):
        actor=text(actor,"Actor",120)
        with month_lock(run_parent(self.source.root,month)):
            p=self.select(month,partner); pid=p["period_id"]
            state,events,terms,current=self.state(pid)
            require(version==current,"Stale billing form; reload period")
            require(p["finance_status"]=="CLOSED" and state["closure"],"Financial closure required before billing")
            require(not any(e["event_type"]=="INVOICE_MATCHED" for e in events),"Billing is already reconciled; historical records are read-only")
            if action=="terms":
                self.init_tables()
                return self.record_terms(pid,actor,fields["invoice_type"],fields["contract_ref"],fields["notes"])
            context=self.service.get_context(pid)
            self.init_tables()
            if action=="draft":
                return self.service.draft_notice(pid,actor)
            if action=="confirm":
                evidence={"is_synthetic":True,"period_id":pid,"partner":context["partner"],"notice_sha256":fields["notice_hash"],
                          "status":"SIMULATED_SENT","delivery_reference":text(fields["reference"],"Delivery reference",300)}
                from finance.billing import canonical_bytes
                data=canonical_bytes(evidence)
                path=self.folder/"notices"/(digest(data)+".json")
                write_once(path,data)
                return self.service.confirm_notice(pid,path,actor)
            require(action in {"invoice","upload"},"Unknown billing action")
            if action=="upload":
                require(upload and upload[0].lower().endswith(".json") and 0<len(upload[1])<=MAX_INVOICE,"Choose a JSON invoice (max 1 MiB)")
                data=upload[1]
                invoice=json.loads(data.decode("utf-8-sig"),object_pairs_hook=unique_object)
            else:
                invoice={k:fields[k] for k in ("invoice_reference","invoice_type","issuer","recipient","net_media_revenue_usd")}
                invoice.update(is_synthetic=True,period_id=pid,partner=context["partner"],month=month,currency="USD")
                from finance.billing import canonical_bytes
                data=canonical_bytes(invoice)
            require(isinstance(invoice,dict) and set(invoice)==INVOICE_FIELDS and invoice["is_synthetic"] is True,"Invalid synthetic invoice schema")
            for key in INVOICE_FIELDS-{"is_synthetic","net_media_revenue_usd"}: text(invoice[key],key,300)
            require(all(invoice[k]==context[k] for k in ("period_id","partner","month","currency")),"Invoice belongs to a different partner, period or currency")
            amount=invoice["net_media_revenue_usd"]
            require(isinstance(amount,str) and len(amount)<=40 and money(amount)>=0,"Invoice amount must be a nonnegative decimal string")
            path=self.folder/"invoices"/(digest(data)+".json")
            write_once(path,data)
            result=self.service.reconcile_invoice(pid,path,actor)
            return result
