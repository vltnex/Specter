"""python -m unittest"""
import unittest
from pathlib import Path

from agent import pipeline, report
from agent.reader import read_lines
from tests.fake import Q3, FakeLLM

DOC = read_lines(str(Path(__file__).resolve().parent.parent / "docs" / "requirements.md"))


class QuoteTest(unittest.TestCase):
    def test_found(self):
        self.assertIn(Q3, DOC[pipeline.locate(DOC, {"quote": Q3, "line": 1})["line"] - 1])

    def test_across_pdf_lines(self):
        lines = ["Заголовок", "максимум один такой", "", "push за календарный месяц"]
        self.assertEqual(pipeline.locate(lines, {"quote": Q3})["line"], 2)

    def test_invented(self):
        self.assertIsNone(pipeline.locate(DOC, {"quote": "такого текста нет"}))


class PipelineTest(unittest.TestCase):
    def setUp(self):
        self.res = pipeline.run(FakeLLM(), DOC, lambda *_: None)

    def test_filters_and_panel(self):
        self.assertEqual((self.res["rejected_findings"], self.res["rejected_requirements"]), (1, 1))
        f = self.res["findings"][0]
        self.assertEqual(f["status"], "confirmed")
        self.assertEqual(sorted(f["panel"]["tally"].values()), [2, 3])
        self.assertTrue(f["panel"]["split"])

    def test_unchecked_is_visible(self):
        self.assertFalse(self.res["requirements"][1]["checked"])
        text = report.markdown(self.res, {"Документ": "x"})
        for part in ("Паспорт прогона", "Нарезка требований", "Проверка всего набора", "Сводка", "Итог"):
            self.assertIn(part, text)

    def test_html_escaped(self):
        self.res["findings"][0]["problem"] = "<script>"
        self.assertNotIn("<script>", report.html_page(self.res, {}))


class CriticTest(unittest.TestCase):
    def test_rejection_needs_quote(self):
        class C:
            def ask(self, *a, **k):
                return {"reviews": [{"id": "F-1", "verdict": "rejected", "quote": "нет такого"}]}
        f = {"id": "F-1", "problem": "p", "evidence": [], "status": "unreviewed", "note": "", "req_ids": []}
        kept, dropped, _ = pipeline.critic(C(), "", DOC, [f])
        self.assertEqual((kept[0]["status"], dropped), ("doubtful", []))


if __name__ == "__main__":
    unittest.main()
