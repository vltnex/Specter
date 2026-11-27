"""Веб-интерфейс: python server.py, затем http://127.0.0.1:8000"""
import json
import tempfile
import threading
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from agent import report
from agent.reader import read_lines
from main import ROOT, check, make_llm

PORT, LIMIT = 8000, 20 * 1024 * 1024
TYPES = {".pdf", ".md", ".txt", ".docx"}
JOBS = {}
BUSY = threading.Lock()


def work(job, src, name):
    try:
        res, meta = check(src, make_llm(), job["log"].append, name=name, on_event=job["trace"].append)
        job["lines"] = read_lines(src)
        t = job["trace"][-1]["t"] if job["trace"] else 0
        job["trace"].append({"agent": "Reporter", "role": "Отчет и вердикт (код)", "stage": "report",
                             "status": "done", "t": t, "duration": 0})
        job["result"] = {**res, "meta": meta, "verdict": report.verdict(res["findings"], res["failed"])[0],
                         "markdown": report.markdown(res, meta)}
    except (Exception, SystemExit) as e:  # ошибка должна дойти до страницы
        job["error"] = str(e) or type(e).__name__
    finally:
        Path(src).unlink(missing_ok=True)
        BUSY.release()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, kind="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", f"{kind}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def local(self):
        return self.headers.get("Host", "").split(":")[0] in ("127.0.0.1", "localhost")

    def do_GET(self):
        if not self.local():
            return self.send(403, {"error": "forbidden"})
        path = urlparse(self.path).path
        if path == "/":
            return self.send(200, (ROOT / "web" / "index.html").read_bytes(), "text/html")
        job = JOBS.get(path.removeprefix("/job/"))
        return self.send(200, job) if job else self.send(404, {"error": "Не найдено"})

    def do_POST(self):
        url = urlparse(self.path)
        # свой заголовок не дает посторонним сайтам запускать проверку
        if not self.local() or url.path != "/check" or self.headers.get("X-SpecDuel") != "1":
            return self.send(403, {"error": "forbidden"})
        name = Path(parse_qs(url.query).get("name", ["file.md"])[0]).name
        size = int(self.headers.get("Content-Length") or 0)
        if Path(name).suffix.lower() not in TYPES or not 0 < size <= LIMIT:
            return self.send(400, {"error": "Нужен PDF, DOCX, MD или TXT до 20 МБ"})
        data = self.rfile.read(size)
        if not BUSY.acquire(blocking=False):
            return self.send(409, {"error": "Уже идет проверка"})
        with tempfile.NamedTemporaryFile(delete=False, suffix=Path(name).suffix) as f:
            f.write(data)
        job_id = uuid.uuid4().hex
        job = JOBS[job_id] = {"log": [], "trace": [], "lines": None, "result": None, "error": None}
        threading.Thread(target=work, args=(job, f.name, name), daemon=True).start()
        self.send(202, {"id": job_id})


if __name__ == "__main__":
    print(f"SpecDuel: http://127.0.0.1:{PORT}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
