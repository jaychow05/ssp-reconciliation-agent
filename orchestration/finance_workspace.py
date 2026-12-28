"""Synthetic scoped Finance workflow; Stage 8 ledger remains authoritative."""
from dataclasses import replace
from hashlib import sha256
import json
import re
from pathlib import Path
from finance.database import transaction
from finance.ledger import FinancialLedger, to_cents, from_cents, utc_now
from finance.closure import ClosureService, canonical_bytes, DECISIONS
from finance.verification import validate_revised_report
from orchestration.registry import PartnerRegistry, require, validate_month
from orchestration.preflight import load_partner_report
from orchestration.portfolio_reporting import read_db
from orchestration.incremental import month_lock, run_parent
from orchestration.investigation_workspace import InvestigationWorkspace, text

MAX_PROOF = 8 * 1024 * 1024
KIND = "DSP_REVENUE_CORRECTION"

def digest(data):
    return sha256(data).hexdigest()

def identity(obj):
    return digest(canonical_bytes(obj))

def write_once(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("xb") as f:
            f.write(data)
    except FileExistsError:
        require(path.read_bytes() == data, "Immutable artifact differs")

def rows(frame):
    result = {}
    for r in frame.itertuples(index=False):
        key = (str(r.date)[:10], r.partner, r.ad_format)
        require(key not in result, "Duplicate normalized row")
        result[key] = (int(r.impressions), to_cents(r.revenue_usd))
    return result

class ScopedClosure(ClosureService):
    def __init__(self, ledger, workspace, baseline):
        super().__init__(ledger, workspace.source.root)
        self.workspace, self.baseline = workspace, baseline

    def check_verification(self, period_id, adjustment):
        ref = adjustment["verification_ref"]
        require(isinstance(ref,str) and re.fullmatch(r"VERIFY-[0-9a-f]{64}",ref), "Invalid verification reference")
        fresh = self.workspace.verification(self.baseline, adjustment)
        content = canonical_bytes(fresh)
        require(ref == "VERIFY-"+digest(content) and
                (self.verification_dir / (ref+".json")).read_bytes() == content,
                "Verification evidence changed")
        return fresh

class FinanceWorkspace:
    def __init__(self, source):
        self.source = source
        self.root = Path(source.root)
        self.folder = self.root / "data/synthetic/finance_workspace"

    def select(self, month, partner_id):
        validate_month(month)
        report, _, unsynced = self.source.load(month)
        matches = [p for p in report["partners"] if p["partner_id"]==partner_id]
        require(len(matches)==1, "Unknown partner")
        p = matches[0]
        return p, [c for c in report["case_queue"] if c["period_id"]==p["period_id"]], unsynced

    def state(self, period):
        with read_db(self.source.finance) as conn:
            p = conn.execute("SELECT * FROM reconciliation_periods WHERE period_id=?", (period,)).fetchone()
            cases = [dict(r) for r in conn.execute("SELECT * FROM financial_cases WHERE period_id=? ORDER BY case_id",(period,))]
            adjustments = [dict(r) for r in conn.execute("SELECT a.* FROM financial_adjustments a JOIN financial_cases c ON a.case_id=c.case_id WHERE c.period_id=? ORDER BY a.adjustment_id",(period,))]
            audits = [dict(r) for r in conn.execute("SELECT * FROM audit_log WHERE entity_id=? OR entity_id IN (SELECT case_id FROM financial_cases WHERE period_id=?) OR entity_id IN (SELECT a.adjustment_id FROM financial_adjustments a JOIN financial_cases c ON a.case_id=c.case_id WHERE c.period_id=?) ORDER BY event_id",(period,period,period))]
            table = conn.execute("SELECT 1 FROM sqlite_master WHERE name='period_closures'").fetchone()
            closure = conn.execute("SELECT * FROM period_closures WHERE period_id=?",(period,)).fetchone() if table else None
        state = dict(period=dict(p) if p else None,cases=cases,adjustments=adjustments,audits=audits,closure=dict(closure) if closure else None)
        return state, identity(state)

    def baseline(self, state):
        events = [a for a in state["audits"] if a["event_type"]=="FINANCE_BASELINE_REGISTERED"]
        require(len(events)==1, "Existing legacy ledger is read-only in this workspace")
        ref = json.loads(events[0]["details"])["baseline_sha256"]
        require(re.fullmatch(r"[0-9a-f]{64}",ref), "Invalid baseline reference")
        path = self.folder/"baselines"/(ref+".json")
        data = path.read_bytes()
        require(digest(data)==ref, "Baseline hash mismatch")
        b = json.loads(data)
        p = state["period"]
        require(b["period_id"]==p["period_id"] and b["partner"]==p["partner"] and b["month"]==p["month"]
                and p["is_synthetic"]==1 and b["ssp_cents"]==p["original_ssp_cents"] and b["dsp_cents"]==p["original_dsp_cents"],
                "Ledger baseline mismatch")
        require({c["case_id"]:c["original_gap_cents"] for c in state["cases"]} ==
                {c["case_id"]:c["gap_cents"] for c in b["cases"]}, "Ledger cases differ from baseline")
        return b

    def originals(self, b):
        reg = PartnerRegistry.load(self.source.config)
        partner = reg.partners[b["partner_id"]]
        # Conservative: any registry edit requires retaining the frozen inputs.
        require(reg.config_sha256==b["config_sha256"], "Registry changed after registration")
        s, sm = load_partner_report(self.root,reg,partner,b["month"],"SSP")
        d, dm = load_partner_report(self.root,reg,partner,b["month"],"DSP")
        require({"SSP":sm,"DSP":dm}==b["report_checks"], "Original report changed")
        return reg, partner, rows(s), rows(d)

    def register(self, month, partner_id, run_id, actor, notes):
        actor, notes = text(actor,"Actor",120), text(notes,"Registration notes")
        with month_lock(run_parent(self.root,month)):
            p, queue, unsynced = self.select(month,partner_id)
            require(not unsynced and p["analysis_run_id"]==run_id and p["configuration_state"]=="CURRENT" and
                    p["job_status"]=="COMPLETED" and p["finance_status"]=="NOT_REGISTERED" and
                    p["stored_finance_status"]=="NOT_REGISTERED", "Current unregistered analysis required")
            require(queue and all(c["state"]=="FINANCE_REVIEW_REQUESTED" for c in queue), "All active cases must request Finance review")
            reg = PartnerRegistry.load(self.source.config)
            partner = reg.partners[partner_id]
            require(partner.sources["DSP"].file_scope=="PARTNER", "Shared DSP files are not supported")
            s, sm = load_partner_report(self.root,reg,partner,month,"SSP")
            d, dm = load_partner_report(self.root,reg,partner,month,"DSP")
            for k,m in (("SSP",sm),("DSP",dm)):
                require(all(p["report_checks"][k].get(x)==m[x] for x in ("path","sha256","records")), "Source differs from imported run")
            s,d = rows(s),rows(d)
            require(set(s)==set(d), "Missing original rows")
            sc,dc = sum(v[1] for v in s.values()),sum(v[1] for v in d.values())
            require(sc==to_cents(p["original_ssp_revenue_usd"]) and dc==to_cents(p["original_dsp_revenue_usd"]), "Imported totals differ")
            require(sc>dc and all(s[k][0]>=d[k][0] and s[k][1]>=d[k][1] for k in s), "Only positive full corrections supported")
            used=set(); cases=[]
            for c in queue:
                formats={f.strip().casefold() for f in c["ad_formats"].split(",")}
                scope={k for k in s if c["start_date"]<=k[0]<=c["end_date"] and k[2].casefold() in formats}
                gap=sum(s[k][1]-d[k][1] for k in scope)
                require(scope and not (used & scope) and gap>0 and gap==to_cents(c["amount_usd"]), "Case coverage or amount mismatch")
                used |= scope
                cases.append(dict(case_id="FIN-"+c["case_key"],case_key=c["case_key"],version=c["version_sha256"],
                                  run=c["observation_run_id"],scope=sorted(scope),gap_cents=gap,description=c["anomaly_type"]))
            require(all(k in used for k in s if s[k]!=d[k]) and sum(c["gap_cents"] for c in cases)==sc-dc,
                    "Unallocated discrepancy; registration blocked")
            b=dict(period_id=p["period_id"],partner_id=partner_id,partner=partner.canonical_partner,month=month,
                   run_id=run_id,config_sha256=reg.config_sha256,contract_ref=partner.rules.contract_ref,
                   report_checks={"SSP":sm,"DSP":dm},ssp_cents=sc,dsp_cents=dc,cases=cases)
            content=canonical_bytes(b); ref=digest(content)
            write_once(self.folder/"baselines"/(ref+".json"),content)
            ledger=FinancialLedger(self.source.finance)
            ScopedClosure(ledger,self,b)
            with transaction(ledger.db_path) as conn:
                require(not conn.execute("SELECT 1 FROM reconciliation_periods WHERE period_id=? OR (lower(partner)=? AND month=?)",(b["period_id"],b["partner"],month)).fetchone(),"Period already registered")
                conn.execute("INSERT INTO reconciliation_periods VALUES (?,?,?,?,?,?,?,?)",(b["period_id"],b["partner"],month,"USD",sc,dc,1,utc_now()))
                for c in cases:
                    conn.execute("INSERT INTO financial_cases VALUES (?,?,?,?,?)",(c["case_id"],b["period_id"],c["gap_cents"],c["description"],utc_now()))
                    ledger._audit(conn,"CASE",c["case_id"],"FINANCE_CASE_REGISTERED",actor,{"case_key":c["case_key"],"baseline_sha256":ref})
                ledger._audit(conn,"PERIOD",b["period_id"],"FINANCE_BASELINE_REGISTERED",actor,{"baseline_sha256":ref,"notes":notes})
            return b["period_id"]

    def receipts(self, case):
        return [e for e in InvestigationWorkspace(self.source).events(case["case_key"])
                if e["event_type"]=="EVIDENCE_RECEIVED" and e["version_sha256"]==case["version"]
                and e["run_id"]==case["run"] and e["payload"]["kind"]=="REVISED_REPORT"
                and e["payload"].get("attachment_name","").lower().endswith(".csv")]

    def receipt(self, case, event_id):
        ws=InvestigationWorkspace(self.source)
        require(any(e["event_id"]==event_id for e in self.receipts(case)), "Receipt does not match frozen case/version/run")
        with ws.connection() as conn:
            row=conn.execute("SELECT * FROM investigation_events WHERE event_id=?",(event_id,)).fetchone()
            item=ws.decode(row)
            return (item["payload"]["attachment_name"],row["attachment"]),item["payload"]["reference"]

    def verification(self,b,a):
        require(a["adjustment_type"]==KIND,"Unsupported adjustment")
        case=next(c for c in b["cases"] if c["case_id"]==a["case_id"])
        ref=a["evidence_ref"]
        require(re.fullmatch(r"FINPROOF-[0-9a-f]{64}",ref),"Invalid proof reference")
        folder=self.folder/"proofs"/ref
        cp=folder/"claim.json"; rp=folder/"report.csv"
        claim_bytes=cp.read_bytes(); claim=json.loads(claim_bytes)
        require(ref=="FINPROOF-"+digest(claim_bytes) and claim["case_id"]==case["case_id"] and
                claim["baseline"]==identity(b) and digest(rp.read_bytes())==claim["file_sha256"] and
                claim["amount_cents"]==a["amount_cents"],"Proof integrity mismatch")
        reg,partner,s,d=self.originals(b)
        revised_partner=replace(partner,reports={**partner.reports,b["month"]:{**partner.reports[b["month"]],"DSP":rp.relative_to(self.root).as_posix()}})
        revised,meta=load_partner_report(self.root,reg,revised_partner,b["month"],"DSP")
        require(meta["sha256"]==claim["file_sha256"],"Proof changed during validation")
        details=validate_revised_report(s,d,rows(revised),{tuple(k) for k in case["scope"]})
        require(to_cents(details["verified_amount_usd"])==a["amount_cents"]==case["gap_cents"],"Correction amount mismatch")
        hashes={m["path"]:m["sha256"] for m in b["report_checks"].values()}
        bp=self.folder/"baselines"/(identity(b)+".json")
        for path in (bp,cp,rp):
            hashes[str(path.relative_to(self.root))]=digest(path.read_bytes())
        return dict(period_id=b["period_id"],case_id=case["case_id"],adjustment_id=a["adjustment_id"],adjustment_type=KIND,
                    partner=b["partner"],month=b["month"],contract_ref=b["contract_ref"],original_claim_ref=claim["reference"],
                    case_gap_usd=from_cents(case["gap_cents"]),verification_checks="PASSED",details=details,
                    source_hashes=hashes,financial_approval=False,is_synthetic=True)

    def action(self, month, partner_id, expected, action, actor, notes, target="", upload=None, receipt="", reference=""):
        actor,notes=text(actor,"Actor",120),text(notes,"Notes")
        with month_lock(run_parent(self.root,month)):
            p,_,unsynced=self.select(month,partner_id)
            require(not unsynced and p["configuration_state"]=="CURRENT" and p["job_status"]=="COMPLETED" and p["finance_status"]=="OPEN","Current synchronized open financial period required")
            state,version=self.state(p["period_id"])
            require(expected==version and state["period"] and not state["closure"],"Stale, absent or closed ledger")
            b=self.baseline(state)
            self.originals(b)
            ledger=FinancialLedger(self.source.finance); service=ScopedClosure(ledger,self,b)
            pid=b["period_id"]
            if action=="propose":
                case=next((c for c in b["cases"] if c["case_id"]==target),None)
                require(case is not None,"Unknown financial case")
                require(not any(a["case_id"]==target and a["status"]!="REJECTED" for a in state["adjustments"]),"Case already has an active adjustment")
                if receipt:
                    require(not upload or not upload[0],"Choose a receipt or upload, not both")
                    upload,reference=self.receipt(case,receipt)
                reference=text(reference,"Partner correction claim reference",300)
                require(upload and upload[0].lower().endswith(".csv") and 0<len(upload[1])<=MAX_PROOF,"Revised CSV required (maximum 8 MiB)")
                claim=dict(case_id=target,baseline=identity(b),amount_cents=case["gap_cents"],reference=reference,
                           receipt_id=receipt,file_sha256=digest(upload[1]),notes=notes)
                content=canonical_bytes(claim); ref="FINPROOF-"+digest(content)
                folder=self.folder/"proofs"/ref
                write_once(folder/"claim.json",content); write_once(folder/"report.csv",upload[1])
                aid="FINADJ-"+digest(content)
                ledger.propose_adjustment(aid,target,KIND,from_cents(case["gap_cents"]),ref,notes,actor)
            elif action=="close":
                service.close(pid,actor,notes)
            else:
                a=next((x for x in state["adjustments"] if x["adjustment_id"]==target),None)
                require(a is not None,"Unknown adjustment for period")
                if action=="verify":
                    require(a["status"]=="PROPOSED" and actor.casefold()!=a["proposed_by"].casefold(),"A different verifier must review a proposed adjustment")
                    result=self.verification(b,a)
                    content=canonical_bytes(result)
                    ref="VERIFY-"+digest(content)
                    write_once(service.verification_dir/(ref+".json"),content)
                    ledger.verify_adjustment(target,ref,notes+" | Deterministic checks passed; financial approval pending.",actor)
                elif action=="approve":
                    require(actor.casefold() not in {str(a["proposed_by"]).casefold(),str(a["verified_by"]).casefold()},"A different Finance approver is required")
                    service.approve(pid,target,DECISIONS[KIND],actor,notes)
                elif action=="reject":
                    ledger.reject_adjustment(target,notes,actor)
                else:
                    raise ValueError("Unknown Finance action")
