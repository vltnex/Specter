"""Отчет в Markdown и HTML."""
import html

ORDER = {"critical": 0, "major": 1, "minor": 2}
SEV = {"critical": "критичный", "major": "существенный", "minor": "незначительный"}
STATUS = {"confirmed": "подтвержден критиком", "doubtful": "требует проверки человеком",
          "unreviewed": "критиком не оценен"}


def cell(s):
    return " ".join(str(s).split()).replace("|", "\\|")


def block(f):
    out = [f"#### {f['id']}. {cell(f['problem'])}", "",
           f"- Важность: **{SEV[f['severity']]}**; критерий: {cell(f['criterion'])}",
           f"- Статус: {STATUS[f['status']]}" + (f" ({cell(f['note'])})" if f["note"] else ""),
           f"- Требования: {', '.join(f['req_ids']) or 'набор в целом'}"]
    if f.get("agents"):
        out.append(f"- Нашел: {', '.join(f['agents'])}")
    out += [f"- Строка {e['line']}: «{cell(e['quote'])}»" for e in f["evidence"]]
    p = f["panel"]
    if p:
        out += ["", f"**Панель разработчиков** ({len(p['votes'])} ответов из {p['asked']})", "",
                f"- Ситуация: {cell(p['situation'])}", f"- Вопрос: {cell(p['question'])}"]
        for option, n in p["tally"].items():
            refs = sorted({v["line"] for v in p["votes"] if v["option"] == option and v["line"] > 0})
            out.append(f"- {n}: {cell(option)}" + (f" (строки {', '.join(map(str, refs))})" if refs else ""))
        out.append("- Итог: прочтения разошлись." if p["split"] else
                   "- Итог: прочтения совпали. Это не доказывает, что формулировка однозначна.")
    out += ["", f"- Вопрос аналитику: {cell(f['question'])}", f"- Как исправить: {cell(f['fix'])}", ""]
    return out


CORE = ("ItemReviewer", "ConsistencyAgent", "ContractAgent", "GapAgent", "Critic")


def incomplete(failed):
    """Сбои агентов, без которых проверка неполная (панель и вопросы на вердикт не влияют)."""
    return [x for x in failed or [] if x["agent"].startswith(CORE)]


def verdict(findings, failed=None):
    text, first = base_verdict(findings)
    miss = incomplete(failed)
    if miss:
        text += " Проверка неполная: не выполнено " + ", ".join(x["agent"] for x in miss) + "."
    return text, first


def base_verdict(findings):
    sure = [f for f in findings if f["status"] != "doubtful"]
    crit = [f for f in sure if f["severity"] == "critical"]
    if crit:
        return "Начинать разработку и тестирование нельзя: есть критичные дефекты.", crit
    major = [f for f in sure if f["severity"] == "major"]
    if major:
        return "Начинать можно только после ответов на вопросы по существенным дефектам.", major
    doubt = [f for f in findings if f["status"] == "doubtful" and f["severity"] != "minor"]
    if doubt:
        return "Нужна проверка человеком: есть спорные замечания.", doubt
    return "Критичных и существенных дефектов агент не нашел.", findings


def priority(f):
    return (not (f["panel"] and f["panel"]["split"]), f["status"] != "confirmed")


def fix_first(findings, limit=5):
    """Сначала критичные, затем существенные; внутри: разошлась панель, подтвержден критиком, раньше в тексте."""
    top = [f for f in findings if f["severity"] in ("critical", "major")]
    return sorted(top, key=lambda f: (ORDER[f["severity"]], *priority(f), f["evidence"][0]["line"]))[:limit]


def markdown(res, meta):
    reqs, fs = res["requirements"], res["findings"]
    out = ["# Отчет о проверке требований", "", "## Паспорт прогона", ""]
    out += [f"- {k}: {v}" for k, v in meta.items()]
    out += ["", "## Нарезка требований", "",
            "| ID в отчете | ID в документе | Раздел | Строка | Формулировка | Цитата |",
            "|---|---|---|---|---|---|"]
    out += [f"| {r['id']} | {cell(r['doc_id']) or 'нет'} | {cell(r['section'])} | {r['line']} | "
            f"{cell(r['summary'])} | {cell(r['quote'])} |" for r in reqs]
    out += ["", "## Проверка каждого требования", ""]
    for r in reqs:
        own = [f for f in fs if r["id"] in f["req_ids"]]
        status = ", ".join(f"{f['id']} ({SEV[f['severity']]})" for f in own) or (
            "нарушений не найдено" if r["checked"] else "**модель не подтвердила проверку, проверить вручную**")
        out.append(f"- **{r['id']}**: {status}")
    out += ["", "### Замечания к отдельным требованиям", ""]
    for f in [f for f in fs if f["scope"] == "item"]:
        out += block(f)
    out += ["## Проверка всего набора требований", ""]
    set_fs = [f for f in fs if f["scope"] == "set"]
    for f in set_fs:
        out += block(f)
    if not set_fs:
        out += ["Нарушений набора не найдено.", ""]
    na = [k for k, v in res.get("applicable", {}).items() if not v]
    if na:
        out += [f"Не применимо: {', '.join(na)} (в документе нет соответствующих элементов).", ""]
    if res.get("failed"):
        out += ["## Невыполненные проверки", ""]
        out += [f"- {x['agent']} ({x['role']}): {cell(x['error'])}" for x in res["failed"]] + [""]
    if res["dropped"]:
        out += ["## Отклонено критиком (в сводку не входит)", ""]
        out += [f"- {f['id']}: {cell(f['problem'])}. Ответ в строке {f['counter']['line']}: "
                f"«{cell(f['counter']['quote'])}». {cell(f['note'])}" for f in res["dropped"]] + [""]
    out += ["## Сводка", "", f"- Требований: {len(reqs)}",
            f"- Без подтвержденной проверки: {sum(not r['checked'] for r in reqs)}", f"- Замечаний: {len(fs)}"]
    out += [f"- {name}: {sum(f['severity'] == k for f in fs)}" for k, name in
            (("critical", "Критичных"), ("major", "Существенных"), ("minor", "Незначительных"))]
    out += [f"- Требуют проверки человеком: {sum(f['status'] == 'doubtful' for f in fs)}",
            f"- Прочтения панели разошлись: {sum(bool(f['panel'] and f['panel']['split']) for f in fs)}",
            f"- Отклонено критиком: {len(res['dropped'])}; склеено дублей: {res['merged']}",
            f"- Отброшено замечаний без дословной цитаты: {res['rejected_findings']}",
            f"- Отброшено требований без дословной цитаты: {res['rejected_requirements']}",
            "", "### Критичные дефекты", ""]
    out += [f"- {f['id']}, строка {f['evidence'][0]['line']}: {cell(f['problem'])}"
            + (" (требует проверки)" if f["status"] == "doubtful" else "")
            for f in fs if f["severity"] == "critical"] or ["Не найдены."]
    out += questions_md(res)
    text, _ = verdict(fs, res.get("failed"))
    out += ["", "## Итог", "", f"**{text}**", "", "Исправить в первую очередь:", ""]
    out += [f"{i}. {f['id']}, строка {f['evidence'][0]['line']}, {SEV[f['severity']]}"
            + (" (требует проверки)" if f["status"] == "doubtful" else "")
            + f": {cell(f['problem'])} Исправление: {cell(f['fix'] or f['question'] or 'не предложено')}"
            for i, f in enumerate(fix_first(fs), 1)] or ["Нечего."]
    out += trace_md(res)
    return "\n".join(out) + "\n"


def questions_md(res):
    qs = res.get("questions") or []
    if not qs:
        return []
    out = ["", "## Вопросы аналитику", "", f"Источник: {res.get('questions_source', 'QuestionAgent')}.", ""]
    for title, flag in (("Блокирующие", True), ("Остальные", False)):
        part = [q for q in qs if q["blocking"] == flag]
        if part:
            out += [f"### {title}", ""]
            out += [f"- {q['id']} ({', '.join(q['finding_ids'])}): {cell(q['text'])}" for q in part] + [""]
    return out


def trace_md(res):
    ev = [e for e in res.get("trace", []) if e["status"] != "running"]
    if not ev:
        return []
    out = ["", "## Трасса агентов", "", f"Параллельных запросов к модели: до {res.get('workers', 1)}.", "",
           "| Агент | Роль | Статус | Время, с | Из кэша | Нашел | Отсеял |", "|---|---|---|---|---|---|---|"]
    st = {"done": "готово", "failed": "сбой"}
    for e in ev:
        cache = {True: "да", False: "нет"}.get(e.get("cached"), "")
        out.append(f"| {e['agent']} | {cell(e.get('role', ''))} | {st.get(e['status'], e['status'])} | "
                   f"{e.get('duration', '')} | {cache} | {e.get('found', '')} | {e.get('filtered', '')} |")
    return out + [""]


CSS = """body{font:15px/1.55 system-ui,sans-serif;max-width:920px;margin:auto;padding:24px;background:#080a0e;color:#fff}
.c{background:#171c24;border-radius:20px;padding:20px;margin:14px 0}small,q{color:#a9b4c2}
.d{display:flex;flex-wrap:wrap;gap:10px}.d div{flex:1 1 220px;background:#232b37;border-radius:14px;padding:14px}
.d b{font-size:28px;color:#4dbaff;display:block}"""


def html_page(res, meta):
    e = lambda s: html.escape(str(s))
    fs = res["findings"]
    out = [f"<!doctype html><html lang=ru><meta charset=utf-8><meta name=viewport content='width=device-width'>"
           f"<title>SpecDuel</title><style>{CSS}</style><h1>SpecDuel</h1>",
           f"<small>{e(' · '.join(map(str, meta.values())))}</small><h2>{e(verdict(fs, res.get('failed'))[0])}</h2>"]
    for f in sorted(fs, key=priority):
        out.append(f"<div class=c><small>{f['id']} · {SEV[f['severity']]} · {STATUS[f['status']]}</small><h3>{e(f['problem'])}</h3>")
        out += [f"<p><small>Строка {x['line']}:</small> <q>{e(x['quote'])}</q></p>" for x in f["evidence"]]
        p = f["panel"]
        if p:
            out.append(f"<p>{e(p['situation'])} {e(p['question'])}</p><div class=d>")
            out += [f"<div><b>{n}</b>{e(o)}</div>" for o, n in p["tally"].items()]
            out.append("</div>")
        out.append(f"<p><strong>Вопрос:</strong> {e(f['question'])}</p></div>")
    return "".join(out)
