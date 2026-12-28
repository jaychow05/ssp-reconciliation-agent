"""Stage 10B: validated, immutable report revisions and explicit registry updates."""
from dataclasses import replace
from datetime import datetime, timezone
from hashlib import sha256
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory, mkdtemp, NamedTemporaryFile
import copy
import csv
import json
import os
import re
import shutil

from orchestration.registry import PartnerRegistry, validate_month, require, SOURCES, PARTNER_ID
from orchestration.preflight import load_partner_report, resolve_report
from orchestration.financial_view import read_financial_views
from orchestration.incremental import month_lock, run_parent

MAX_CSV = 8 * 1024 * 1024
HEX = re.compile(r"[0-9a-f]{64}")
BASE = "data/synthetic/ingestion"


def stamp():
    return datetime.now(timezone.utc).isoformat()


def digest(data):
    return sha256(data).hexdigest()


def encoded(value):
    return (json.dumps(value, indent=2, ensure_ascii=False, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def file_digest(path):
    return digest(path.read_bytes()) if path.is_file() else None


def atomic_write(path, data):
    with NamedTemporaryFile(dir=path.parent, prefix=".new-", delete=False) as f:
        tmp=Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except BaseException:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp,path)
    finally:
        tmp.unlink(missing_ok=True)


class IngestionWorkspace:
    def __init__(self, root, config, finance):
        self.root=Path(root).resolve()
        self.config=Path(config)
        require(not self.config.is_symlink() and self.config.resolve().is_relative_to(self.root),
                "Registry must be a regular project file")
        self.config=self.config.resolve()
        self.finance=Path(finance)
        self.base=self.root/BASE
        require(self.base.resolve().is_relative_to(self.root) and not self.base.is_symlink(),"Ingestion path escapes project")

    def registry(self):
        return PartnerRegistry.load(self.config)

    def directory(self, name):
        p=self.base/name
        require(p.resolve().is_relative_to(self.root) and not p.is_symlink(),"Unsafe ingestion directory")
        return p

    def lock(self):
        return month_lock(self.directory("locks"))

    def dependency_group(self, registry, pid, month, source):
        validate_month(month)
        require(source in SOURCES,"Invalid source")
        p=registry.get(pid)
        require(p.enabled and month in p.reports,"Partner has no enabled job this month")
        original=p.reports[month][source]
        group=sorted((q for q in registry.partners.values() if q.reports.get(month,{}).get(source)==original),
                     key=lambda q:q.partner_id)
        require(all(q.enabled for q in group),"Shared report has a disabled dependency")
        return original,group

    def validate_bytes(self, registry, group, month, source, data):
        require(isinstance(data,bytes) and 0<len(data)<=MAX_CSV,"CSV must be 1 byte to 8 MiB")
        require(b"\x00" not in data,"Invalid binary content")
        text=data.decode("utf-8-sig")
        reader=csv.DictReader(StringIO(text,newline=""),strict=True)
        require(reader.fieldnames is not None,"CSV header required")
        partner_column=next(k for k,v in group[0].sources[source].column_map.items() if v=="partner")
        require(partner_column in reader.fieldnames,"Missing configured partner column")
        members={registry.resolve_alias(source,row[partner_column]) for row in reader if row.get(partner_column) is not None}
        require(members=={q.partner_id for q in group},"Report must contain exactly the configured dependent partner(s)")
        relative="data/synthetic/candidate.csv"
        # Same preflight validator and original mappings, isolated from all active files.
        with TemporaryDirectory() as tmp:
            path=Path(tmp)/relative
            path.parent.mkdir(parents=True)
            path.write_bytes(data)
            summaries=[]
            for q in group:
                paths=copy.deepcopy(q.reports)
                paths[month][source]=relative
                _,meta=load_partner_report(Path(tmp),registry,replace(q,reports=paths),month,source)
                summaries.append({"partner_id":q.partner_id,"records":meta["records"],"revenue_usd":meta["revenue_usd"],"impressions":meta["impressions"]})
        return summaries

    def upload_path(self, upload_id):
        require(isinstance(upload_id,str) and HEX.fullmatch(upload_id),"Invalid upload ID")
        p=self.directory("uploads")/upload_id
        require(not p.is_symlink() and p.resolve().is_relative_to(self.root),"Unsafe upload path")
        return p

    def upload_identity(self, registry_hash, month, source, path, partners, hash_value, previous):
        return digest(encoded([registry_hash,month,source,path,partners,hash_value,previous]))

    def stage(self, pid, month, source, filename, data):
        require(isinstance(filename,str) and filename.lower().endswith(".csv") and 0<len(filename)<=255
                and not any(x in filename for x in ("/","\\","\x00",":")),"Select a CSV filename, not a path")
        with self.lock():
            registry=self.registry()
            original,group=self.dependency_group(registry,pid,month,source)
            summaries=self.validate_bytes(registry,group,month,source,data)
            ids=[q.partner_id for q in group]
            content=digest(data)
            prior_hash=file_digest(resolve_report(self.root,original))
            uid=self.upload_identity(registry.config_sha256,month,source,original,ids,content,prior_hash)
            path=self.upload_path(uid)
            if path.exists():
                existing=self.read_upload(uid)
                require(existing["sha256"]==content,"Duplicate artifact conflict")
                return existing,False
            row={"upload_id":uid,"month":month,"source":source,"partner_ids":ids,
                 "filename":filename,"original_path":original,"original_sha256":prior_hash,
                 "registry_sha256":registry.config_sha256,"sha256":content,"bytes":len(data),
                 "summaries":summaries,"created_at":stamp(),"is_synthetic":True}
            path.parent.mkdir(parents=True,exist_ok=True)
            tmp=Path(mkdtemp(prefix=".staging-",dir=path.parent))
            try:
                (tmp/"report.csv").write_bytes(data)
                (tmp/"receipt.json").write_bytes(encoded(row))
                tmp.rename(path)
            finally:
                if tmp.exists():
                    shutil.rmtree(tmp)
            return row,True

    def read_upload(self, uid):
        p=self.upload_path(uid)
        require(p.is_dir() and not (p/"receipt.json").is_symlink() and not (p/"report.csv").is_symlink(),"Upload not found or unsafe")
        row=json.loads((p/"receipt.json").read_text(encoding="utf-8"))
        require(row["upload_id"]==uid and row["is_synthetic"] is True and uid==self.upload_identity(
            row["registry_sha256"],row["month"],row["source"],row["original_path"],row["partner_ids"],row["sha256"],row["original_sha256"]),"Upload receipt mismatch")
        data=(p/"report.csv").read_bytes()
        require(0<len(data)<=MAX_CSV and len(data)==row["bytes"] and digest(data)==row["sha256"],"Upload content hash mismatch")
        return row

    def list_uploads(self, month):
        validate_month(month)
        directory=self.directory("uploads")
        if not directory.is_dir():
            return []
        result=[]
        for p in sorted(directory.iterdir()):
            if HEX.fullmatch(p.name):
                row=self.read_upload(p.name)
                if row["month"]==month:
                    result.append(row)
        return sorted(result,key=lambda r:r["created_at"],reverse=True)

    def guard(self, group, month):
        views=read_financial_views(self.finance,group,month)
        require(all(views[q.partner_id]["status"]=="NOT_REGISTERED" for q in group),
                "Activation/registration blocked: every affected period must be unregistered in a readable finance ledger")

    def registry_commit(self, previous, raw, action, details):
        # Validate the full prospective registry using the existing strict parser.
        new=encoded(raw)
        with TemporaryDirectory() as tmp:
            f=Path(tmp)/"registry.json"
            f.write_bytes(new)
            validated=PartnerRegistry.load(f)
        require(self.config.read_bytes()==previous,"Registry changed; refresh and retry")
        folder=self.directory("registry_events")
        folder.mkdir(parents=True,exist_ok=True)
        event_id=digest(encoded([digest(previous),digest(new),action,details]))
        target=folder/event_id
        require(not target.exists(),"Identical registry change already prepared; inspect history")
        temp=Path(mkdtemp(prefix=".event-",dir=folder))
        try:
            (temp/"before.json").write_bytes(previous)
            (temp/"after.json").write_bytes(new)
            (temp/"event.json").write_bytes(encoded({"event_id":event_id,"action":action,"details":details,
                "before_sha256":digest(previous),"after_sha256":digest(new),"prepared_at":stamp()}))
            temp.rename(target)
        finally:
            if temp.exists(): shutil.rmtree(temp)
        # Config replacement is the sole activation point. Old raw bytes untouched.
        require(self.config.read_bytes()==previous,"Registry changed after preparation; inspect event")
        atomic_write(self.config,new)
        try:
            (target/"committed.json").write_bytes(encoded({"committed_at":stamp()}))
        except OSError:
            # Configuration is already authoritative; never blindly retry.
            return {"event_id":event_id,"registry_sha256":validated.config_sha256,"status":"COMMITTED_RECEIPT_UNAVAILABLE"}
        return {"event_id":event_id,"registry_sha256":validated.config_sha256,"status":"COMMITTED"}

    def activate(self, uid):
        with self.lock():
            row=self.read_upload(uid)
            month=validate_month(row["month"])
            with month_lock(run_parent(self.root,month)):
                before=self.config.read_bytes()
                registry=self.registry()
                require(digest(before)==registry.config_sha256,"Registry changed; refresh")
                relative=f"{BASE}/uploads/{uid}/report.csv"
                original,group=self.dependency_group(registry,row["partner_ids"][0],month,row["source"])
                ids=[q.partner_id for q in group]
                require(ids==row["partner_ids"],"Report dependencies changed")
                self.guard(group,month)
                data=(self.upload_path(uid)/"report.csv").read_bytes()
                require(digest(data)==row["sha256"],"Upload changed")
                actual=file_digest(resolve_report(self.root,original))
                self.validate_bytes(registry,group,month,row["source"],data)
                if original==relative and actual==row["sha256"]:
                    return {"status":"ALREADY_ACTIVE"}
                require(registry.config_sha256==row["registry_sha256"] and original==row["original_path"]
                        and actual==row["original_sha256"],"Registry or original report changed; stage a new upload")
                if actual==row["sha256"]:
                    return {"status":"IDENTICAL_CURRENT"}
                raw=json.loads(before.decode("utf-8-sig"))
                for p in raw["partners"]:
                    if p["partner_id"] in ids:
                        p["reports"][month][row["source"]]=relative
                return self.registry_commit(before,raw,"ACTIVATE_REPORT",{"upload_id":uid,"month":month,"source":row["source"],"partner_ids":ids})

    def register(self, fields):
        """Create a new synthetic partner with an explicitly selected schema template.
        Financial rules and aliases are supplied separately; no ledger is created."""
        expected={"partner","name","month","template","ssp_alias","dsp_alias","contract","tolerance","billing","invoice","liability"}
        require(set(fields)==expected,"Incomplete partner registration")
        pid=fields["partner"]
        require(PARTNER_ID.fullmatch(pid) and len(pid)<=64,"Invalid partner ID")
        month=validate_month(fields["month"])
        with self.lock(),month_lock(run_parent(self.root,month)):
            before=self.config.read_bytes()
            registry=self.registry()
            require(registry.config_sha256==digest(before),"Registry changed; refresh")
            require(pid not in registry.partners,"Partner ID already registered")
            registry.get(fields["template"])
            raw=json.loads(before.decode("utf-8-sig"))
            template=next(x for x in raw["partners"] if x["partner_id"]==fields["template"])
            sources=copy.deepcopy(template["sources"])
            for source in SOURCES:
                sources[source]["aliases"]=[fields[source.lower()+"_alias"]]
                sources[source]["file_scope"]="PARTNER"
                sources[source]["delivery_channel"]="MANUAL"
            record={"partner_id":pid,"canonical_partner":fields["name"],"enabled":True,"currency":"USD",
                    "sources":sources,"financial_rules":{"contract_ref":fields["contract"],"tolerance_pct":fields["tolerance"],
                        "billing_basis":fields["billing"],"invoice_type":fields["invoice"],"ivt_liability":fields["liability"],
                        "finance_approval_required":True},
                    "reports":{month:{s:f"{BASE}/pending/{pid}/{month}/{s}.csv" for s in SOURCES}}}
            raw["partners"].append(record)
            with TemporaryDirectory() as tmp:
                p=Path(tmp)/"registry.json"
                p.write_bytes(encoded(raw))
                candidate=PartnerRegistry.load(p).get(pid)
            self.guard([candidate],month)
            return self.registry_commit(before,raw,"REGISTER_PARTNER",{"partner_id":pid,"month":month})

    def events(self):
        folder=self.directory("registry_events")
        if not folder.is_dir(): return []
        current=self.registry().config_sha256
        result=[]
        for p in folder.iterdir():
            if not HEX.fullmatch(p.name): continue
            record=json.loads((p/"event.json").read_text(encoding="utf-8"))
            require(record["event_id"]==p.name and file_digest(p/"before.json")==record["before_sha256"] and file_digest(p/"after.json")==record["after_sha256"],"Registry history hash mismatch")
            record["status"]="COMMITTED" if (p/"committed.json").is_file() else "CURRENT_CONFIG" if current==record["after_sha256"] else "PREPARED_UNCONFIRMED"
            result.append(record)
        return sorted(result,key=lambda r:r["prepared_at"],reverse=True)
