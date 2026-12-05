"""Validate the issued B1-v8 workbooks and prepare a private Streamlit assignment."""
import argparse
import csv
import json
from pathlib import Path

from openpyxl import load_workbook

from expert_review.export import normalize_k0
from expert_review.review import LEVELS, normalize_dataset

CODES = "ABCDEFGH"
RECOGNITION = "Узнаёте это предложение или текст?"
COMMENT = "Комментарий (необязательно)"
ALLOWED_K0 = {"да", "нет", "не ясно"}


class ImportIssues(ValueError):
    pass


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def workbook_rows(path):
    book = load_workbook(path, read_only=True)
    try:
        rows = book["Карточки"].values
        headers = next(rows)
        return [dict(zip(headers, row)) for row in rows]
    finally:
        book.close()


def unique_rows(rows, fields, name, issues):
    indexed = {}
    for number, row in enumerate(rows, start=2):
        key = tuple(row.get(field) for field in fields)
        if not all(key):
            issues.append(f"{name} row {number}: missing identifier")
        elif key in indexed:
            issues.append(f"{name} row {number}: duplicate identifier {key}")
        else:
            indexed[key] = row
    return indexed


def require_keys(table, expected, name, issues):
    for key in expected - table.keys():
        issues.append(f"{name}: missing {key}")
    for key in table.keys() - expected:
        issues.append(f"{name}: unexpected {key}")


def prepare(sheets, source, issued, response, expert_id, questionnaire_version):
    issues = []
    target_rows = unique_rows(workbook_rows(issued), ("Карточка",), "Issued K0", issues)
    responses = unique_rows(read_csv(response), ("Карточка",), "K0 answers", issues)
    workbooks = {
        level: unique_rows(workbook_rows(sheets / f"B1-v8-vep-{level}.xlsx"),
                           ("Карточка",), level, issues)
        for level in LEVELS
    }
    labels = unique_rows(read_csv(sheets / "option-labels-internal.csv"),
                         ("target_id", "level", "option_code"), "Candidate metadata", issues)
    spans = unique_rows(read_csv(source / "context-views-internal.csv"),
                        ("target_id", "level"), "Context metadata", issues)

    if len(target_rows) != 30:
        issues.append(f"Issued K0: expected 30 unique cards, found {len(target_rows)}")
    for name, table in {"K0 answers": responses, **workbooks}.items():
        require_keys(table, set(target_rows), name, issues)
        if tuple(table) != tuple(target_rows) and table.keys() == target_rows.keys():
            issues.append(f"{name}: card order differs from the issued K0 workbook")

    expected_labels = set()
    cards = []
    k0_rows = []
    candidates_count = filled_count = 0
    for key, issued_row in target_rows.items():
        target, = key
        answer = responses.get(key, {})
        for field in ("Словоформа", "Контекст"):
            if not issued_row.get(field) or issued_row[field] != answer.get(field):
                issues.append(f"{target}: K0 answer differs from the issued card in {field}")

        options = []
        ratings = {}
        for code in CODES:
            column = f"Вариант {code}"
            shown_label = issued_row.get(column) or ""
            if shown_label != (answer.get(column) or ""):
                issues.append(f"{target} {code}: K0 candidate label differs from the issued card")
            value = answer.get(f"{code} допустим?") or ""
            if shown_label:
                candidates_count += 1
                if value.strip().casefold() not in ALLOWED_K0:
                    issues.append(f"{target} {code}: missing or invalid K0 rating")
                else:
                    filled_count += 1
                    ratings[code] = value
                label_row = labels.get((target, "K0", code), {})
                label = label_row.get("label_ru")
                issued_label = f"{code}. {issued_row['Словоформа']} — {label}"
                if not label_row.get("gramset") or issued_label != shown_label:
                    issues.append(f"{target} {code}: invalid issued candidate metadata")
                options.append({"code": code, "label": label, "gramsetId": label_row.get("gramset")})
                expected_labels.update((target, level, code) for level in ("K0", *LEVELS))
            elif value.strip():
                issues.append(f"{target} {code}: rating for a candidate absent from the issued card")

            for level, table in workbooks.items():
                if (table.get(key, {}).get(column) or "") != shown_label:
                    issues.append(f"{target} {level} {code}: candidate slot differs from issued K0")
                if shown_label:
                    level_label = labels.get((target, level, code), {})
                    if (level_label.get("gramset"), level_label.get("label_ru")) != (
                        label_row.get("gramset"), label_row.get("label_ru")
                    ):
                        issues.append(f"{target} {level} {code}: candidate metadata differs from issued K0")

        if not options:
            issues.append(f"{target}: no issued candidates")

        views = {}
        for level in LEVELS:
            view = spans.get((target, level), {})
            repeats = view.get("repeat_of_level")
            context = workbooks[level].get(key, {}).get("Контекст")
            if view.get("requires_new_answer") == "0" and repeats in views:
                views[level] = {"repeatOf": repeats}
            elif (view.get("requires_new_answer") == "1" and context
                  and f"[{issued_row.get('Словоформа')}]" in context):
                views[level] = {"context": context}
            else:
                issues.append(f"{target} {level}: missing or invalid context metadata")

        recognized = (answer.get(RECOGNITION) or "").strip().casefold()
        if recognized not in {"", "да", "нет"}:
            issues.append(f"{target}: invalid recognition response")
        cards.append({"id": target, "options": options, "views": views})
        k0_rows.append({
            "card_id": target, "answers": ratings,
            "recognition": {"да": True, "нет": False}.get(recognized),
            "comment": answer.get(COMMENT) or "",
        })

    require_keys(labels, expected_labels, "Candidate metadata", issues)
    require_keys(spans, {(key[0], level) for key in target_rows for level in ("K0", *LEVELS)},
                 "Context metadata", issues)
    if candidates_count != 98 or filled_count != 98:
        issues.append(f"Expected 98 issued candidates and ratings, found {candidates_count} and {filled_count}")
    if issues:
        raise ImportIssues("\n".join(sorted(set(issues))))

    identity = {"dataset_id": "B1-v8", "dataset_version": "1", "expert_id": expert_id}
    dataset = {**identity, "questionnaire_version": questionnaire_version, "cards": cards}
    k0 = {**identity, "questionnaire_version": "K0-spreadsheet-1",
          "source": "spreadsheet", "responses": k0_rows}
    validated = normalize_dataset(json.loads(json.dumps(dataset, ensure_ascii=False)))
    normalize_k0(k0, validated)
    return dataset, k0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sheets", type=Path, required=True)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--issued", type=Path, required=True)
    parser.add_argument("--response", type=Path, required=True)
    parser.add_argument("--timing", type=Path, required=True)
    parser.add_argument("--expert-id", required=True)
    parser.add_argument("--questionnaire-version", default="B1-context-1")
    parser.add_argument("--output-dir", type=Path, help="New private directory; omit for validation only")
    args = parser.parse_args()
    try:
        dataset, k0 = prepare(args.sheets, args.source, args.issued, args.response,
                              args.expert_id, args.questionnaire_version)
        timing = args.timing.read_bytes()
        if not timing or not timing.decode("utf-8-sig").strip():
            raise ValueError("K0 timing file is empty")
        if args.output_dir:
            args.output_dir.mkdir(mode=0o700)
            for name, data in (("dataset.json", dataset), ("k0.json", k0)):
                (args.output_dir / name).write_text(
                    json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
                )
            (args.output_dir / "k0-time.txt").write_bytes(timing)
    except (OSError, ValueError, KeyError) as error:
        parser.exit(1, f"{error}\n")
    print("Validated 30 cards and 98 K0 candidate ratings; checked the separate timing file.")


if __name__ == "__main__":
    main()
