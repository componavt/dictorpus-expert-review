import csv
import io
import json
import sqlite3
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path

from expert_review.export import export_files, load_k0
from expert_review.review import (
    InvalidResponse,
    blank_response,
    load_dataset,
    save_draft,
    sequence,
    submit,
)
from expert_review.storage import DatasetMismatch, SQLiteStore, WriteConflict

DEMO = Path(__file__).resolve().parents[1] / "fixtures/demo.json"
NOW = "2026-12-05T12:00:00+00:00"


class ReviewTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.dataset = load_dataset(DEMO)
        self.steps = sequence(self.dataset)
        self.database = self.directory / "review.sqlite3"
        self.store = SQLiteStore(self.database, self.dataset)

    def test_reopens_at_saved_level_with_partial_draft(self):
        revision, progress = self.store.load()
        response = {**blank_response(), "answers": {"A": "yes", "B": "yes"},
                    "decision": "insufficient"}
        revision = self.store.save(revision, submit(progress, self.steps[0], response, NOW))
        response = {**blank_response(), "answers": {"A": "yes"}, "comment": "Часть ответа."}
        self.store.save(revision, save_draft(self.store.load()[1], response, NOW))

        reopened = SQLiteStore(self.database, self.dataset)
        _, progress = reopened.load()
        step = self.steps[len(progress["submitted"])]
        self.assertEqual((step.card["id"], step.level), ("demo-01", "K2"))
        self.assertEqual(progress["draft"], response)
        self.assertEqual(progress["draft_saved_at"], NOW)
        self.assertNotIn("Часть ответа.", export_files(self.dataset, progress)[1].decode())
        with self.assertRaises(InvalidResponse):
            submit(progress, step, response, NOW)
        self.assertEqual(reopened.load()[1], progress)

    def test_all_decisions_validate_candidate_count_and_eligibility(self):
        step = self.steps[0]
        _, progress = self.store.load()
        incomplete = {**blank_response(), "answers": {"A": "yes", "B": "no"}}
        cases = [
            (None, [], False),
            ("single", [], False),
            ("single", ["B"], False),
            ("single", ["A"], True),
            ("multiple", ["A"], False),
            ("multiple", ["A", "B"], False),
            ("multiple", ["A", "A"], False),
            ("insufficient", ["A"], False),
            ("insufficient", [], True),
            ("missing", ["A"], False),
            ("missing", [], True),
        ]
        for decision, selected, valid in cases:
            with self.subTest(decision=decision, selected=selected):
                response = {**incomplete, "decision": decision, "selected": selected}
                if valid:
                    updated = submit(progress, step, response, NOW)
                    self.assertEqual(updated["submitted"][0]["selected"], selected)
                    self.assertEqual(updated["draft"], blank_response())
                else:
                    with self.assertRaises(InvalidResponse):
                        submit(progress, step, response, NOW)
        response = {**incomplete, "answers": {"A": "yes", "B": "yes"},
                    "decision": "multiple", "selected": ["A", "B"]}
        self.assertEqual(submit(progress, step, response, NOW)["submitted"][0]["selected"], ["A", "B"])

    def test_stale_write_cannot_replace_submitted_level(self):
        revision, progress = self.store.load()
        other = SQLiteStore(self.database, self.dataset)
        response = {**blank_response(), "answers": {"A": "unclear", "B": "no"},
                    "decision": "missing"}
        submitted = submit(progress, self.steps[0], response, NOW)
        self.store.save(revision, submitted)
        with self.assertRaises(WriteConflict):
            other.save(revision, save_draft(progress, response, NOW))
        self.assertEqual(other.load(), (1, submitted))
        next_revision = self.store.save(1, submitted)
        with self.assertRaises(WriteConflict):
            other.save(1, progress)
        self.assertEqual(other.load(), (next_revision, submitted))

    def test_assignments_have_separate_progress(self):
        revision, progress = self.store.load()
        self.store.save(revision, save_draft(progress, {**blank_response(), "comment": "Demo"}, NOW))
        for key in ("dataset_id", "dataset_version", "questionnaire_version", "expert_id"):
            with self.subTest(key=key):
                store = SQLiteStore(self.database, {**self.dataset, key: "other"})
                self.assertEqual(store.load(), (0, progress))

    def test_fingerprint_catches_changed_order_and_candidates_under_same_version(self):
        revision, progress = self.store.load()
        self.store.save(revision, save_draft(progress, {**blank_response(), "comment": "Draft"}, NOW))
        reordered = deepcopy(self.dataset)
        reordered["cards"].reverse()
        changed = deepcopy(self.dataset)
        changed["cards"][0]["options"][0]["label"] = "Different candidate"
        for dataset in (reordered, changed):
            with self.assertRaises(DatasetMismatch):
                SQLiteStore(self.database, dataset).load()
        self.assertEqual(self.store.load()[1]["draft"]["comment"], "Draft")

    def test_original_demo_progress_without_fingerprint_is_readable(self):
        old_dataset = {**self.dataset, "questionnaire_version": "B1-context-1"}
        old_store = SQLiteStore(self.database, old_dataset)
        _, progress = old_store.load()
        response = {**blank_response(), "answers": {"A": "yes", "B": "no"}, "decision": "insufficient"}
        legacy = submit(progress, self.steps[0], response, NOW)
        del legacy["submitted"][0]["source"]
        with sqlite3.connect(self.database) as connection:
            connection.execute("INSERT INTO progress VALUES (?, 1, ?)", (old_store.key, json.dumps(legacy)))
        self.assertEqual(old_store.load(), (1, legacy))
        _, json_data = export_files(old_dataset, legacy)
        self.assertEqual(json.loads(json_data)["records"][0]["source"], "mini_app")
        old_store.save(1, legacy)
        self.assertEqual(old_store.load(), (2, legacy))

    def test_prefill_leaves_second_question_empty_and_records_edits(self):
        _, progress = self.store.load()
        k1, k2 = self.steps[:2]
        first = {**blank_response(), "answers": {"A": "no", "B": "yes"},
                 "decision": "single", "selected": ["B"], "comment": "K1"}
        progress = submit(progress, k1, first, NOW, next_step=k2)
        self.assertEqual(progress["draft"], {
            **blank_response(), "answers": first["answers"], "prefilled_from_level": "K1",
        })
        second = {**progress["draft"], "answers": {"A": "yes", "B": "yes"},
                  "decision": "single", "selected": ["A"]}
        progress = submit(progress, k2, second, NOW, next_step=self.steps[4])
        self.assertEqual(progress["draft"], blank_response())
        csv_data, _ = export_files(self.dataset, progress)
        rows = list(csv.DictReader(io.StringIO(csv_data.decode("utf-8-sig"))))
        self.assertEqual([row["prefilled_from_level"] for row in rows], ["", "", "K1", "K1"])
        self.assertEqual([row["changed_from_prefill"] for row in rows], ["", "", "True", "False"])

    def test_export_links_skipped_levels_to_evaluated_fragment(self):
        self.assertEqual(
            [(step.card["id"], step.level, step.full_context) for step in self.steps],
            [
                ("demo-01", "K1", False), ("demo-01", "K2", False),
                ("demo-01", "K3", False), ("demo-01", "FULL", True),
                ("demo-02", "K1", False), ("demo-02", "K2", True),
                ("demo-03", "K1", False), ("demo-03", "K2", False), ("demo-03", "K3", True),
            ],
        )
        _, progress = self.store.load()
        double = {**blank_response(), "answers": {"A": "yes", "B": "yes"},
                  "decision": "multiple", "selected": ["A", "B"], "comment": 'Строка, "цитата"'}
        for step in self.steps:
            progress = submit(progress, step, double, NOW)
        csv_data, json_data = export_files(self.dataset, progress)
        records = json.loads(json_data)["records"]
        repeats = [row for row in records if row["status"] == "repeated"]
        self.assertEqual(
            [(row["card_id"], row["level"], row["repeat_of_level"]) for row in repeats],
            [("demo-02", "K3", "K2"), ("demo-02", "FULL", "K2"), ("demo-03", "FULL", "K3")],
        )
        self.assertEqual(repeats[1]["evaluated_at"], NOW)
        self.assertTrue(repeats[1]["full_context"])
        self.assertIsNone(repeats[1]["candidates"][0]["answer"])
        rows = list(csv.DictReader(io.StringIO(csv_data.decode("utf-8-sig"))))
        self.assertEqual(len(rows), 24)
        self.assertEqual(rows[0]["comment"], double["comment"])
        self.assertEqual(rows[0]["candidate_code"], "A")
        self.assertEqual(rows[0]["questionnaire_version"], self.dataset["questionnaire_version"])
        self.assertEqual(rows[0]["selected"], "True")
        self.assertEqual(rows[0]["source"], "streamlit")

    def test_k0_import_retains_source_scale_and_missing_cells(self):
        path = self.directory / "k0.json"
        imported = {
            "dataset_id": "B1-demo", "dataset_version": "1", "expert_id": "demo",
            "questionnaire_version": "K0-spreadsheet-1", "source": "spreadsheet",
            "responses": [{"card_id": "demo-01", "answers": {"A": "не ясно"},
                           "recognition": False, "comment": "Исходный ответ"}],
        }
        path.write_text(json.dumps(imported), encoding="utf-8")
        k0 = load_k0(path, self.dataset)
        _, progress = self.store.load()
        response = {**blank_response(), "answers": {"A": "yes", "B": "no"}, "decision": "insufficient"}
        for step in self.steps:
            progress = submit(progress, step, response, NOW)
        csv_data, json_data = export_files(self.dataset, progress, k0)
        records = json.loads(json_data)["records"]
        record = records[0]
        self.assertEqual((record["level"], record["status"], record["source"]),
                         ("K0", "imported", "spreadsheet"))
        self.assertEqual(record["questionnaire_version"], "K0-spreadsheet-1")
        self.assertFalse(record["recognition"])
        self.assertEqual([option["answer"] for option in record["candidates"]], ["не ясно", None])
        self.assertNotIn("decision", record)
        self.assertEqual(self.steps[0].level, "K1")
        rows = list(csv.DictReader(io.StringIO(csv_data.decode("utf-8-sig"))))
        self.assertEqual([row["answer"] for row in rows[:2]], ["не ясно", ""])
        self.assertEqual([row["recognition"] for row in rows[:3]], ["False", "False", ""])
        self.assertEqual({row["source"] for row in rows}, {"streamlit", "spreadsheet", "repeated_context"})
        path.write_text(json.dumps({**imported, "expert_id": "other"}), encoding="utf-8")
        with self.assertRaises(ValueError):
            load_k0(path, self.dataset)
