
import json
from datetime import date
from pathlib import Path


EVIDENCE_FILES = {
    "contract": "partner_contracts.json",
    "ivt_report": "ivt_evidence.json",
    "partner_response": "partner_responses.json"
}


def parse_date(value):

    return date.fromisoformat(
        str(value)[:10]
    )


def normalize_partner(value):

    return str(value).strip().casefold()


class EvidenceStore:

    def __init__(self, evidence_dir):

        self.evidence_dir = Path(evidence_dir)
        self.records = []

        self.load_evidence()

    def load_evidence(self):

        records = []
        seen_ids = set()

        for expected_type, filename in EVIDENCE_FILES.items():

            path = self.evidence_dir / filename

            if not path.exists():
                raise FileNotFoundError(
                    f"Evidence file not found: {path}"
                )

            with open(path, "r", encoding="utf-8") as file:

                data = json.load(file)

            if not isinstance(data, list):

                raise ValueError(
                    f"Expected a list in {filename}"
                )

            for record in data:

                required_fields = {
                    "evidence_id",
                    "partner",
                    "evidence_type",
                    "is_synthetic"
                }

                if not required_fields.issubset(record):

                    raise ValueError(
                        f"Invalid evidence in {filename}"
                    )

                if record["evidence_type"] != expected_type:

                    raise ValueError(
                        f"Incorrect evidence type in {filename}"
                    )

                evidence_id = record["evidence_id"]

                if evidence_id in seen_ids:

                    raise ValueError(
                        f"Duplicate evidence ID: {evidence_id}"
                    )

                # This store is for synthetic testing only
                if record["is_synthetic"] is not True:

                    raise ValueError(
                        "Non-synthetic evidence is not allowed."
                    )

                if expected_type == "contract":

                    start = parse_date(
                        record["effective_from"]
                    )

                    end = parse_date(
                        record["effective_to"]
                    )

                else:

                    start = parse_date(
                        record["start_date"]
                    )

                    end = parse_date(
                        record["end_date"]
                    )

                if start > end:

                    raise ValueError(
                        f"Invalid evidence period: {evidence_id}"
                    )

                seen_ids.add(evidence_id)
                records.append(record)

        self.records = records

    def search(
        self,
        partner,
        start_date,
        end_date,
        ad_formats=None,
        evidence_type=None
    ):

        partner = normalize_partner(partner)

        start_date = parse_date(start_date)
        end_date = parse_date(end_date)

        if start_date > end_date:

            raise ValueError("Invalid case period.")

        requested_formats = {
            str(value).strip().casefold()
            for value in (ad_formats or [])
        }

        results = []

        for record in self.records:

            if normalize_partner(
                record["partner"]
            ) != partner:

                continue

            if (
                evidence_type is not None
                and record["evidence_type"] != evidence_type
            ):

                continue

            if record["evidence_type"] == "contract":

                record_start = parse_date(
                    record["effective_from"]
                )

                record_end = parse_date(
                    record["effective_to"]
                )

            else:

                record_start = parse_date(
                    record["start_date"]
                )

                record_end = parse_date(
                    record["end_date"]
                )

            # Check whether the date periods overlap
            if (
                record_start > end_date
                or record_end < start_date
            ):

                continue

            # Check relevant ad formats
            record_formats = {
                str(value).strip().casefold()
                for value in record.get("ad_formats", [])
            }

            if (
                requested_formats
                and record_formats
                and not requested_formats.intersection(
                    record_formats
                )
            ):

                continue

            results.append(record)

        return results
