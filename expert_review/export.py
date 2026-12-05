import csv
import io
import json

from expert_review.review import IDENTITY_FIELDS, LEVELS, PREFILL_QUESTIONNAIRE_VERSION, option_codes

CSV_FIELDS = (
    *IDENTITY_FIELDS, "card_id", "level", "candidate_code", "gramset_id", "candidate_label",
    "answer", "decision", "selected", "comment", "proposed_analysis", "recognition",
    "source", "status", "submitted_at", "repeat_of_level", "evaluated_at", "full_context",
)
PREFILL_CSV_FIELDS = ("prefilled_from_level", "changed_from_prefill")


def load_k0(path, dataset):
    return normalize_k0(json.loads(path.read_text(encoding="utf-8-sig")), dataset)


def normalize_k0(imported, dataset):
    for field in ("dataset_id", "dataset_version", "expert_id"):
        if imported[field] != dataset[field]:
            raise ValueError(f"K0 identity mismatch: {field}")
    if not imported["source"] or not imported["questionnaire_version"]:
        raise ValueError("Missing K0 source or questionnaire version")
    cards = {card["id"]: card for card in dataset["cards"]}
    records = {}
    for row in imported["responses"]:
        card_id = row["card_id"]
        if card_id not in cards or card_id in records:
            raise ValueError(f"Invalid K0 card identifier: {card_id}")
        answers = row["answers"]
        if not set(answers) <= option_codes(cards[card_id]):
            raise ValueError(f"Invalid K0 candidate identifier: {card_id}")
        records[card_id] = {
            "questionnaire_version": imported["questionnaire_version"],
            "source": imported["source"],
            "status": "imported",
            "answers": answers,
            "comment": row.get("comment"),
            "recognition": row.get("recognition"),
            "submitted_at": row.get("submitted_at"),
        }
    return records


def export_document(dataset, progress, k0=None):
    identity = {field: dataset[field] for field in IDENTITY_FIELDS}
    submitted = {(row["card_id"], row["level"]): row for row in progress["submitted"]}
    records = []
    for card in dataset["cards"]:
        card_id = card["id"]
        full_level = card["views"]["FULL"].get("repeatOf", "FULL")
        for level in ("K0", *LEVELS):
            record = None
            if level == "K0":
                record = (k0 or {}).get(card_id)
            else:
                repeat_of = card["views"][level].get("repeatOf")
                if repeat_of and (card_id, repeat_of) in submitted:
                    record = {
                        "source": "repeated_context",
                        "status": "repeated",
                        "repeat_of_level": repeat_of,
                        "evaluated_at": submitted[card_id, repeat_of]["submitted_at"],
                    }
                if (card_id, level) in submitted:
                    record = {"source": "mini_app", "status": "submitted", **submitted[card_id, level]}
            if record is not None:
                prefill_level = record.get("prefilled_from_level")
                prefill = submitted[(card_id, prefill_level)]["answers"] if prefill_level else None
                candidates = [
                    {
                        "candidate_code": option["code"],
                        "gramset_id": option.get("gramsetId"),
                        "candidate_label": option["label"],
                        "answer": record.get("answers", {}).get(option["code"]),
                        "selected": (option["code"] in record["selected"]
                                     if record.get("decision") in {"single", "multiple"} else None),
                        **({"changed_from_prefill": record["answers"][option["code"]] != prefill[option["code"]]}
                           if prefill is not None else {}),
                    }
                    for option in card["options"]
                ]
                records.append({
                    **identity, "card_id": card_id, "level": level,
                    "full_context": level in {full_level, "FULL"},
                    **{key: value for key, value in record.items() if key != "answers"},
                    "candidates": candidates,
                })
    return {"schema_version": 1, **identity, "records": records}


def csv_cell(value):
    # Keep user-entered text inert when a spreadsheet opens the CSV.
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def export_files(dataset, progress, k0=None):
    document = export_document(dataset, progress, k0)
    buffer = io.StringIO(newline="")
    fields = CSV_FIELDS
    if dataset["questionnaire_version"] == PREFILL_QUESTIONNAIRE_VERSION:
        fields += PREFILL_CSV_FIELDS
    writer = csv.DictWriter(buffer, fieldnames=fields)
    writer.writeheader()
    for record in document["records"]:
        for candidate in record["candidates"]:
            row = {**record, **candidate}
            writer.writerow({field: csv_cell(row.get(field)) for field in fields})
    return buffer.getvalue().encode("utf-8-sig"), (
        json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    ).encode("utf-8")
