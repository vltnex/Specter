"""Замер: python -m eval.run. Совпадение считается по строке цитаты, проверьте находки глазами."""
import json
from pathlib import Path

from agent.llm import LLMError
from main import check, make_llm

HERE = Path(__file__).resolve().parent


def score(lines, findings, defects):
    marked = []
    for d in defects:
        rows = {i for i, line in enumerate(lines, 1) if any(m in line for m in d["markers"])}
        hits = [f["id"] for f in findings if rows & {e["line"] for e in f["evidence"]}]
        marked.append((d["name"], rows, hits))
    all_rows = set().union(*(m[1] for m in marked))
    extra = [f for f in findings if not all_rows & {e["line"] for e in f["evidence"]}]
    return marked, extra


def main():
    try:
        res, meta = check(HERE / "spec.md", make_llm(), panel_size=0)
    except (LLMError, OSError) as e:
        raise SystemExit(str(e))
    lines = (HERE / "spec.md").read_text(encoding="utf-8").splitlines()
    defects = json.loads((HERE / "defects.json").read_text(encoding="utf-8"))
    marked, extra = score(lines, res["findings"], defects)
    out = ["# Замер на документе с внесенными дефектами", ""]
    out += [f"- {k}: {v}" for k, v in meta.items()]
    out += ["", f"Строка внесенного дефекта затронута: {sum(bool(m[2]) for m in marked)} из {len(marked)}", ""]
    out += [f"- {'да ' if h else 'нет'} · {n}: {', '.join(h)}" for n, _, h in marked]
    out += ["", f"Замечания вне внесенных дефектов (проверить, ложные ли): {len(extra)}"]
    out += [f"- {f['id']}: {f['problem']}" for f in extra]
    out += ["", "Тестовый документ маленький и составлен авторами агента. Это не оценка на реальных ТЗ."]
    (HERE / "results.md").write_text("\n".join(out) + "\n", encoding="utf-8")
    print("\n".join(out))


if __name__ == "__main__":
    main()
