import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

from expert_review.review import LEVELS
from tools.prepare_b1 import COMMENT, CODES, RECOGNITION, ImportIssues, prepare


class ImportTests(unittest.TestCase):
    def setUp(self):
        self.issued, self.responses, self.labels, self.spans = [], [], [], []
        self.issued_path = Path("issued.xlsx")
        for number in range(30):
            card = f"card-{number:02}"
            row = {"Карточка": card, "Словоформа": "слово", "Контекст": "[слово]"}
            answer = {RECOGNITION: "нет" if number == 0 else "", COMMENT: ""}
            for code in CODES[:4 if number < 8 else 3]:
                row[f"Вариант {code}"] = f"{code}. слово — Общая метка"
                answer[f"{code} допустим?"] = "не ясно" if code == "A" else "нет"
                for level in ("K0", *LEVELS):
                    self.labels.append({"target_id": card, "level": level, "option_code": code,
                                        "gramset": code, "label_ru": "Общая метка"})
            self.issued.append(row)
            self.responses.append({**row, **answer})
            for level in ("K0", *LEVELS):
                self.spans.append({"target_id": card, "level": level, "requires_new_answer": "1"})

        workbooks = {self.issued_path: self.issued}
        workbooks.update({Path(f"B1-v8-vep-{level}.xlsx"): [
            {**row, "Контекст": f"{level} [слово]"} for row in self.issued
        ] for level in LEVELS})
        tables = {Path("response.csv"): self.responses,
                  Path("option-labels-internal.csv"): self.labels,
                  Path("context-views-internal.csv"): self.spans}
        self.stack_patch(patch("tools.prepare_b1.workbook_rows", side_effect=workbooks.__getitem__))
        self.stack_patch(patch("tools.prepare_b1.read_csv", side_effect=tables.__getitem__))

    def stack_patch(self, patcher):
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_import(self):
        return prepare(Path("."), Path("."), self.issued_path, Path("response.csv"), "demo", "demo-1")

    def test_equal_labels_keep_codes_gramsets_and_ratings_separate(self):
        dataset, k0 = self.run_import()
        a, b = dataset["cards"][0]["options"][:2]
        self.assertEqual(a["label"], b["label"])
        self.assertEqual((a["code"], a["gramsetId"]), ("A", "A"))
        self.assertEqual((b["code"], b["gramsetId"]), ("B", "B"))
        answer = k0["responses"][0]
        self.assertEqual((answer["answers"]["A"], answer["answers"]["B"]), ("не ясно", "нет"))
        self.assertIs(answer["recognition"], False)
        self.assertIsNone(k0["responses"][1]["recognition"])
        self.assertNotIn("submitted_at", answer)

    def test_collects_candidate_and_response_problems_before_import(self):
        self.responses[0]["B допустим?"] = ""
        bad_label = deepcopy(self.labels[0])
        bad_label["gramset"] = "changed"
        self.labels[1] = {**bad_label, "level": "K1"}
        with self.assertRaises(ImportIssues) as caught:
            self.run_import()
        self.assertIn("card-00 B: missing or invalid K0 rating", str(caught.exception))
        self.assertIn("card-00 K1 A: candidate metadata differs", str(caught.exception))
