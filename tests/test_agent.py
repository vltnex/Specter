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


class CriticSelfQuoteTest(unittest.TestCase):
    def test_rejection_with_own_line_is_not_accepted(self):
        class C:
            def ask(self, *a, **k):
                return {"reviews": [{"id": "F-1", "verdict": "rejected", "line": 1, "quote": Q3}]}
        line = pipeline.locate(DOC, {"quote": Q3})["line"]
        f = {"id": "F-1", "problem": "p", "evidence": [{"line": line, "quote": Q3}], "status": "unreviewed",
             "note": "", "req_ids": []}
        kept, dropped, _ = pipeline.critic(C(), "", DOC, [f])
        self.assertEqual((kept[0]["status"], dropped), ("doubtful", []))


class FixFirstTest(unittest.TestCase):
    def test_critical_then_major_with_fix(self):
        mk = lambda i, sev, line: {"id": i, "severity": sev, "status": "confirmed", "panel": None, "problem": "p" + i,
                                   "fix": "fix" + i, "question": "q", "evidence": [{"line": line, "quote": "x"}],
                                   "scope": "set", "kind": "other", "criterion": "c", "req_ids": [], "note": ""}
        fs = [mk("F-1", "minor", 1), mk("F-2", "major", 2), mk("F-3", "critical", 9)] +              [mk(f"F-{i}", "major", i) for i in range(4, 9)]
        top = report.fix_first(fs)
        self.assertEqual([f["id"] for f in top], ["F-3", "F-2", "F-4", "F-5", "F-6"])
        text = report.markdown({"requirements": [], "findings": fs, "dropped": [], "merged": 0,
                                "rejected_findings": 0, "rejected_requirements": 0}, {})
        self.assertIn("1. F-3, строка 9, критичный: pF-3 Исправление: fixF-3", text)


class WeakTest(unittest.TestCase):
    def test_merge_adds_second_place(self):
        one = {"line": 39, "quote": "a"}
        f = {"id": "F-1", "kind": "contradiction", "evidence": [one], "status": "unreviewed", "note": ""}
        g = {**f, "evidence": [one]}
        pipeline.mark_weak([g])
        self.assertEqual(g["status"], "doubtful")
        f["evidence"].append({"line": 40, "quote": "b"})  # критик склеил дубль со второй цитатой
        pipeline.mark_weak([f])
        self.assertEqual(f["status"], "unreviewed")


class OrchestratorTest(unittest.TestCase):
    def test_stage_order_and_trace(self):
        res = pipeline.run(FakeLLM(), DOC, lambda *_: None)
        done = [e for e in res["trace"] if e["status"] == "done"]
        stages = [e["stage"] for e in done]
        order = ["parse", "review", "verify", "critic", "panel", "questions"]
        self.assertEqual([s for s in order if s in stages], order)
        self.assertEqual(stages, sorted(stages, key=order.index))  # этапы не перемешаны
        starts = {e["agent"] for e in res["trace"] if e["status"] == "running"}
        self.assertEqual(starts, {e["agent"] for e in done})  # у каждого старта есть конец
        self.assertTrue(all("duration" in e and "found" in e for e in done))

    def test_parallel_failure_is_isolated(self):
        res = pipeline.run(FakeLLM(fail="интерфейсам"), DOC, lambda *_: None)
        self.assertEqual([x["agent"] for x in res["failed"]], ["ContractAgent"])
        self.assertEqual(len(res["findings"]), 1)  # остальные агенты отработали
        self.assertIn("failed", {e["status"] for e in res["trace"] if e["agent"] == "ContractAgent"})
        text = report.markdown(res, {})
        self.assertIn("Невыполненные проверки", text)
        self.assertIn("Проверка неполная", report.verdict(res["findings"], res["failed"])[0])

    def test_questions_link_to_findings(self):
        res = pipeline.run(FakeLLM(), DOC, lambda *_: None)
        ids = {f["id"] for f in res["findings"]}
        self.assertEqual(len(res["questions"]), 1)  # вопрос со ссылкой на F-99 отброшен
        self.assertTrue(all(set(q["finding_ids"]) <= ids for q in res["questions"]))

    def test_questions_fallback(self):
        res = pipeline.run(FakeLLM(fail="вопросов аналитику"), DOC, lambda *_: None)
        self.assertEqual(res["questions"][0]["finding_ids"], ["F-1"])
        self.assertNotEqual(res["questions_source"], "QuestionAgent")

    def test_parser_failure_stops_run(self):
        with self.assertRaises(Exception):
            pipeline.run(FakeLLM(fail="Выдели ВСЕ"), DOC, lambda *_: None)


if __name__ == "__main__":
    unittest.main()
