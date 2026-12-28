"""Read-only report discovery and normalization using the existing engine."""

from datetime import datetime
from io import BytesIO, StringIO
from pathlib import Path
from decimal import Decimal
import csv
import hashlib
import json
import os
import tempfile

import pandas as pd

from engine.normalization import normalize_report, AD_FORMAT_MAP
from orchestration.registry import (
    SOURCES, validate_month, resolve_report, require, normalized
)


def load_partner_report(root, registry, partner, month, source):
    """Return normalized rows & provenance for exactly one partner/month."""
    validate_month(month)
    require(source in SOURCES, "Unknown report source")
    require(partner.enabled, "Partner is disabled")
    require(month in partner.reports, "No reporting job configured for month")
    relative = partner.reports[month][source]
    path = resolve_report(root, relative)
    data = path.read_bytes()
    digest = hashlib.sha256(data).hexdigest()

    # pandas otherwise silently renames duplicate CSV headers.
    reader = csv.reader(StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    header = next(reader, [])
    require(bool(header), "Report header is empty")
    require(len(header) == len(set(header)), "Duplicate CSV header")
    for row in reader:
        if not row:
            continue
        require(len(row) == len(header), "Malformed CSV row: wrong number of fields")

    cfg = partner.sources[source]
    require(set(cfg.column_map).issubset(header), "Missing required report columns: "
            + ", ".join(sorted(set(cfg.column_map) - set(header))))
    raw = pd.read_csv(BytesIO(data), dtype=str, encoding="utf-8-sig", keep_default_na=False)
    require(not raw.empty, "Report contains no data")
    df = raw[list(cfg.column_map)].rename(columns=cfg.column_map).copy()

    identities = df["partner"].map(lambda value: registry.resolve_alias(source, value))
    if cfg.file_scope == "PARTNER":
        require(identities.eq(partner.partner_id).all(), "Unexpected partner in single-partner report")
    df = df.loc[identities.eq(partner.partner_id)].copy()
    require(not df.empty, "No records for configured partner")
    df["partner"] = partner.canonical_partner

    def parse_date(value):
        value = str(value).strip()
        date = datetime.strptime(value, cfg.date_format)
        require(date.strftime(cfg.date_format) == value,
                f"Date does not match configured format: {value}")
        require(date.strftime("%Y-%m") == month,
                f"Report date outside requested month: {value}")
        return date.strftime("%Y-%m-%d")

    df["date"] = df["date"].map(parse_date)

    def parse_format(value):
        value = normalized(value)
        value = cfg.format_aliases.get(value, value)
        require(value in AD_FORMAT_MAP, f"Unknown ad format: {value}")
        return value

    df["ad_format"] = df["ad_format"].map(parse_format)

    # Prevent integer overflow before the legacy engine casts to int64.
    # Reject fractional/negative counts; allow integer-valued decimal text.
    def validate_impressions(value):
        count = Decimal(str(value))
        require(count.is_finite() and count >= 0 and count == count.to_integral_value(),
                "Invalid impressions")
        require(count <= 2**63 - 1, "Impression count exceeds supported range")
        return str(int(count))
    df["impressions"] = df["impressions"].map(validate_impressions)

    # Reuse the Stage 2 validation/normalization engine, rather than
    # maintaining a second implementation of revenue or impression handling.
    rows = normalize_report(df, {}, source)
    provenance = {
        "path": relative,
        "sha256": digest,
        "records": int(len(rows)),
        "revenue_usd": format(sum(rows["revenue_usd"], Decimal("0")), "f"),
        "impressions": sum(int(value) for value in rows["impressions"]),
        "delivery_channel": cfg.delivery_channel,
        "file_scope": cfg.file_scope,
    }
    return rows, provenance


def preflight(root, registry, month):
    validate_month(month)
    results = []
    for partner in registry.partners.values():
        rules = partner.rules
        entry = {
            "partner_id": partner.partner_id,
            "partner": partner.canonical_partner,
            "period_id": partner.period_id(month),
            "currency": partner.currency,
            "contract_ref": rules.contract_ref,
            "tolerance_pct": str(rules.tolerance_pct),
            "billing_basis": rules.billing_basis,
            "invoice_type": rules.invoice_type,
            "ivt_liability": rules.ivt_liability,
            "finance_approval_required": True,
            "report_checks": {},
        }
        if not partner.enabled:
            entry["status"] = "DISABLED"
        elif month not in partner.reports:
            entry["status"] = "NO_JOB"
        else:
            for source in SOURCES:
                try:
                    _, metadata = load_partner_report(root, registry, partner, month, source)
                    entry["report_checks"][source] = {"status": "VALIDATED", **metadata}
                except FileNotFoundError:
                    entry["report_checks"][source] = {
                        "status": "MISSING",
                        "path": partner.reports[month][source],
                        "error": "Report file not found"
                    }
                except (ValueError, TypeError, OverflowError, OSError, ArithmeticError, csv.Error) as exc:
                    entry["report_checks"][source] = {
                        "status": "INVALID",
                        "path": partner.reports[month][source],
                        "error": str(exc),
                    }
            entry["status"] = (
                "READY" if all(check["status"] == "VALIDATED"
                               for check in entry["report_checks"].values()) else "BLOCKED"
            )
        results.append(entry)
    return {
        "schema_version": 1,
        "is_synthetic": True,
        "month": month,
        "config_sha256": registry.config_sha256,
        "registered_partners": len(results),
        "ready": sum(row["status"] == "READY" for row in results),
        "blocked": sum(row["status"] == "BLOCKED" for row in results),
        "no_job": sum(row["status"] == "NO_JOB" for row in results),
        "disabled": sum(row["status"] == "DISABLED" for row in results),
        "financial_approval_performed": False,
        "partners": results,
    }


def export_preflight(root, report):
    month = validate_month(report["month"])
    folder = Path(root) / "data" / "processed" / "stage9"
    folder.mkdir(parents=True, exist_ok=True)
    destination = folder / f"preflight_{month}.json"
    # Atomic replacement of a derived report, not of original evidence.
    fd, filename = tempfile.mkstemp(dir=folder, prefix=".preflight-", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as file:
            json.dump(report, file, indent=2, sort_keys=True)
            file.write("\n")
        os.replace(filename, destination)
    finally:
        Path(filename).unlink(missing_ok=True)
    return destination
