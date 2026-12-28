
import csv
import hashlib
import json

from datetime import date, timedelta
from pathlib import Path

from agent.evidence import EvidenceStore

from engine.ingestion import (
    load_ssp_report,
    load_dsp_report
)

from engine.normalization import (
    normalize_ssp_report,
    normalize_dsp_report
)

from finance.ledger import (
    to_cents,
    from_cents
)


SSP_FILENAME = "SSP_sample_Nov2026.csv"
DSP_FILENAME = "DSP_sample_Nov2026.csv"
REVISED_FILENAME = "DSP_sample_Nov2026_revised.csv"


def require(condition, message):

    if not condition:

        raise ValueError(message)


def file_hash(path):

    return hashlib.sha256(
        Path(path).read_bytes()
    ).hexdigest()


def total_revenue(rows):

    return sum(
        revenue
        for impressions, revenue in rows.values()
    )


def load_normalized_rows(path, source):

    if source == "SSP":

        df = normalize_ssp_report(
            load_ssp_report(path)
        )

    elif source == "DSP":

        df = normalize_dsp_report(
            load_dsp_report(path)
        )

    else:

        raise ValueError("Unknown report source.")

    rows = {}

    for row in df.itertuples(index=False):

        key = (
            row.date.strftime("%Y-%m-%d"),
            row.partner,
            row.ad_format
        )

        rows[key] = (
            int(row.impressions),
            to_cents(row.revenue_usd)
        )

    return rows


def get_case(root, case_id):

    path = (
        Path(root)
        / "data"
        / "processed"
        / "investigation_cases.csv"
    )

    with path.open(
        "r",
        encoding="utf-8-sig",
        newline=""
    ) as file:

        cases = [
            row for row in csv.DictReader(file)
            if row["case_id"] == case_id
        ]

    require(
        len(cases) == 1,
        "Expected exactly one matching investigation case."
    )

    return cases[0]


def get_case_scope(case):

    start = date.fromisoformat(
        case["start_date"][:10]
    )

    end = date.fromisoformat(
        case["end_date"][:10]
    )

    require(
        start <= end,
        "Invalid investigation period."
    )

    require(
        start.strftime("%Y-%m") == case["month"]
        and end.strftime("%Y-%m") == case["month"],
        "Case dates must belong to the reporting month."
    )

    partner = case["partner"].strip().casefold()

    formats = {
        value.strip()
        for value in case["ad_formats"].split(",")
        if value.strip()
    }

    require(
        bool(formats),
        "Case has no ad formats."
    )

    scope = set()

    current = start

    while current <= end:

        for ad_format in formats:

            scope.add((
                current.isoformat(),
                partner,
                ad_format
            ))

        current += timedelta(days=1)

    return scope


def load_original_reports(root):

    raw_dir = Path(root) / "data" / "raw"

    ssp = load_normalized_rows(
        raw_dir / SSP_FILENAME,
        "SSP"
    )

    dsp = load_normalized_rows(
        raw_dir / DSP_FILENAME,
        "DSP"
    )

    require(
        set(ssp) == set(dsp),
        "Original reports have unmatched reporting keys."
    )

    return ssp, dsp


# --------------------------------------------
# 1. Generate synthetic revised DSP report
# --------------------------------------------

def create_revised_sample(root):

    root = Path(root)

    ssp, dsp = load_original_reports(root)

    case = get_case(root, "REC-002")

    scope = get_case_scope(case)

    require(
        scope.issubset(ssp)
        and scope.issubset(dsp),
        "Missing original records in correction scope."
    )

    revised = dsp.copy()

    # This deliberately simulates a successful
    # partner correction for our test scenario.
    for key in scope:

        revised[key] = ssp[key]

    media_map = {
        "Display": "BANNER",
        "Native": "NATIVE",
        "Video": "VIDEO"
    }

    path = (
        root
        / "data"
        / "synthetic"
        / REVISED_FILENAME
    )

    require(
        not path.exists(),
        "Revised report already exists. "
        "Existing evidence will not be overwritten."
    )

    with path.open(
        "x",
        encoding="utf-8",
        newline=""
    ) as file:

        writer = csv.writer(file)

        writer.writerow([
            "report_date",
            "buyer_name",
            "media_type",
            "billable_imps",
            "spend_usd"
        ])

        for key in sorted(revised):

            report_date, partner, ad_format = key

            impressions, revenue = revised[key]

            writer.writerow([
                report_date,
                partner,
                media_map[ad_format],
                impressions,
                from_cents(revenue)
            ])

    return path


# --------------------------------------------
# 2. Verify original financial baseline
# --------------------------------------------

def validate_original_baseline(
    ssp,
    dsp,
    summary
):

    partner = summary["partner"]
    month = summary["month"]

    for key in ssp:

        require(
            key[1] == partner
            and key[0][:7] == month,
            "Original report contains an unexpected "
            "partner or reporting month."
        )

    require(
        total_revenue(ssp) == to_cents(
            summary["original_ssp_revenue_usd"]
        ),
        "Original SSP total does not match ledger."
    )

    require(
        total_revenue(dsp) == to_cents(
            summary["original_dsp_revenue_usd"]
        ),
        "Original DSP total does not match ledger."
    )


# --------------------------------------------
# 3. Retrieve contract and partner claim
# --------------------------------------------

def get_contract_and_claim(
    root,
    case,
    adjustment
):

    evidence_dir = (
        Path(root)
        / "data"
        / "synthetic"
    )

    store = EvidenceStore(evidence_dir)

    formats = [
        value.strip()
        for value in case["ad_formats"].split(",")
    ]

    records = store.search(
        partner=case["partner"],
        start_date=case["start_date"],
        end_date=case["end_date"],
        ad_formats=formats
    )

    contracts = [
        item for item in records
        if item["evidence_type"] == "contract"
    ]

    require(
        len(contracts) == 1,
        "Exactly one applicable contract is required."
    )

    contract = contracts[0]

    require(
        contract["effective_from"] <= case["start_date"][:10]
        and contract["effective_to"] >= case["end_date"][:10],
        "Contract does not cover the full case period."
    )

    require(
        contract.get("currency") == "USD"
        and contract.get("billing_basis")
        == "Mutually agreed revenue"
        and contract.get("finance_approval_required") is True,
        "Contract does not match the supported "
        "synthetic billing policy."
    )

    claims = [
        item for item in records
        if item["evidence_id"] == adjustment["evidence_ref"]
    ]

    require(
        len(claims) == 1,
        "Original adjustment claim not found."
    )

    claim = claims[0]

    require(
        claim.get("start_date") == case["start_date"][:10]
        and claim.get("end_date") == case["end_date"][:10]
        and set(claim.get("ad_formats", [])) == set(formats),
        "Partner claim does not match the exact case scope."
    )

    return contract, claim


# --------------------------------------------
# 4. Verify IVT deduction
# --------------------------------------------

def validate_ivt(
    ssp,
    dsp,
    scope,
    proof,
    claim,
    contract,
    case
):

    require(
        proof.get("is_synthetic") is True
        and proof.get("independently_verified") is True,
        "Synthetic independent verification is required."
    )

    require(
        proof.get("case_id") == case["case_id"]
        and proof.get("partner") == case["partner"]
        and proof.get("currency") == "USD",
        "IVT verification does not match case."
    )

    require(
        proof.get("original_claim_ref") == claim["evidence_id"]
        and proof.get("contract_ref") == contract["evidence_id"],
        "IVT verification references do not match."
    )

    require(
        bool(str(
            proof.get("measurement_vendor") or ""
        ).strip()),
        "IVT measurement vendor is missing."
    )

    require(
        bool(str(
            proof.get("counting_methodology") or ""
        ).strip()),
        "IVT counting methodology is missing."
    )

    require(
        claim["evidence_type"] == "ivt_report"
        and contract.get("ivt_deduction_allowed") is True,
        "IVT claim is not supported by contract."
    )

    verification_rows = {}

    for row in proof["records"]:

        key = (
            row["date"],
            proof["partner"],
            row["ad_format"]
        )

        require(
            key not in verification_rows,
            "Duplicate IVT verification record."
        )

        invalid = row["invalid_impressions"]

        require(
            type(invalid) is int and invalid >= 0,
            "Invalid IVT impression count."
        )

        verification_rows[key] = invalid

    require(
        set(verification_rows) == scope,
        "IVT verification scope does not match case."
    )

    total_invalid = 0
    deduction_cents = 0
    row_checks = []

    for key in sorted(scope):

        ssp_imps, ssp_revenue = ssp[key]
        dsp_imps, dsp_revenue = dsp[key]

        invalid = verification_rows[key]

        require(
            invalid == ssp_imps - dsp_imps,
            f"IVT count does not match discrepancy: {key}"
        )

        require(
            ssp_imps > 0,
            "Cannot calculate deduction without impressions."
        )

        # Exact integer-cent arithmetic.
        # Reject amounts requiring a rounding policy.
        numerator = invalid * ssp_revenue

        require(
            numerator % ssp_imps == 0,
            "Deduction requires a defined rounding policy."
        )

        calculated_deduction = numerator // ssp_imps

        require(
            calculated_deduction
            == ssp_revenue - dsp_revenue,
            f"IVT deduction does not match revenue gap: {key}"
        )

        total_invalid += invalid
        deduction_cents += calculated_deduction

        row_checks.append({
            "date": key[0],
            "ad_format": key[2],
            "invalid_impressions": invalid,
            "deduction_usd": from_cents(
                calculated_deduction
            )
        })

    require(
        total_invalid == claim["claimed_invalid_impressions"],
        "Verified IVT total differs from partner claim."
    )

    require(
        sum(ssp[key][0] for key in scope)
        == claim["reported_impressions"],
        "IVT reported impressions do not match."
    )

    require(
        sum(dsp[key][0] for key in scope)
        == claim["claimed_valid_impressions"],
        "IVT valid impressions do not match."
    )

    require(
        deduction_cents == to_cents(
            claim["claimed_deduction_usd"]
        ),
        "Calculated deduction differs from partner claim."
    )

    return {
        "verified_amount_usd": from_cents(
            deduction_cents
        ),
        "verified_invalid_impressions": total_invalid,
        "measurement_vendor": proof["measurement_vendor"],
        "liability_status": "Pending Finance determination",
        "row_checks": row_checks
    }


# --------------------------------------------
# 5. Verify revised DSP report
# --------------------------------------------

def validate_revised_report(
    ssp,
    original,
    revised,
    scope
):

    require(
        set(original) == set(revised),
        "Revised report contains missing or unexpected rows."
    )

    correction_cents = 0
    corrected_impressions = 0
    row_checks = []

    for key in sorted(original):

        original_imps, original_revenue = original[key]

        revised_imps, revised_revenue = revised[key]

        if key not in scope:

            require(
                original[key] == revised[key],
                f"Unexpected change outside case scope: {key}"
            )

            continue

        # The synthetic scenario expects full correction
        # to the SSP values within the affected scope.
        require(
            revised[key] == ssp[key],
            f"Revised record does not reconcile: {key}"
        )

        revenue_change = (
            revised_revenue - original_revenue
        )

        impression_change = (
            revised_imps - original_imps
        )

        require(
            revenue_change >= 0
            and impression_change >= 0,
            "Unexpected negative correction."
        )

        correction_cents += revenue_change
        corrected_impressions += impression_change

        row_checks.append({
            "date": key[0],
            "ad_format": key[2],
            "original_revenue_usd": from_cents(
                original_revenue
            ),
            "revised_revenue_usd": from_cents(
                revised_revenue
            ),
            "correction_usd": from_cents(
                revenue_change
            ),
            "corrected_impressions": impression_change
        })

    require(
        correction_cents > 0,
        "No positive revenue correction found."
    )

    return {
        "verified_amount_usd": from_cents(
            correction_cents
        ),
        "corrected_impressions": corrected_impressions,
        "original_dsp_total_usd": from_cents(
            total_revenue(original)
        ),
        "revised_dsp_total_usd": from_cents(
            total_revenue(revised)
        ),
        "row_checks": row_checks
    }


# --------------------------------------------
# 6. Complete case verification checks
# --------------------------------------------

def verify_case(
    ledger,
    period_id,
    case_id,
    root
):

    root = Path(root)

    summary = ledger.get_period_summary(period_id)

    require(
        summary["is_synthetic"] is True,
        "Only synthetic verification is supported."
    )

    case = get_case(root, case_id)

    require(
        case["partner"] == summary["partner"]
        and case["month"] == summary["month"],
        "Case does not belong to ledger period."
    )

    ssp, dsp = load_original_reports(root)

    validate_original_baseline(
        ssp, dsp, summary
    )

    scope = get_case_scope(case)

    require(
        scope.issubset(ssp)
        and scope.issubset(dsp),
        "Missing original records in case scope."
    )

    calculated_gap = sum(
        ssp[key][1] - dsp[key][1]
        for key in scope
    )

    ledger_cases = [
        item for item in summary["cases"]
        if item["case_id"] == case_id
    ]

    require(
        len(ledger_cases) == 1,
        "Financial case not found in ledger."
    )

    require(
        calculated_gap == to_cents(case["revenue_gap"])
        and calculated_gap == to_cents(
            ledger_cases[0]["original_gap_usd"]
        ),
        "Case discrepancy does not match original reports."
    )

    adjustments = [
        item for item in ledger.list_adjustments(period_id)
        if item["case_id"] == case_id
    ]

    require(
        len(adjustments) == 1,
        "Expected exactly one adjustment for the case."
    )

    adjustment = adjustments[0]

    contract, claim = get_contract_and_claim(
        root,
        case,
        adjustment
    )

    synthetic_dir = root / "data" / "synthetic"

    source_paths = [
        root / "data" / "raw" / SSP_FILENAME,
        root / "data" / "raw" / DSP_FILENAME,
        root / "data" / "processed" / "investigation_cases.csv",
        synthetic_dir / "partner_contracts.json"
    ]

    if adjustment["adjustment_type"] == "IVT_DEDUCTION":

        proof_path = (
            synthetic_dir / "ivt_verification.json"
        )

        proof = json.loads(
            proof_path.read_text(encoding="utf-8")
        )

        details = validate_ivt(
            ssp,
            dsp,
            scope,
            proof,
            claim,
            contract,
            case
        )

        source_paths.extend([
            proof_path,
            synthetic_dir / "ivt_evidence.json"
        ])

    elif (
        adjustment["adjustment_type"]
        == "DSP_REVENUE_CORRECTION"
    ):

        require(
            claim["evidence_type"] == "partner_response"
            and claim.get("adjustment_type")
            == "Revenue correction",
            "Missing partner correction claim."
        )

        revised_path = (
            synthetic_dir / REVISED_FILENAME
        )

        revised = load_normalized_rows(
            revised_path, "DSP"
        )

        details = validate_revised_report(
            ssp,
            dsp,
            revised,
            scope
        )

        require(
            to_cents(details["verified_amount_usd"])
            == to_cents(claim["claimed_adjustment_usd"]),
            "Revised report does not match promised correction."
        )

        source_paths.extend([
            revised_path,
            synthetic_dir / "partner_responses.json"
        ])

    else:

        raise ValueError(
            "Unsupported financial adjustment."
        )

    verified_cents = to_cents(
        details["verified_amount_usd"]
    )

    require(
        verified_cents == adjustment["amount_cents"]
        and verified_cents == calculated_gap,
        "Verified amount does not match proposed adjustment."
    )

    return {
        "period_id": period_id,
        "case_id": case_id,
        "adjustment_id": adjustment["adjustment_id"],
        "adjustment_type": adjustment["adjustment_type"],
        "partner": summary["partner"],
        "month": summary["month"],
        "contract_ref": contract["evidence_id"],
        "original_claim_ref": claim["evidence_id"],
        "case_gap_usd": from_cents(calculated_gap),
        "verification_checks": "PASSED",
        "details": details,
        "source_hashes": {
            str(path.relative_to(root)): file_hash(path)
            for path in source_paths
        },
        "financial_approval": False,
        "is_synthetic": True
    }


# --------------------------------------------
# 7. Record reviewed verification in ledger
# --------------------------------------------

def record_verification(
    ledger,
    report,
    reviewer,
    output_dir
):

    require(
        isinstance(reviewer, str)
        and bool(reviewer.strip()),
        "Reviewer name is required."
    )

    require(
        report["is_synthetic"] is True
        and report["verification_checks"] == "PASSED"
        and report["financial_approval"] is False,
        "Verification report is not eligible."
    )

    content = json.dumps(
        report,
        indent=4,
        sort_keys=True
    ).encode("utf-8")

    digest = hashlib.sha256(content).hexdigest()

    reference = f"VERIFY-{digest}"

    output_dir = Path(output_dir)

    output_dir.mkdir(
        parents=True,
        exist_ok=True
    )

    path = output_dir / f"{reference}.json"

    adjustments = ledger.list_adjustments(
        report["period_id"]
    )

    matches = [
        item for item in adjustments
        if item["adjustment_id"]
        == report["adjustment_id"]
    ]

    require(
        len(matches) == 1,
        "Adjustment not found for verification."
    )

    adjustment = matches[0]

    require(
        adjustment["case_id"] == report["case_id"]
        and adjustment["adjustment_type"]
        == report["adjustment_type"]
        and adjustment["amount_cents"]
        == to_cents(report["details"]["verified_amount_usd"]),
        "Verification report does not match adjustment."
    )

    if adjustment["status"] == "VERIFIED":

        require(
            adjustment["verification_ref"] == reference,
            "Adjustment already has a different verification."
        )

        require(
            path.exists()
            and path.read_bytes() == content,
            "Existing verification artifact is missing or altered."
        )

        return reference

    require(
        adjustment["status"] == "PROPOSED",
        "Only proposed adjustments can be verified."
    )

    if path.exists():

        require(
            path.read_bytes() == content,
            "Verification artifact content mismatch."
        )

    else:

        with path.open("xb") as file:

            file.write(content)

    ledger.verify_adjustment(
        adjustment_id=report["adjustment_id"],
        verification_ref=reference,
        notes=(
            "Reviewer accepted synthetic evidence "
            "consistency checks. Financial approval "
            "and liability decision remain pending. "
            f"Artifact: {path.name}"
        ),
        actor=reviewer.strip()
    )

    return reference
