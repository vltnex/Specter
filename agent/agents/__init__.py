"""Агенты SpecDuel. У каждого: имя, роль, вход, выход и один метод run(inp) -> dict.
Агенты не меняют общее состояние: его собирает только оркестратор."""
import json
import random

from .. import pipeline as pl
from .. import prompts as P
from ..llm import LLMError


class Agent:
    name = role = ""
    uses_llm = True

    def __init__(self, llm=None, name=None):
        self.llm = llm
        if name:
            self.name = name

    def ask(self, prompt, user, **kw):
        return self.llm.ask(f"{P.BASE}\n{prompt}", user, **kw)

    def run(self, inp: dict) -> dict:
        raise NotImplementedError

    @staticmethod
    def counts(out: dict) -> tuple:
        """(найдено, отсеяно) для трассы."""
        return len(out.get("findings", [])), 0


class Parser(Agent):
    name, role = "Parser", "Нарезка документа на отдельные требования"

    def run(self, inp):
        reqs, bad = pl.parse(self.llm, inp["doc"], inp["lines"])
        return {"requirements": reqs, "rejected": bad}

    @staticmethod
    def counts(out):
        return len(out["requirements"]), out["rejected"]


class ItemReviewer(Agent):
    """Вход: пачка требований. Выход: замечания и ID, которые модель подтвердила как проверенные."""
    name, role = "ItemReviewer", "Проверка каждого требования (29148 5.2.5, IEEE 830 4.3)"

    def __init__(self, llm, name, salt=""):
        super().__init__(llm, name)
        self.salt = salt

    def run(self, inp):
        slim = [{k: r[k] for k in ("id", "doc_id", "summary", "line", "quote")} for r in inp["part"]]
        data = self.ask(P.CHECK, f"{inp['doc']}\n\nПРОВЕРИТЬ:\n{json.dumps(slim, ensure_ascii=False)}", salt=self.salt)
        found = pl.items(data, "findings")
        seen = {str(x) for x in pl.as_list(data.get("checked"))}
        seen |= {str(i) for f in found for i in pl.as_list(f.get("req_ids"))}
        own = {r["id"] for r in inp["part"]}
        return {"findings": found, "checked": sorted(seen & own)}


class SetAgent(Agent):
    """Проверка всего набора с одной точки зрения. Вход: документ и список требований."""
    prompt = ""

    def run(self, inp):
        slim = [{k: r[k] for k in ("id", "doc_id", "summary", "line")} for r in inp["requirements"]]
        data = self.ask(self.prompt, f"{inp['doc']}\n\nТРЕБОВАНИЯ:\n{json.dumps(slim, ensure_ascii=False)}")
        applicable = str(data.get("applicable")).strip().lower() not in ("false", "0")
        return {"findings": pl.items(data, "findings") if applicable else [], "applicable": applicable}


class ConsistencyAgent(SetAgent):
    name, role, prompt = "ConsistencyAgent", "Противоречия правил, разделов и критериев приемки", P.CONSISTENCY


class ContractAgent(SetAgent):
    name, role, prompt = "ContractAgent", "Интерфейсы: методы, поля, типы, коды ответов", P.CONTRACT


class GapAgent(SetAgent):
    name, role, prompt = "GapAgent", "Пропущенные сценарии, состояния, пустые разделы", P.GAP


class Verifier(Agent):
    """Код, без модели: оставляет только замечания с дословной цитатой из документа."""
    name, role, uses_llm = "Verifier", "Проверка цитат кодом", False

    def run(self, inp):
        findings, rejected = pl.collect(inp["lines"], inp["requirements"], inp["raw"])
        return {"findings": findings, "rejected": rejected}

    @staticmethod
    def counts(out):
        return len(out["findings"]), out["rejected"]


class Critic(Agent):
    name, role = "Critic", "Опровержение замечаний и склейка дублей"

    def run(self, inp):
        kept, dropped, merged = pl.critic(self.llm, inp["doc"], inp["lines"], inp["findings"])
        return {"findings": kept, "dropped": dropped, "merged": merged}

    @staticmethod
    def counts(out):
        return len(out["findings"]), len(out["dropped"]) + out["merged"]


class ScenarioWriter(Agent):
    """Составляет нейтральные ситуации для панели. Вход: спорные замечания."""
    name, role = "ScenarioWriter", "Нейтральные проверочные ситуации для панели"

    def run(self, inp):
        cand = inp["candidates"]
        slim = [{k: f[k] for k in ("id", "problem", "evidence")} for f in cand]
        data = self.ask(P.SCENARIO, f"{inp['doc']}\n\nЗАМЕЧАНИЯ:\n{json.dumps(slim, ensure_ascii=False)}")
        ids = [f["id"] for f in cand]
        scen = {}
        for s in pl.items(data, "scenarios"):
            options = list(dict.fromkeys(str(o).strip() for o in pl.as_list(s.get("options")) if str(o).strip()))
            if str(s.get("id")) in ids and s.get("question") and 2 <= len(options) <= 3:
                scen[str(s["id"])] = {"situation": str(s.get("situation") or ""),
                                      "question": str(s["question"]), "options": options}
        scen = {i: scen[i] for i in ids if i in scen}
        return {"scenarios": dict(list(scen.items())[:inp["top"]])}

    @staticmethod
    def counts(out):
        return len(out["scenarios"]), 0


class Developer(Agent):
    """Одно отдельное прочтение документа. Видит только документ и ситуации, не замечания."""
    role = "Отдельное прочтение: что сделает реализация"

    def __init__(self, llm, n):
        super().__init__(llm, f"Developer-{n}")
        self.n = n

    def run(self, inp):
        scen = inp["scenarios"]
        rng = random.Random(self.n)
        tasks = [{"id": i, **s, "options": rng.sample(s["options"], len(s["options"]))} for i, s in scen.items()]
        data = self.ask(P.DEVELOPER, f"{inp['doc']}\n\nСИТУАЦИИ:\n{json.dumps(tasks, ensure_ascii=False)}",
                        temperature=1.0, salt=f"dev-{self.n}")
        votes, done = [], set()
        for a in pl.items(data, "answers"):
            i = str(a.get("id"))
            if i not in scen or i in done:
                continue
            match = [o for o in scen[i]["options"] if pl.norm(o) == pl.norm(a.get("option"))]
            if match:
                done.add(i)
                votes.append({"id": i, "dev": self.n, "option": match[0],
                              "line": pl.to_int(a.get("line"), 0), "why": str(a.get("why") or "")})
        return {"votes": votes}

    @staticmethod
    def counts(out):
        return len(out["votes"]), 0


class QuestionAgent(Agent):
    """Объединяет вопросы аналитику. Каждый вопрос обязан ссылаться на существующие замечания."""
    name, role = "QuestionAgent", "Вопросы аналитику: объединение и порядок"

    def run(self, inp):
        fs = {f["id"]: f for f in inp["findings"]}
        slim = [{"id": f["id"], "severity": f["severity"], "status": f["status"],
                 "problem": f["problem"], "question": f["question"]} for f in fs.values()]
        data = self.ask(P.QUESTIONS, f"ЗАМЕЧАНИЯ:\n{json.dumps(slim, ensure_ascii=False)}")
        out, unlinked = [], 0
        for q in pl.items(data, "questions"):
            ids = [i for i in dict.fromkeys(map(str, pl.as_list(q.get("finding_ids")))) if i in fs]
            text = str(q.get("text") or "").strip()
            if not ids or not text:
                unlinked += 1  # вопрос без ссылки на замечание считается выдумкой
                continue
            out.append({"text": text, "finding_ids": ids, "blocking": bool(q.get("blocking"))})
        return {"questions": out, "unlinked": unlinked}

    @staticmethod
    def counts(out):
        return len(out["questions"]), out["unlinked"]


def fallback_questions(findings):
    """Если QuestionAgent не сработал: вопросы берутся из самих замечаний без объединения."""
    return [{"text": f["question"], "finding_ids": [f["id"]], "blocking": f["severity"] == "critical"}
            for f in sorted(findings, key=lambda f: pl.ORDER[f["severity"]]) if f["question"]]


__all__ = ["Agent", "Parser", "ItemReviewer", "ConsistencyAgent", "ContractAgent", "GapAgent", "Verifier",
           "Critic", "ScenarioWriter", "Developer", "QuestionAgent", "fallback_questions", "LLMError"]
