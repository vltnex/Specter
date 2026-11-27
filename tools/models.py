"""Какие модели Gemini доступны ключу из .env: python -m tools.models [--ping МОДЕЛЬ]
Ключ читается из .env и не печатается."""
import json
import os
import sys
import urllib.error
import urllib.request

from agent.llm import Gemini, LLMError, load_env
from main import ROOT


def main():
    load_env(ROOT / ".env")
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key or key.startswith("your_"):
        sys.exit("Нет GEMINI_API_KEY в .env")
    req = urllib.request.Request("https://generativelanguage.googleapis.com/v1beta/models?pageSize=1000",
                                 headers={"x-goog-api-key": key})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        sys.exit(f"HTTP {e.code}: {e.read().decode(errors='replace')[:300]}")
    names = [m["name"].removeprefix("models/") for m in data.get("models", [])
             if "generateContent" in m.get("supportedGenerationMethods", [])]
    print("Модели с generateContent:")
    for n in names:
        print(" ", n)
    current = os.environ.get("GEMINI_MODEL", "")
    print(f"GEMINI_MODEL={current}: {'есть' if current in names else 'НЕТ в списке'}")
    if "--ping" in sys.argv:
        model = sys.argv[sys.argv.index("--ping") + 1] if len(sys.argv) > sys.argv.index("--ping") + 1 else current
        os.environ["GEMINI_MODEL"] = model
        try:
            print(model, "->", Gemini().ask("Отвечай только JSON.", 'Верни {"ok": true}'))
        except LLMError as e:
            sys.exit(str(e))


if __name__ == "__main__":
    main()
