"""Заглушка вместо модели для тестов. Это не результаты агента."""
import json

Q3 = "максимум один такой push за календарный месяц"
Q4 = "независимо от истории предыдущей настройки"
OPTIONS = ["Второй push не придет", "Придет второй push"]


class FakeLLM:
    model, calls, cached = "ЗАГЛУШКА, не настоящий прогон", 0, 0

    def ask(self, system, user, temperature=0.1, salt=""):
        if "Выдели ВСЕ" in system:
            return {"requirements": [
                {"doc_id": "Ф-3", "summary": "один push в месяц", "line": 1, "quote": Q3},
                {"doc_id": "Ф-4", "summary": "смена порога", "line": 1, "quote": Q4},
                {"summary": "выдумка", "line": 1, "quote": "такого текста нет"}]}
        if "НАБОР" in system:
            return {"findings": [
                {"req_ids": ["R-1", "R-2"], "kind": "contradiction", "severity": "critical",
                 "criterion": "непротиворечивость", "problem": "Лимит push спорит с повторным push",
                 "evidence": [{"line": 1, "quote": Q3}, {"line": 1, "quote": Q4}],
                 "question": "Какое правило главнее после смены порога?", "fix": "Задать приоритет правил"},
                {"problem": "без цитаты", "evidence": [{"line": 1, "quote": "такого текста нет"}]}]}
        if "КАЖДОЕ требование" in system:
            return {"checked": ["R-1"], "findings": None}
        if "оппонент" in system:
            return {"reviews": [{"id": "F-1", "verdict": "confirmed", "reason": "Приоритет правил не задан"}]}
        if "проверочную" in system:
            return {"scenarios": [{"id": "F-1", "options": OPTIONS, "question": "Сколько push получит клиент?",
                    "situation": "Порог 50 000 ₸ достигнут, push пришел. Клиент поднял порог до 70 000 ₸ и достиг его."}]}
        dev = int(salt.split("-")[1])
        return {"answers": [{"id": "F-1", "option": OPTIONS[dev % 2], "line": 1, "why": "пример ответа заглушки"}]}
