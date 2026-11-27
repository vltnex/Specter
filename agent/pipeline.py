"""Конвейер: нарезка -> проверки -> цитаты -> критик -> панель разработчиков."""
import json
import random
import re

from . import prompts as P
from .llm import LLMError
from .reader import numbered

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


def check_items(llm, doc, reqs, log):
    raw = []

    def one(part, salt=""):
        slim = [{k: r[k] for k in ("id", "doc_id", "summary", "line", "quote")} for r in part]
        data = llm.ask(f"{P.BASE}\n{P.CHECK}", f"{doc}\n\nПРОВЕРИТЬ:\n{json.dumps(slim, ensure_ascii=False)}", salt=salt)
        found = items(data, "findings")
        seen = {str(x) for x in as_list(data.get("checked"))}
        seen |= {str(i) for f in found for i in as_list(f.get("req_ids"))}
        for r in part:
            r["checked"] = r["checked"] or r["id"] in seen
        raw.extend(("item", f) for f in found)

    for start in range(0, len(reqs), BATCH):
        part = reqs[start:start + BATCH]
        log(f"Проверяю требования {part[0]['id']}..{part[-1]['id']}")
        one(part)
    missed = [r for r in reqs if not r["checked"]]
    for start in range(0, len(missed), BATCH):
        log("Перепроверяю пропущенные требования")
        one(missed[start:start + BATCH], salt="retry")
    return raw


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
        weak = kind == "contradiction" and len({e["line"] for e in evidence}) < 2 and \
            len({norm(e["quote"]) for e in evidence}) < 2
        findings.append({
            "scope": scope, "severity": sev, "kind": kind, "evidence": evidence,
            "req_ids": [i for i in map(str, as_list(f.get("req_ids"))) if i in known],
            **{k: str(f.get(k) or "") for k in ("criterion", "problem", "question", "fix")},
            "status": "doubtful" if weak else "unreviewed",
            "note": "Для противоречия найдена только одна цитата" if weak else "", "panel": None,
        })
    findings.sort(key=lambda f: (ORDER[f["severity"]], f["evidence"][0]["line"]))
    for i, f in enumerate(findings, 1):
        f["id"] = f"F-{i}"
    return findings, rejected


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
            merged += 1
            continue
        verdict, reason = str(r.get("verdict")), str(r.get("reason") or "")
        if verdict == "rejected":
            proof = locate(lines, r)
            if proof:
                dropped.append({**f, "status": "rejected", "note": reason, "counter": proof})
                continue
            verdict = "doubtful"  # опровержение без цитаты не удаляет замечание
        if f["status"] != "doubtful" and verdict in ("confirmed", "doubtful"):
            f["status"], f["note"] = verdict, reason
        kept[f["id"]] = f
    return list(kept.values()), dropped, merged


def panel(llm, doc, findings, size, top, log):
    """Несколько независимых прочтений одной ситуации."""
    cand = [f for f in findings if f["severity"] != "minor"]
    cand.sort(key=lambda f: (f["status"] != "confirmed", ORDER[f["severity"]], f["kind"] != "contradiction"))
    cand = cand[:top * 2]
    if not cand or size < 2:
        return
    slim = [{k: f[k] for k in ("id", "problem", "evidence")} for f in cand]
    log("Составляю проверочные ситуации")
    data = llm.ask(f"{P.BASE}\n{P.SCENARIO}", f"{doc}\n\nЗАМЕЧАНИЯ:\n{json.dumps(slim, ensure_ascii=False)}")
    ids = [f["id"] for f in cand]
    scen = {}
    for s in items(data, "scenarios"):
        options = list(dict.fromkeys(str(o).strip() for o in as_list(s.get("options")) if str(o).strip()))
        if str(s.get("id")) in ids and s.get("question") and 2 <= len(options) <= 3:
            scen[str(s["id"])] = {"situation": str(s.get("situation") or ""),
                                  "question": str(s["question"]), "options": options}
    scen = {i: scen[i] for i in ids if i in scen}
    scen = dict(list(scen.items())[:top])
    if not scen:
        return
    votes = {i: [] for i in scen}
    for n in range(1, size + 1):
        log(f"Разработчик {n} из {size} читает документ")
        rng = random.Random(n)
        tasks = [{"id": i, **s, "options": rng.sample(s["options"], len(s["options"]))} for i, s in scen.items()]
        try:
            data = llm.ask(f"{P.BASE}\n{P.DEVELOPER}", f"{doc}\n\nСИТУАЦИИ:\n{json.dumps(tasks, ensure_ascii=False)}",
                           temperature=1.0, salt=f"dev-{n}")
        except LLMError as e:
            log(f"Разработчик {n} не ответил: {e}")
            continue
        done = set()
        for a in items(data, "answers"):
            i = str(a.get("id"))
            if i not in scen or i in done:
                continue
            match = [o for o in scen[i]["options"] if norm(o) == norm(a.get("option"))]
            if match:
                done.add(i)
                votes[i].append({"dev": n, "option": match[0], "line": to_int(a.get("line"), 0),
                                 "why": str(a.get("why") or "")})
    for f in findings:
        i = f["id"]
        if i in scen and len(votes[i]) >= 2:
            tally = {o: sum(v["option"] == o for v in votes[i]) for o in scen[i]["options"]}
            f["panel"] = {**scen[i], "votes": votes[i], "tally": tally, "asked": size,
                          "split": sum(n > 0 for n in tally.values()) > 1}


def run(llm, lines, log=print, panel_size=5, panel_top=5):
    doc = "ДОКУМЕНТ:\n" + numbered(lines)
    log("Нарезаю требования")
    reqs, bad = parse(llm, doc, lines)
    raw = check_items(llm, doc, reqs, log)
    log("Проверяю набор целиком")
    slim = [{k: r[k] for k in ("id", "doc_id", "summary", "line")} for r in reqs]
    data = llm.ask(f"{P.BASE}\n{P.SET_CHECK}", f"{doc}\n\nТРЕБОВАНИЯ:\n{json.dumps(slim, ensure_ascii=False)}")
    raw += [("set", f) for f in items(data, "findings")]
    findings, unquoted = collect(lines, reqs, raw)
    log("Критик пытается опровергнуть замечания")
    findings, dropped, merged = critic(llm, doc, lines, findings)
    panel(llm, doc, findings, panel_size, panel_top, log)
    return {"requirements": reqs, "findings": findings, "dropped": dropped, "merged": merged,
            "rejected_findings": unquoted, "rejected_requirements": bad}
