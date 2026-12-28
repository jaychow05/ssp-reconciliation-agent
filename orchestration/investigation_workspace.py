"""Stage 10C: case-scoped review, unverified evidence receipts and communication drafts."""
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from contextlib import contextmanager
from datetime import datetime, timezone
from threading import Lock, Thread
import json
import sqlite3
import re

from orchestration.registry import require, validate_month, resolve_report
from orchestration.storage import PortfolioStore, TRANSITIONS, canonical, fingerprint, sha, check_run_id
from orchestration.portfolio_reporting import ReadOnlyStore, read_db
from orchestration.incremental import month_lock, run_parent
from agent.hybrid import HybridInvestigationAgent

CASE=re.compile(r"CASE-[0-9a-f]{64}")
MAX_ATTACHMENT=8*1024*1024
EVENT_TYPES={"EVIDENCE_RECEIVED","EVIDENCE_REVIEW","REQUEST_DRAFT","REQUEST_SENT_RECORDED","AI_DRAFT"}
EVIDENCE_TYPES={"PARTNER_RESPONSE","IVT_REPORT","REVISED_REPORT","CONTRACT","OTHER"}
SCHEMA="""
CREATE TABLE IF NOT EXISTS workspace_schema(version INTEGER PRIMARY KEY CHECK(version=1));
INSERT OR IGNORE INTO workspace_schema VALUES(1);
CREATE TABLE IF NOT EXISTS investigation_events(
 event_id TEXT PRIMARY KEY, case_key TEXT NOT NULL, version_sha256 TEXT NOT NULL,
 run_id TEXT NOT NULL, event_type TEXT NOT NULL, created_at TEXT NOT NULL,
 payload_json TEXT NOT NULL, attachment BLOB
);
CREATE INDEX IF NOT EXISTS investigation_case_idx ON investigation_events(case_key,created_at);
CREATE TRIGGER IF NOT EXISTS no_investigation_update BEFORE UPDATE ON investigation_events
 BEGIN SELECT RAISE(ABORT,'Append-only investigation events'); END;
CREATE TRIGGER IF NOT EXISTS no_investigation_delete BEFORE DELETE ON investigation_events
 BEGIN SELECT RAISE(ABORT,'Append-only investigation events'); END;
"""


def text(value,field,limit=2000):
    require(isinstance(value,str) and 0<len(value.strip())<=limit and "\x00" not in value, f"{field} is required (max {limit} characters)")
    return value.strip()


def hash_file(path):
    with Path(path).open("rb") as file:
        digest=sha256()
        for block in iter(lambda:file.read(1024*1024),b""):
            digest.update(block)
        return digest.hexdigest()


@dataclass(frozen=True)
class Scope:
    month: str
    case_key: str
    version: str
    run_id: str

    def validate(self):
        validate_month(self.month)
        require(isinstance(self.case_key,str) and CASE.fullmatch(self.case_key),"Invalid case key")
        sha(self.version)
        check_run_id(self.run_id)
        return self


class ExistingReviewStore(PortfolioStore):
    """Don't initialize or migrate the Stage 9C database from the workspace."""
    def __init__(self,path):
        self.db_path=Path(path).resolve()
        require(self.db_path.is_file(),"Portfolio database missing")


class InvestigationWorkspace:
    def __init__(self,source):
        self.source=source
        root=Path(source.root).resolve()
        self.db=root/"data/database/investigation_workspace.db"
        require(self.db.resolve().is_relative_to(root) and not self.db.is_symlink(),"Unsafe investigation database path")

    def current(self,scope):
        scope.validate()
        report,_,unsynced=self.source.load(scope.month)
        row=next((c for c in report["case_queue"] if c["case_key"]==scope.case_key),None)
        require(row is not None,"Case is not active for this month or financial/configuration state has changed")
        require(row["version_sha256"]==scope.version and row["observation_run_id"]==scope.run_id,"Stale case version or run; refresh case")
        require(not any(x>=scope.run_id for x in unsynced),"New published run awaiting import; sync before investigation")
        partner=next(p for p in report["partners"] if p["period_id"]==row["period_id"])
        history=ReadOnlyStore(self.source.store).case_history(scope.case_key)
        observation=next((o for o in history["observations"] if o["run_id"]==scope.run_id),None)
        require(observation is not None and observation["version_sha256"]==scope.version,"Case observation mismatch")
        return row,partner,observation,history

    def guard(self,scope):
        row,partner,obs,history=self.current(scope)
        for check in partner["report_checks"].values():
            require(check["status"]=="VALIDATED" and hash_file(resolve_report(self.source.root,check["path"]))==check["sha256"],
                    "Source report changed; run incremental reconciliation and sync")
        with read_db(self.source.store) as conn:
            record=conn.execute("SELECT summary_json FROM runs WHERE run_id=?",(scope.run_id,)).fetchone()
            require(record is not None,"Case run unavailable")
            evidence=json.loads(record["summary_json"])["evidence_source_hashes"]
        root=Path(self.source.root).resolve()
        for name,value in evidence.items():
            path=(root/name).resolve()
            require(path.is_relative_to(root/"data/synthetic") and hash_file(path)==value,
                    "Evidence inputs changed; run incremental reconciliation and sync")
        return row,partner,obs,history

    def review(self,scope,expected_state,to_state,actor,notes):
        scope.validate()
        actor=text(actor,"Actor",120)
        notes=text(notes,"Review notes")
        with month_lock(run_parent(self.source.root,scope.month)):
            row,_,_,_=self.guard(scope)
            require(row["state"]==expected_state and to_state in TRANSITIONS.get(row["state"],set()),"Case review state changed or transition is invalid")
            return ExistingReviewStore(self.source.store).record_action(scope.case_key,scope.version,to_state,actor,notes)

    @contextmanager
    def connection(self,write=False):
        if not write:
            with read_db(self.db) as conn:
                self.check_schema(conn)
                yield conn
            return
        self.db.parent.mkdir(parents=True,exist_ok=True)
        conn=sqlite3.connect(str(self.db),timeout=30)
        conn.row_factory=sqlite3.Row
        try:
            if not conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                conn.executescript("BEGIN IMMEDIATE;"+SCHEMA+"COMMIT;")
            self.check_schema(conn)
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def check_schema(conn):
        tables={r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'")}
        require(tables=={"workspace_schema","investigation_events"} and [x[0] for x in conn.execute("SELECT version FROM workspace_schema")]==[1],"Unexpected investigation database schema")

    def event_identity(self,scope,kind,payload):
        # Same exact event for a case version is idempotent across unchanged imported runs.
        return fingerprint({"case_key":scope.case_key,"version":scope.version,"kind":kind,"payload":payload})

    def append(self,scope,kind,payload,attachment=None):
        require(kind in EVENT_TYPES,"Invalid investigation event")
        event_id=self.event_identity(scope,kind,payload)
        with self.connection(write=True) as conn:
            old=conn.execute("SELECT * FROM investigation_events WHERE event_id=?",(event_id,)).fetchone()
            if old:
                self.decode(old)
                return event_id,False
            conn.execute("INSERT INTO investigation_events VALUES(?,?,?,?,?,?,?,?)",
                         (event_id,scope.case_key,scope.version,scope.run_id,kind,datetime.now(timezone.utc).isoformat(),canonical(payload),attachment))
        return event_id,True

    def decode(self,row):
        item=dict(row)
        payload=json.loads(item.pop("payload_json"))
        attachment=item.pop("attachment")
        require(item["event_type"] in EVENT_TYPES and payload.get("financial_approval_performed") is False,"Invalid investigation event")
        require(self.event_identity(Scope("",item["case_key"],item["version_sha256"],item["run_id"]),item["event_type"],payload)==item["event_id"],"Investigation event hash mismatch")
        if attachment is not None:
            require(payload.get("attachment_sha256")==sha256(attachment).hexdigest() and payload.get("attachment_bytes")==len(attachment),"Evidence attachment hash mismatch")
        else:
            require(payload.get("attachment_sha256") is None,"Evidence attachment missing")
        return {**item,"payload":payload}

    def events(self,case_key):
        require(isinstance(case_key,str) and CASE.fullmatch(case_key),"Invalid case key")
        if not self.db.exists():
            return []
        with self.connection() as conn:
            return [self.decode(row) for row in conn.execute("SELECT * FROM investigation_events WHERE case_key=? ORDER BY created_at,event_id",(case_key,))]

    def receive(self,scope,actor,kind,reference,notes,attachment=None):
        scope.validate()
        require(kind in EVIDENCE_TYPES,"Invalid evidence type")
        payload={"actor":text(actor,"Actor",120),"kind":kind,"reference":text(reference,"Source reference",300),
                 "notes":text(notes,"Evidence notes"),"status":"RECEIVED_UNVERIFIED","attachment_sha256":None,
                 "financial_approval_performed":False}
        data=None
        if attachment:
            filename,data=attachment
            require(isinstance(filename,str) and 0<len(filename)<=255 and not any(c in filename for c in "/\\:\x00")
                    and Path(filename).suffix.lower() in {".txt",".csv",".pdf"},"Attachment must be a TXT, CSV or PDF filename")
            require(isinstance(data,bytes) and 0<len(data)<=MAX_ATTACHMENT,"Attachment must be 1 byte to 8 MiB")
            if Path(filename).suffix.lower()==".pdf":
                require(data.startswith(b"%PDF-"),"Invalid PDF signature")
            else:
                require(b"\x00" not in data,"Text attachment contains binary data")
                data.decode("utf-8-sig")
            payload.update(attachment_name=filename,attachment_sha256=sha256(data).hexdigest(),attachment_bytes=len(data))
        with month_lock(run_parent(self.source.root,scope.month)):
            self.guard(scope)
            return self.append(scope,"EVIDENCE_RECEIVED",payload,data)

    def assess(self,scope,receipt_id,actor,assessment,notes):
        scope.validate()
        sha(receipt_id)
        require(assessment in {"REVIEWED_FOR_RELEVANCE","NEEDS_MORE_INFORMATION","NOT_RELEVANT"},"Invalid evidence assessment")
        with month_lock(run_parent(self.source.root,scope.month)):
            self.guard(scope)
            receipt=next((e for e in self.events(scope.case_key) if e["event_id"]==receipt_id and e["version_sha256"]==scope.version and e["event_type"]=="EVIDENCE_RECEIVED"),None)
            require(receipt is not None,"Evidence receipt not found for current case version")
            return self.append(scope,"EVIDENCE_REVIEW",{"receipt_id":receipt_id,"actor":text(actor,"Actor",120),"assessment":assessment,
                "notes":text(notes,"Assessment notes"),"status":"UNVERIFIED","financial_approval_performed":False})

    def attachment(self,scope,event_id):
        sha(event_id)
        self.current(scope)
        require(self.db.is_file(),"Evidence receipt not found")
        with self.connection() as conn:
            row=conn.execute("SELECT * FROM investigation_events WHERE event_id=? AND case_key=? AND version_sha256=?",
                            (event_id,scope.case_key,scope.version)).fetchone()
            require(row is not None,"Evidence receipt not found for current case version")
            item=self.decode(row)
            require(item["event_type"]=="EVIDENCE_RECEIVED" and row["attachment"] is not None,"No evidence attachment")
            return item["payload"]["attachment_name"],row["attachment"]

    @staticmethod
    def draft_payload(row,partner,observation):
        draft=observation.get("policy_draft")
        policy=draft["investigation"]["policy_investigation"] if draft else {}
        missing=list(dict.fromkeys((draft["context"]["missing_evidence"] if draft else [])+policy.get("missing_evidence",[])))
        if not missing:
            missing=["Detailed source reporting breakdown and discrepancy explanation"]
        body=(f"Hi {partner['partner']} team,\n\nWe are reconciling {partner['month']} and identified a reported revenue difference "
              f"(SSP minus DSP) of USD {row['amount_usd']} for {row['ad_formats']} from {row['start_date']} to {row['end_date']}.\n\n"
              "Could you please provide the following information for our review?\n"+
              "\n".join("- "+x for x in missing)+
              "\n\nPlease include the affected reporting dates and available supporting documentation. "
              "The discrepancy remains under review; no proposed adjustment is approved.\n\nThank you.")
        return {"subject":f"Reconciliation evidence request | {row['scoped_case_id']}","body":body,
                "requirements":missing,"status":"DRAFT_NOT_SENT","financial_approval_performed":False}

    def draft(self,scope):
        scope.validate()
        with month_lock(run_parent(self.source.root,scope.month)):
            row,partner,observation,_=self.guard(scope)
            return self.append(scope,"REQUEST_DRAFT",self.draft_payload(row,partner,observation))

    def record_sent(self,scope,draft_id,actor,reference):
        scope.validate()
        sha(draft_id)
        with month_lock(run_parent(self.source.root,scope.month)):
            self.guard(scope)
            draft=next((e for e in self.events(scope.case_key) if e["event_id"]==draft_id and e["version_sha256"]==scope.version and e["event_type"]=="REQUEST_DRAFT"),None)
            require(draft is not None,"Draft not found for current case version")
            payload={"draft_id":draft_id,"actor":text(actor,"Actor",120),"reference":text(reference,"External send reference",300),
                     "status":"SENT_RECORDED_BY_USER","financial_approval_performed":False}
            return self.append(scope,"REQUEST_SENT_RECORDED",payload)

    def ai_context(self,scope):
        _,_,obs,_=self.guard(scope)
        draft=obs["policy_draft"]
        require(draft is not None,"No validated policy context for this case")
        context=draft["context"]
        require(context.get("is_synthetic") is True and all(e.get("is_synthetic") is True for e in context["evidence"]),"Synthetic context required")
        return context

    def save_ai(self,scope,context,result):
        with month_lock(run_parent(self.source.root,scope.month)):
            require(fingerprint(self.ai_context(scope))==fingerprint(context),"Evidence context changed; AI output not saved")
            require(result.get("financial_approval") is False and result.get("root_cause_verified") is False,"Unsafe AI result")
            # A validated hybrid draft is still advisory; even when AI fails, preserve policy fallback diagnostics.
            payload={"context_sha256":fingerprint(context),"status":result["ai_status"],"mode":result["execution_mode"],
                     "model":result.get("model"),"ai_draft":result.get("ai_draft"),"ai_error":result.get("ai_error"),
                     "response_time_seconds":result.get("response_time_seconds"),"financial_approval_performed":False}
            return self.append(scope,"AI_DRAFT",payload)


class AIJobs:
    """One optional background Ollama job per local server. No automatic model calls."""
    def __init__(self,agent_factory=None):
        self.lock=Lock()
        self.active=None
        self.last={}
        self.agent_factory=agent_factory or self.local_agent

    @staticmethod
    def local_agent():
        # Pin to the local model already used in Stage 7; no remote model selection.
        from agent.investigator import InvestigationAgent
        return HybridInvestigationAgent(ai_agent=InvestigationAgent(model="qwen2.5:3b"),use_ai=True)

    def start(self,workspace,scope):
        scope.validate()
        with self.lock:
            require(self.active is None,"An AI investigation is already running; refresh later")
            with month_lock(run_parent(workspace.source.root,scope.month)):
                context=workspace.ai_context(scope)
            self.active=scope
            self.last[(scope.case_key,scope.version)]="RUNNING"
            def work():
                try:
                    try:
                        result=self.agent_factory().investigate(context)
                    except Exception as exc:
                        # Model/package/host unavailable: deterministic policy fallback.
                        result=HybridInvestigationAgent(use_ai=False).investigate(context)
                        result.update(ai_status="Failed",execution_mode="policy_fallback",ai_error=str(exc))
                    workspace.save_ai(scope,context,result)
                    message=result["ai_status"]
                except Exception as exc:
                    message="Not saved: "+str(exc)
                finally:
                    with self.lock:
                        self.last[(scope.case_key,scope.version)]=message
                        self.active=None
            thread=Thread(target=work,daemon=True)
            thread.start()
            return thread

    def status(self,scope):
        with self.lock:
            return self.last.get((scope.case_key,scope.version),"Not requested in this server session")
