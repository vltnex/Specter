"""Клиент Gemini (REST, только стандартная библиотека): повторы, JSON, кэш на диске."""
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path


class LLMError(Exception):
    pass


def load_env(path=".env") -> None:
    p = Path(path)
    if not p.exists():
        return
    for line in p.read_text(encoding="utf-8-sig").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


class Gemini:
    def __init__(self, cache_dir=None):
        self.key = os.environ.get("GEMINI_API_KEY", "")
        self.model = os.environ.get("GEMINI_MODEL", "gemini-3-flash-preview")
        if not self.key or self.key.startswith("your_"):
            raise LLMError("Нет GEMINI_API_KEY. Скопируйте .env.example в .env и впишите ключ.")
        self.cache = Path(cache_dir) if cache_dir else None
        self.calls = self.cached = 0
        self.lock = threading.Lock()  # агенты вызывают модель из нескольких потоков
        self.local = threading.local()  # local.hit: был ли последний ответ этого потока из кэша

    def ask(self, system: str, user: str, temperature: float = 0.1, salt: str = "") -> dict:
        path = None
        if self.cache:
            raw = json.dumps([self.model, system, user, temperature, salt], ensure_ascii=False)
            path = self.cache / (hashlib.sha256(raw.encode()).hexdigest() + ".json")
            if path.exists():
                try:
                    result = json.loads(path.read_text(encoding="utf-8"))
                    with self.lock:
                        self.cached += 1
                    self.local.hit = True
                    return result
                except ValueError:
                    pass
        result = self._request(system, user, temperature)
        self.local.hit = False
        with self.lock:
            self.calls += 1
        if path:
            self.cache.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(f".{threading.get_ident()}.tmp")
            tmp.write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, path)  # другой поток не прочитает недописанный файл
        return result

    def _request(self, system, user, temperature):
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{self.model}:generateContent"
        body = json.dumps({
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": temperature, "responseMimeType": "application/json"},
        }).encode()
        last = ""
        for attempt in range(6):
            req = urllib.request.Request(url, body, {
                "Content-Type": "application/json", "x-goog-api-key": self.key})
            try:
                with urllib.request.urlopen(req, timeout=300) as r:
                    data = json.load(r)
                parts = data["candidates"][0]["content"]["parts"]
                result = json.loads("".join(x.get("text", "") for x in parts if not x.get("thought")))
                if not isinstance(result, dict):
                    raise ValueError("ответ не является JSON-объектом")
                return result
            except urllib.error.HTTPError as e:
                last = f"HTTP {e.code}: {e.read().decode(errors='replace')[:400]}"
                if e.code not in (429, 500, 502, 503, 504):
                    break
            except (OSError, KeyError, IndexError, TypeError, ValueError) as e:
                last = repr(e)
            if attempt < 5:
                wait = min(15 * (attempt + 1), 60)
                print(f"  повтор через {wait} с ({last[:120]})")
                time.sleep(wait)
        raise LLMError(f"Модель не ответила: {last}")
