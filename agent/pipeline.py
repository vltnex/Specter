"""Общие функции конвейера: цитаты, нарезка, сбор замечаний, критик. Порядок задает orchestrator.py."""
import json
import re

from . import prompts as P
from .llm import LLMError

ORDER = {"critical": 0, "major": 1, "minor": 2}
BATCH = 20
WINDOW = 4  # цитата может переноситься на соседние строки (обычно в PDF)


def norm(s) -> str:
    s = re.sub(r"[*`|\\]", " ", str(s)).replace("ё", "е").replace("­", "")
    return " ".join(s.split()).lower()


def items(data, key):
    """Список словарей из ответа модели; все неподходящее отбрасывается."""
    value = data.get(key) if isinstance(data, dict) else None
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []


def as_list(value):
    return value if isinstance(value, list) else []


def to_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def locate(lines, ev):
    """Реальное место цитаты или None, если такой цитаты в документе нет."""
    if not isinstance(ev, dict):
        return None
    q = norm(ev.get("quote", ""))
    if len(q) < 3:
        return None
    normed = [norm(x) for x in lines]
    for size in range(1, WINDOW + 1):
        hits = []
        for i in range(len(lines) - size + 1):
            chunk = normed[i:i + size]
            if not chunk[0] or not chunk[-1]:
                continue
            joined = " ".join(x for x in chunk if x)
            dehyphen = joined.replace("- ", "")
            if q in joined or q in dehyphen:
                hits.append(i + 1)
        if hits:
            claimed = to_int(ev.get("line"), hits[0])
            return {"line": min(hits, key=lambda n: abs(n - claimed)), "quote": str(ev["quote"]).strip()}
    return None


def section_of(lines, n):
    path = {}
    for line in lines[:n]:
        m = re.match(r"(#{1,6})\s+(.*)", line)
        if m:
            level = len(m[1])
            path = {k: v for k, v in path.items() if k < level}
            path[level] = m[2].strip("* ")
    return " / ".join(path[k] for k in sorted(path)[-2:])


def parse(llm, doc, lines):
    reqs, bad = [], 0
    for r in items(llm.ask(f"{P.BASE}\n{P.PARSE}", doc), "requirements"):
        ev = locate(lines, r)
        if not ev:
            bad += 1
            continue
        reqs.append({"doc_id": str(r.get("doc_id") or ""), "summary": str(r.get("summary", "")), **ev})
    if not reqs:
        raise LLMError("Не удалось выделить требования.")
    reqs.sort(key=lambda r: r["line"])
    for i, r in enumerate(reqs, 1):
        r["id"], r["section"], r["checked"] = f"R-{i}", section_of(lines, r["line"]), False
    return reqs, bad


def collect(lines, reqs, raw):
    known = {r["id"] for r in reqs}
    findings, rejected = [], 0
    for scope, f in raw:
        evidence = []
        for x in as_list(f.get("evidence")):
            e = locate(lines, x)
            if e and e not in evidence:
                evidence.append(e)
        if not evidence or not f.get("problem"):
            rejected += 1
            continue
        sev = str(f.get("severity"))
        sev = sev if sev in ORDER else "major"
        kind = "contradiction" if f.get("kind") == "contradiction" else "other"
        findings.append({
            "scope": scope, "severity": sev, "kind": kind, "evidence": evidence,
            "req_ids": [i for i in map(str, as_list(f.get("req_ids"))) if i in known],
            **{k: str(f.get(k) or "") for k in ("criterion", "problem", "question", "fix")},
            "status": "unreviewed",
            "agents": [str(f.get("_agent") or scope)],
            "note": "", "panel": None,
        })
    findings.sort(key=lambda f: (ORDER[f["severity"]], f["evidence"][0]["line"]))
    for i, f in enumerate(findings, 1):
        f["id"] = f"F-{i}"
    return findings, rejected


def mark_weak(findings):
    """Противоречие с цитатой только одного места не считается доказанным: его проверяет человек.
    Считается после склейки дублей, когда у замечания собраны все цитаты."""
    for f in findings:
        places = len({e["line"] for e in f["evidence"]})
        quotes = len({norm(e["quote"]) for e in f["evidence"]})
        if f["kind"] == "contradiction" and places < 2 and quotes < 2:
            note = "Для противоречия найдена только одна цитата"
            f["status"], f["note"] = "doubtful", note + (f"; критик: {f['note']}" if f["note"] else "")
    return findings


def critic(llm, doc, lines, findings):
    """Возвращает (оставленные, отклоненные критиком, число склеенных дублей)."""
    if not findings:
        return [], [], 0
    slim = [{k: f[k] for k in ("id", "problem", "evidence")} for f in findings]
    data = llm.ask(f"{P.BASE}\n{P.CRITIC}", f"{doc}\n\nЗАМЕЧАНИЯ:\n{json.dumps(slim, ensure_ascii=False)}")
    reviews = {str(r.get("id")): r for r in items(data, "reviews")}
    kept, dropped, merged = {}, [], 0
    for f in findings:
        r = reviews.get(f["id"])
        if not r:
            kept[f["id"]] = f
            continue
        target = kept.get(str(r.get("duplicate_of") or ""))
        if target:
            target["evidence"] += [e for e in f["evidence"] if e not in target["evidence"]]
            target["req_ids"] += [i for i in f["req_ids"] if i not in target["req_ids"]]
            target["agents"] = list(dict.fromkeys(target.get("agents", []) + f.get("agents", [])))
            merged += 1
            continue
        verdict, reason = str(r.get("verdict")), str(r.get("reason") or "")
        if verdict == "rejected":
            proof = locate(lines, r)
            own = {e["line"] for e in f["evidence"]}
            if proof and proof["line"] not in own:
                dropped.append({**f, "status": "rejected", "note": reason, "counter": proof})
                continue
            # опровержение без цитаты или цитатой того же места, где найден дефект, не удаляет замечание
            verdict = "doubtful"
            reason = ("Критик сослался на то же место, что и замечание: опровержение не принято. " if proof else
                      "Критик не привел цитату-опровержение. ") + reason
        if verdict in ("confirmed", "doubtful"):
            f["status"], f["note"] = verdict, reason
        kept[f["id"]] = f
    return list(kept.values()), dropped, merged


def run(llm, lines, log=print, panel_size=5, panel_top=5, on_event=None, workers=None):
    """Совместимая точка входа: весь прогон ведет оркестратор."""
    from .orchestrator import Orchestrator
    return Orchestrator(llm, log, workers, on_event).run(lines, panel_size, panel_top)
