"""Strict, versioned partner registry. No financial state is changed."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path, PurePosixPath
import hashlib
import json
import re

from engine.normalization import STANDARD_COLUMNS, AD_FORMAT_MAP

PARTNER_ID = re.compile(r"[A-Z][A-Z0-9]*(?:-[A-Z0-9]+)*")
LOCAL_ID = re.compile(r"[A-Z0-9][A-Z0-9_-]*")
MONTH = re.compile(r"[0-9]{4}-(0[1-9]|1[0-2])")
DATE_FORMATS = {"%Y-%m-%d", "%m/%d/%Y", "%d/%m/%Y", "%Y%m%d"}
SOURCES = ("SSP", "DSP")
BILLING_BASES = {"MUTUALLY_AGREED", "SSP_REPORTED", "DSP_REPORTED", "CONTRACT_SPECIFIC"}
INVOICE_TYPES = {"SSP_ISSUED", "SELF_BILLING", "CONTRACT_SPECIFIC"}
LIABILITY_RULES = {"CASE_SPECIFIC", "SSP", "DSP", "CONTRACT_SPECIFIC"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def label(value, field):
    require(isinstance(value, str) and bool(value.strip()), f"{field}: non-empty text required")
    return value.strip()


def normalized(value):
    return label(value, "name").casefold()


def validate_month(month):
    require(isinstance(month, str) and MONTH.fullmatch(month), "Month must be YYYY-MM")
    datetime.strptime(month, "%Y-%m")
    return month


def strict_object(value, expected, field):
    require(isinstance(value, dict), f"{field}: object required")
    require(set(value) == set(expected),
            f"{field}: expected fields {sorted(expected)}, received {sorted(value)}")


def unique_object(pairs):
    out = {}
    for key, value in pairs:
        require(key not in out, f"Duplicate JSON key: {key}")
        out[key] = value
    return out


def relative_csv(path):
    path = label(path, "report path")
    parts = path.split("/")
    require(not any(part in ("", ".", "..") for part in parts),
            f"Report path must be a plain project-relative path: {path}")
    require(not any(ch in path for ch in '\\:*?<>|"\x00'),
            f"Unsupported path characters: {path}")
    pure = PurePosixPath(path)
    require(not pure.is_absolute() and pure.suffix.lower() == ".csv" and pure.parts[0] == "data",
            f"Report path must be a CSV under data/: {path}")
    require(len(pure.parts) >= 3 and pure.parts[1] in {"raw", "synthetic"},
            f"Report input must be under data/raw or data/synthetic: {path}")
    return path


def resolve_report(root, path):
    root = Path(root).resolve()
    target = (root / relative_csv(path)).resolve()
    require(target.is_relative_to(root), f"Report path escapes project: {path}")
    return target


def period_id(partner_id, month):
    require(isinstance(partner_id, str) and PARTNER_ID.fullmatch(partner_id), "Invalid partner ID")
    return f"{partner_id}-{validate_month(month)}"


def scoped_case_id(partner_id, month, local_id):
    require(isinstance(local_id, str) and LOCAL_ID.fullmatch(local_id), "Invalid local case ID")
    return f"{period_id(partner_id, month)}:{local_id}"


@dataclass(frozen=True)
class SourceConfig:
    aliases: tuple
    column_map: dict
    date_format: str
    format_aliases: dict
    delivery_channel: str
    file_scope: str


@dataclass(frozen=True)
class FinancialRules:
    contract_ref: str
    tolerance_pct: Decimal
    billing_basis: str
    invoice_type: str
    ivt_liability: str
    finance_approval_required: bool


@dataclass(frozen=True)
class PartnerConfig:
    partner_id: str
    canonical_partner: str
    enabled: bool
    currency: str
    sources: dict
    rules: FinancialRules
    reports: dict

    def period_id(self, month):
        return period_id(self.partner_id, month)


def parse_source(raw, source):
    strict_object(raw, {"aliases", "column_map", "date_format", "format_aliases", "delivery_channel", "file_scope"}, source)
    require(isinstance(raw["aliases"], list) and raw["aliases"], f"{source}: aliases required")
    aliases = tuple(normalized(alias) for alias in raw["aliases"])
    require(len(aliases) == len(set(aliases)), f"{source}: duplicate aliases")
    mapping = raw["column_map"]
    require(isinstance(mapping, dict), f"{source}: column_map must be object")
    require(len(mapping) == len(STANDARD_COLUMNS) and set(mapping.values()) == set(STANDARD_COLUMNS),
            f"{source}: exactly one source column per standard column required")
    require(all(isinstance(key, str) and key.strip() == key and key for key in mapping),
            f"{source}: invalid column header")
    require(raw["date_format"] in DATE_FORMATS, f"{source}: unsupported date format")
    formats = raw["format_aliases"]
    require(isinstance(formats, dict), f"{source}: format_aliases must be an object")
    custom = {}
    for key, value in formats.items():
        key = normalized(key)
        value = normalized(value)
        require(value in AD_FORMAT_MAP, f"{source}: unknown target format {value}")
        require(key not in custom, f"{source}: duplicate format alias {key}")
        require(key not in AD_FORMAT_MAP or AD_FORMAT_MAP[key] == AD_FORMAT_MAP[value],
                f"{source}: cannot redefine known ad format {key}")
        custom[key] = value
    require(raw["delivery_channel"] in {"EMAIL", "DASHBOARD", "INTERNAL_EXPORT", "API", "MANUAL"},
            f"{source}: invalid delivery channel")
    require(raw["file_scope"] in {"PARTNER", "PORTFOLIO"}, f"{source}: invalid file scope")
    return SourceConfig(aliases, dict(mapping), raw["date_format"], custom,
                        raw["delivery_channel"], raw["file_scope"])


def parse_rules(raw):
    strict_object(raw, {"contract_ref", "tolerance_pct", "billing_basis", "invoice_type",
                        "ivt_liability", "finance_approval_required"}, "financial_rules")
    value = raw["tolerance_pct"]
    require(isinstance(value, (str, int, float)) and not isinstance(value, bool),
            "Tolerance must be numeric")
    try:
        tolerance = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValueError("Invalid tolerance") from exc
    require(tolerance.is_finite() and 0 <= tolerance <= 100, "Tolerance must be between 0 and 100")
    require(raw["billing_basis"] in BILLING_BASES, "Unknown billing basis")
    require(raw["invoice_type"] in INVOICE_TYPES, "Unknown invoice type")
    require(raw["ivt_liability"] in LIABILITY_RULES, "Unknown IVT liability rule")
    require(raw["finance_approval_required"] is True, "Finance approval cannot be disabled")
    return FinancialRules(label(raw["contract_ref"], "contract_ref"), tolerance,
                          raw["billing_basis"], raw["invoice_type"], raw["ivt_liability"], True)


class PartnerRegistry:
    def __init__(self, partners, config_sha256):
        self.partners = {p.partner_id: p for p in partners}
        self.config_sha256 = config_sha256
        self.aliases = {source: {} for source in SOURCES}
        canonicals = set()
        jobs = {}
        for partner in partners:
            require(partner.canonical_partner not in canonicals,
                    f"Duplicate canonical partner: {partner.canonical_partner}")
            canonicals.add(partner.canonical_partner)
            for source, config in partner.sources.items():
                for alias in config.aliases:
                    require(alias not in self.aliases[source], f"{source}: ambiguous alias {alias}")
                    self.aliases[source][alias] = partner.partner_id
            for month, paths in partner.reports.items():
                for source, path in paths.items():
                    key = path.casefold()
                    current = (partner.partner_id, source, month, partner.sources[source], path)
                    if key in jobs:
                        owner, prev_source, prev_month, prev, prev_path = jobs[key]
                        cfg = current[3]
                        require(path == prev_path and owner != partner.partner_id and source == prev_source and month == prev_month
                                and prev.file_scope == cfg.file_scope == "PORTFOLIO"
                                and prev.column_map == cfg.column_map
                                and prev.date_format == cfg.date_format,
                                f"Ambiguous report path reuse: {path}")
                    else:
                        jobs[key] = current

    @classmethod
    def load(cls, path):
        data = Path(path).read_bytes()
        raw = json.loads(data.decode("utf-8-sig"), object_pairs_hook=unique_object)
        strict_object(raw, {"schema_version", "is_synthetic", "partners"}, "registry")
        require(type(raw["schema_version"]) is int and raw["schema_version"] == 1,
                "Unsupported registry schema version")
        require(raw["is_synthetic"] is True, "Only synthetic registry supported")
        require(isinstance(raw["partners"], list) and raw["partners"], "Partners required")
        partners = []
        ids = set()
        for record in raw["partners"]:
            strict_object(record, {"partner_id", "canonical_partner", "enabled", "currency",
                                   "sources", "financial_rules", "reports"}, "partner")
            pid = label(record["partner_id"], "partner_id")
            require(PARTNER_ID.fullmatch(pid), f"Invalid partner ID: {pid}")
            require(pid not in ids, f"Duplicate partner ID: {pid}")
            ids.add(pid)
            require(type(record["enabled"]) is bool, f"{pid}: enabled must be boolean")
            require(record["currency"] == "USD", f"{pid}: only USD is supported")
            strict_object(record["sources"], SOURCES, f"{pid}.sources")
            sources = {s: parse_source(record["sources"][s], s) for s in SOURCES}
            require(isinstance(record["reports"], dict), f"{pid}: reports must be an object")
            reports = {}
            for month, paths in record["reports"].items():
                validate_month(month)
                strict_object(paths, SOURCES, f"{pid}.{month}")
                reports[month] = {s: relative_csv(paths[s]) for s in SOURCES}
            partners.append(PartnerConfig(pid, normalized(record["canonical_partner"]),
                                          record["enabled"], "USD", sources,
                                          parse_rules(record["financial_rules"]), reports))
        return cls(partners, hashlib.sha256(data).hexdigest())

    def get(self, partner_id):
        require(partner_id in self.partners, f"Unknown partner: {partner_id}")
        return self.partners[partner_id]

    def resolve_alias(self, source, value):
        require(source in SOURCES, f"Unknown source: {source}")
        key = normalized(value)
        require(key in self.aliases[source], f"{source}: unknown partner alias: {value}")
        return self.aliases[source][key]
