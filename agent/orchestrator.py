"""Оркестратор (код): граф этапов, параллельный запуск, трасса, изоляция сбоев.

    1. Parser
    2. параллельно: ItemReviewer x K, ConsistencyAgent, ContractAgent, GapAgent
       (+ повтор ItemReviewer для требований, которые модель не подтвердила)
    3. Verifier (код): цитаты
    4. Critic
    5. ScenarioWriter, затем Developer x N параллельно; голоса считает код
    6. QuestionAgent
    Отчет и вердикт собирает report.py (код).
"""
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor

from . import agents as A
from .llm import LLMError
from .pipeline import BATCH, ORDER, mark_weak
from .reader import numbered

STAGES = [
    ("parse", "Нарезка", ["Parser"]),
    ("review", "Проверки", ["ItemReviewer", "ConsistencyAgent", "ContractAgent", "GapAgent"]),
    ("verify", "Цитаты", ["Verifier"]),
    ("critic", "Критик", ["Critic"]),
    ("panel", "Панель", ["ScenarioWriter", "Developer"]),
    ("questions", "Вопросы", ["QuestionAgent"]),
    ("report", "Отчет", ["Reporter"]),
]


def workers_default():
    try:
        return max(1, int(os.environ.get("SPECDUEL_WORKERS", "2")))
    except ValueError:
        return 2


class Trace:
    """События старта и конца каждого агента. Пишет только оркестратор."""

    def __init__(self, on_event=None):
        self.events, self.t0, self.lock, self.on_event = [], time.monotonic(), threading.Lock(), on_event

    def emit(self, **ev):
        ev["t"] = round(time.monotonic() - self.t0, 2)
        with self.lock:
            self.events.append(ev)
        if self.on_event:
            self.on_event(ev)


class Orchestrator:
    def __init__(self, llm, log=print, workers=None, on_event=None):
        self.llm, self.log = llm, log
        self.workers = workers or workers_default()
        self.trace = Trace(on_event)
        self.failed = []

    def call(self, agent, stage, inp, required=False):
        """Запуск одного агента с событиями в трассе. Сбой не роняет прогон, если агент не обязательный."""
        self.trace.emit(agent=agent.name, role=agent.role, stage=stage, status="running")
        start = time.monotonic()
        if getattr(self.llm, "local", None) is not None:
            self.llm.local.hit = None  # агент без запроса к модели не должен унаследовать чужой флаг кэша
        try:
            out = agent.run(inp)
        except (LLMError, OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            self.trace.emit(agent=agent.name, role=agent.role, stage=stage, status="failed",
                            duration=round(time.monotonic() - start, 2), error=str(e)[:300])
            self.failed.append({"agent": agent.name, "role": agent.role, "error": str(e)[:300]})
            self.log(f"{agent.name}: сбой ({str(e)[:120]})")
            if required:
                raise
            return None
        found, filtered = agent.counts(out)
        hit = getattr(getattr(self.llm, "local", None), "hit", None) if agent.uses_llm else None
        self.trace.emit(agent=agent.name, role=agent.role, stage=stage, status="done",
                        duration=round(time.monotonic() - start, 2), cached=hit, found=found, filtered=filtered,
                        **({"applicable": out["applicable"]} if "applicable" in out else {}))
        return out

    def parallel(self, jobs, stage):
        """jobs: [(agent, inp)] -> выходы в том же порядке (None для упавших)."""
        if not jobs:
            return []
        with ThreadPoolExecutor(max_workers=min(self.workers, len(jobs))) as pool:
            futures = [pool.submit(self.call, a, stage, inp) for a, inp in jobs]
            return [f.result() for f in futures]

    def run(self, lines, panel_size=5, panel_top=5):
        doc = "ДОКУМЕНТ:\n" + numbered(lines)
        self.log("Parser: нарезаю требования")
        parsed = self.call(A.Parser(self.llm), "parse", {"doc": doc, "lines": lines}, required=True)
        reqs = parsed["requirements"]

        self.log(f"Проверки параллельно (потоков: {self.workers})")
        parts = [reqs[i:i + BATCH] for i in range(0, len(reqs), BATCH)]
        jobs = [(A.ItemReviewer(self.llm, f"ItemReviewer-{k}"), {"doc": doc, "part": p})
                for k, p in enumerate(parts, 1)]
        set_agents = [A.ConsistencyAgent(self.llm), A.ContractAgent(self.llm), A.GapAgent(self.llm)]
        jobs += [(a, {"doc": doc, "requirements": reqs}) for a in set_agents]
        outs = self.parallel(jobs, "review")
        raw, checked, applicable = [], set(), {}
        for (agent, _), out in zip(jobs, outs):
            if out is None:
                continue
            scope = "item" if isinstance(agent, A.ItemReviewer) else "set"
            raw += [(scope, {**f, "_agent": agent.name}) for f in out["findings"]]
            checked |= set(out.get("checked", []))
            if "applicable" in out:
                applicable[agent.name] = out["applicable"]
        missed = [r for r in reqs if r["id"] not in checked]
        if missed:
            self.log("ItemReviewer: перепроверяю требования без подтверждения")
            parts = [missed[i:i + BATCH] for i in range(0, len(missed), BATCH)]
            retry = [(A.ItemReviewer(self.llm, f"ItemReviewer-retry-{k}", salt="retry"), {"doc": doc, "part": p})
                     for k, p in enumerate(parts, 1)]
            for (agent, _), out in zip(retry, self.parallel(retry, "review")):
                if out:
                    raw += [("item", {**f, "_agent": agent.name}) for f in out["findings"]]
                    checked |= set(out["checked"])
        for r in reqs:
            r["checked"] = r["id"] in checked
        if all(r["checked"] for r in reqs):  # повтор закрыл все требования: сбой пачки не влияет на отчет
            self.failed = [x for x in self.failed if not x["agent"].startswith("ItemReviewer")]

        verified = self.call(A.Verifier(), "verify", {"lines": lines, "requirements": reqs, "raw": raw}, required=True)
        findings = verified["findings"]

        self.log("Critic: пытаюсь опровергнуть замечания")
        crit = self.call(A.Critic(self.llm), "critic", {"doc": doc, "lines": lines, "findings": findings})
        dropped, merged = [], 0
        if crit:
            findings, dropped, merged = crit["findings"], crit["dropped"], crit["merged"]
        mark_weak(findings)

        self.run_panel(doc, findings, panel_size, panel_top)

        questions, q_source = [], "QuestionAgent"
        if findings:
            self.log("QuestionAgent: собираю вопросы аналитику")
            q = self.call(A.QuestionAgent(self.llm), "questions", {"findings": findings})
            if q and q["questions"]:
                questions = q["questions"]
            else:
                questions, q_source = A.fallback_questions(findings), "из замечаний (QuestionAgent не дал вопросов)"
        questions.sort(key=lambda q: (not q["blocking"],
                                      min(ORDER[f["severity"]] for f in findings if f["id"] in q["finding_ids"])))
        for i, q in enumerate(questions, 1):
            q["id"] = f"Q-{i}"

        return {"requirements": reqs, "findings": findings, "dropped": dropped, "merged": merged,
                "rejected_findings": verified["rejected"], "rejected_requirements": parsed["rejected"],
                "questions": questions, "questions_source": q_source, "applicable": applicable,
                "failed": self.failed, "trace": self.trace.events, "workers": self.workers}

    def run_panel(self, doc, findings, size, top):
        cand = [f for f in findings if f["severity"] != "minor"]
        cand.sort(key=lambda f: (f["status"] != "confirmed", ORDER[f["severity"]], f["kind"] != "contradiction"))
        cand = cand[:top * 2]
        if not cand or size < 2:
            return
        self.log("ScenarioWriter: составляю проверочные ситуации")
        sc = self.call(A.ScenarioWriter(self.llm), "panel", {"doc": doc, "candidates": cand, "top": top})
        scen = sc["scenarios"] if sc else {}
        if not scen:
            return
        self.log(f"Developer x {size}: отдельные прочтения")
        jobs = [(A.Developer(self.llm, n), {"doc": doc, "scenarios": scen}) for n in range(1, size + 1)]
        votes = {i: [] for i in scen}
        for out in self.parallel(jobs, "panel"):
            for v in (out or {}).get("votes", []):
                votes[v.pop("id")].append(v)
        for f in findings:
            i = f["id"]
            if i in scen and len(votes[i]) >= 2:
                tally = {o: sum(v["option"] == o for v in votes[i]) for o in scen[i]["options"]}
                f["panel"] = {**scen[i], "votes": sorted(votes[i], key=lambda v: v["dev"]), "tally": tally,
                              "asked": size, "split": sum(n > 0 for n in tally.values()) > 1}

