"""Чтение документа: PDF, MD, TXT, DOCX. Результат: список строк."""
from pathlib import Path


def read_lines(path: str) -> list[str]:
    p = Path(path)
    ext = p.suffix.lower()
    if ext == ".pdf":
        import pdfplumber
        with pdfplumber.open(p) as pdf:
            text = "\n".join(page.extract_text() or "" for page in pdf.pages)
    elif ext == ".docx":
        from docx import Document
        from docx.table import Table
        parts = []
        for block in Document(p).iter_inner_content():
            if isinstance(block, Table):
                parts += [" | ".join(c.text for c in r.cells) for r in block.rows]
            else:
                parts.append(block.text)
        text = "\n".join(parts)
    elif ext in (".md", ".txt"):
        text = p.read_text(encoding="utf-8-sig")
    else:
        raise SystemExit(f"Неподдерживаемый формат: {ext}")
    if not text.strip():
        raise SystemExit("В документе нет текста (возможно, это скан).")
    return text.splitlines()


def numbered(lines: list[str]) -> str:
    return "\n".join(f"{i}: {line}" for i, line in enumerate(lines, 1))
