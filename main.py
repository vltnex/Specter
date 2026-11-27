"""python main.py <файл требований> <файл отчета>"""
import argparse
import datetime
import json
import subprocess
import sys
from pathlib import Path

from agent import pipeline, report
from agent.llm import Gemini, LLMError, load_env
from agent.reader import read_lines

ROOT = Path(__file__).resolve().parent


def version():
    def git(*a):
        return subprocess.run(["git", *a], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    try:
        commit = git("rev-parse", "--short", "HEAD")
        dirty = git("status", "--porcelain", "--", "main.py", "server.py", "agent")
        return commit + (" (есть незакоммиченные изменения)" if dirty else "")
    except (OSError, subprocess.CalledProcessError):
        return "0.2.0 (без git)"


def make_llm(cache=True):
    load_env(ROOT / ".env")
    return Gemini(ROOT / ".cache" if cache else None)


def check(src, llm, log=print, panel_size=5, panel_top=5, name=None, on_event=None):
    res = pipeline.run(llm, read_lines(src), log, panel_size, panel_top, on_event)
    meta = {"Документ": name or Path(src).name,
            "Дата": datetime.datetime.now().astimezone().strftime("%Y-%m-%d %H:%M %z"),
            "Модель": llm.model, "Версия агента": version()}
    if getattr(llm, "cached", 0):
        meta["Ответы модели"] = f"новых {llm.calls}, из кэша {llm.cached}"
    return res, meta


def main():
    ap = argparse.ArgumentParser(description="SpecDuel: проверка требований")
    ap.add_argument("requirements")
    ap.add_argument("report")
    ap.add_argument("--panel", type=int, default=5, help="число разработчиков, 0 отключает")
    ap.add_argument("--top", type=int, default=5, help="сколько дефектов отдавать панели")
    ap.add_argument("--no-cache", action="store_true")
    a = ap.parse_args()
    out = Path(a.report)
    if out.suffix.lower() == ".html" or out.resolve() == Path(a.requirements).resolve():
        sys.exit("Укажите отдельный файл отчета .md")
    try:
        res, meta = check(a.requirements, make_llm(not a.no_cache), print, a.panel, a.top)
    except (LLMError, OSError) as e:
        sys.exit(str(e))
    out.parent.mkdir(parents=True, exist_ok=True)
    write_all(out, res, meta)
    print(f"Готово: {out}, {out.with_suffix('.html')}, {trace_path(out)}")


def trace_path(out):
    return out.with_name(out.name + ".trace.json")


def write_all(out, res, meta):
    """Reporter (код): markdown, HTML и трасса. Событие Reporter тоже попадает в трассу."""
    t = res["trace"][-1]["t"] if res.get("trace") else 0
    res.setdefault("trace", []).append({"agent": "Reporter", "role": "Отчет и вердикт (код)", "stage": "report",
                                        "status": "done", "t": t, "duration": 0})
    out.write_text(report.markdown(res, meta), encoding="utf-8")
    out.with_suffix(".html").write_text(report.html_page(res, meta), encoding="utf-8")
    trace_path(out).write_text(json.dumps({"meta": meta, "workers": res.get("workers"), "events": res["trace"]},
                                          ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
