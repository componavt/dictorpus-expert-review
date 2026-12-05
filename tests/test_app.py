import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from expert_review.review import blank_response, load_dataset, save_draft
from expert_review.storage import SQLiteStore, StorageError

APP = Path(__file__).resolve().parents[1] / "app.py"


class AppTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name)
        self.database = self.directory / "progress.sqlite3"
        self.dataset = self.directory / "demo.json"
        self.dataset.write_bytes((APP.parent / "fixtures/demo.json").read_bytes())
        environment = patch.dict("os.environ", {
            "REVIEW_DB_PATH": str(self.database),
            "REVIEW_DATASET_PATH": str(self.dataset),
            "REVIEW_K0_PATH": "",
            "REVIEW_POSTGRES_DSN": "",
        })
        environment.start()
        self.addCleanup(environment.stop)

    def test_new_session_restores_partial_draft(self):
        app = AppTest.from_file(str(APP)).run()
        self.assertFalse(app.exception)
        app.button[0].click().run()
        self.assertIn("Отметьте допустимость", app.error[0].value)
        for radio in app.radio[:2]:
            radio.set_value("yes")
        app.radio[2].set_value("insufficient").run()
        app.button[0].click().run()

        app.radio[1].set_value("no").run()
        app.text_input[0].set_value("Часть ответа.").run()
        self.assertIn("Черновик сохранён", [caption.value for caption in app.caption])

        reopened = AppTest.from_file(str(APP)).run()
        self.assertFalse(reopened.exception)
        self.assertIn("лежала", reopened.get("html")[0].proto.body)
        self.assertEqual([radio.value for radio in reopened.radio[:3]], ["yes", "no", None])
        self.assertEqual(reopened.text_input[0].value, "Часть ответа.")

    def test_offer_only_available_decisions_and_confirm_single_candidate(self):
        app = AppTest.from_file(str(APP)).run()
        self.assertEqual(len(app.radio[2].options), 2)
        app.radio[0].set_value("unclear")
        app.radio[1].set_value("yes").run()
        self.assertIn("Да, один разбор", app.radio[2].options)
        self.assertNotIn("Несколько разборов одинаково обоснованы", app.radio[2].options)
        app.radio[2].set_value("single").run()
        self.assertEqual(len(app.radio), 3)
        self.assertTrue(any(caption.value.startswith("Будет выбран B") for caption in app.caption))
        app.button[0].click().run()
        self.assertFalse(app.get("download_button"))
        self.assertEqual([radio.value for radio in app.radio], ["unclear", "yes", None])
        app.radio[0].set_value("yes")
        app.radio[1].set_value("no").run()
        app.radio[2].set_value("single").run()
        app.button[0].click().run()
        _, progress = SQLiteStore(self.database, load_dataset(self.dataset)).load()
        self.assertEqual([row["selected"] for row in progress["submitted"]], [["B"], ["A"]])
        self.assertEqual(progress["submitted"][1]["prefilled_from_level"], "K1")

    def test_switch_from_multiple_to_single_requests_explicit_candidate(self):
        app = AppTest.from_file(str(APP)).run()
        app.radio[0].set_value("yes")
        app.radio[1].set_value("yes").run()
        app.radio[2].set_value("multiple").run()
        app.checkbox[0].check()
        app.checkbox[1].check().run()
        app.radio[2].set_value("single").run()
        self.assertIsNone(app.radio[3].value)
        app.button[0].click().run()
        self.assertIn("Выберите один", app.error[0].value)

    def test_failed_submission_keeps_level_and_can_retry(self):
        app = AppTest.from_file(str(APP)).run()
        app.radio[0].set_value("yes")
        app.radio[1].set_value("yes").run()
        app.radio[2].set_value("multiple").run()
        app.checkbox[0].check().run()
        app.button[0].click().run()
        self.assertIn("хотя бы два", app.error[0].value)
        app.checkbox[1].check().run()
        with patch.object(SQLiteStore, "save", side_effect=StorageError("test failure")):
            app.button[0].click().run()
        self.assertIn("Не удалось сохранить", app.error[0].value)
        self.assertNotIn("Черновик сохранён", [caption.value for caption in app.caption])
        self.assertNotIn("лежала", app.get("html")[0].proto.body)
        app.button[0].click().run()
        self.assertFalse(app.exception)
        self.assertIn("лежала", app.get("html")[0].proto.body)

    def test_retracted_candidate_stops_counting_as_selected(self):
        app = AppTest.from_file(str(APP)).run()
        app.radio[0].set_value("yes")
        app.radio[1].set_value("yes").run()
        app.radio[2].set_value("single").run()
        app.radio[3].set_value("A").run()
        app.radio[0].set_value("no").run()
        app.button[0].click().run()
        self.assertIn("Укажите, можно ли", app.error[0].value)
        self.assertNotIn("лежала", app.get("html")[0].proto.body)

    def test_hidden_recognition_and_final_only_csv(self):
        store = SQLiteStore(self.database, load_dataset(self.dataset))
        revision, progress = store.load()
        store.save(revision, save_draft(
            progress, {**blank_response(), "recognition": False}, "2026-12-05T12:00:00+00:00"
        ))
        for _ in range(9):
            app = AppTest.from_file(str(APP)).run()
            self.assertFalse(app.get("download_button"))
            self.assertFalse(any("Узнаёте" in radio.label for radio in app.radio))
            app.radio[0].set_value("no")
            app.radio[1].set_value("no")
            app.radio[2].set_value("missing").run()
            app.button[0].click().run()
        app = AppTest.from_file(str(APP)).run()
        download, = app.get("download_button")
        self.assertEqual(download.proto.label, "Скачать ответы (CSV)")
        self.assertIs(store.load()[1]["submitted"][0]["recognition"], False)
        self.assertIsNone(store.load()[1]["submitted"][1]["recognition"])

    def test_replaced_dataset_stops_resume(self):
        app = AppTest.from_file(str(APP)).run()
        app.radio[0].set_value("yes").run()
        raw = json.loads(self.dataset.read_text())
        raw["cards"].reverse()
        self.dataset.write_text(json.dumps(raw), encoding="utf-8")
        reopened = AppTest.from_file(str(APP)).run()
        self.assertIn("Набор карточек изменился", reopened.error[0].value)
        self.assertFalse(reopened.button)

    def test_second_session_cannot_overwrite_latest_draft(self):
        first = AppTest.from_file(str(APP)).run()
        second = AppTest.from_file(str(APP)).run()
        first.radio[0].set_value("yes").run()
        second.radio[0].set_value("no").run()
        self.assertEqual(second.radio[0].value, "yes")
        self.assertIn("другой вкладке", second.warning[0].value)

    def test_rerun_after_own_commit_keeps_current_input(self):
        app = AppTest.from_file(str(APP)).run()
        initial_snapshot = app.session_state["snapshot"]
        app.radio[1].set_value("yes").run()
        app.session_state["snapshot"] = initial_snapshot
        app.radio[2].set_value("single").run()
        self.assertFalse(app.warning)
        self.assertEqual(app.radio[2].value, "single")
