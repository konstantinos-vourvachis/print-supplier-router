"""Tiny stdlib HTTP server: JSON API + one static page. No framework needed."""
from __future__ import annotations

import datetime as dt
import json
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import llm
from .decide import evaluate, parse_correction
from .model import FIELD_ORDER
from .scenarios import load_all

ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / ".state" / "corrections.json"
STATIC = Path(__file__).resolve().parent / "static"
LOCK = threading.Lock()


class App:
    def __init__(self):
        self.use_llm = llm.enabled()
        self.scen = load_all(llm=self.use_llm)
        STATE.parent.mkdir(exist_ok=True)
        self.corr: dict = json.loads(STATE.read_text()) if STATE.exists() else {}

    def save(self):
        STATE.write_text(json.dumps(self.corr, indent=2))

    def listing(self):
        return [{"id": k, "title": s.job.title, "description": s.job.description,
                 "corrections": sum(len(v) for v in self.corr.get(k, {}).values())} for k, s in self.scen.items()]

    def evaluate(self, sid: str, deadline: str | None):
        sc = self.scen[sid]
        d = dt.date.fromisoformat(deadline) if deadline else None
        out = evaluate(sc.job, sc.quotes, d, self.corr.get(sid, {}))
        out["llm"] = self.use_llm
        return out

    def correct(self, sid: str, supplier: str, field: str, value: str | None):
        sc = self.scen[sid]
        if supplier not in {q.supplier_id for q in sc.quotes} or field not in FIELD_ORDER:
            raise ValueError("unknown supplier or field")
        with LOCK:
            s = self.corr.setdefault(sid, {}).setdefault(supplier, {})
            if value is None or value == "":
                s.pop(field, None)
            else:
                parse_correction(field, value)  # validates; raises ValueError
                s[field] = value
            if not s:
                self.corr[sid].pop(supplier, None)
            if not self.corr[sid]:
                self.corr.pop(sid)
            self.save()

    def reset(self, sid: str):
        with LOCK:
            self.corr.pop(sid, None)
            self.save()


def make_handler(app: App):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body, ctype="application/json"):
            data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", ctype + "; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            u = urlparse(self.path)
            q = {k: v[0] for k, v in parse_qs(u.query).items()}
            try:
                if u.path == "/":
                    return self._send(200, (STATIC / "index.html").read_bytes(), "text/html")
                if u.path == "/api/scenarios":
                    return self._send(200, app.listing())
                if u.path == "/api/evaluate":
                    return self._send(200, app.evaluate(q["scenario"], q.get("deadline")))
                if u.path == "/api/source":
                    sc = app.scen[q["scenario"]]
                    qt = next(x for x in sc.quotes if x.supplier_id == q["supplier"])
                    return self._send(200, {"format": qt.fmt, "path": Path(qt.path).name, "text": qt.raw_text})
                self._send(404, {"error": "not found"})
            except (KeyError, StopIteration, ValueError) as e:
                self._send(400, {"error": f"bad request: {e}"})

        def do_POST(self):
            u = urlparse(self.path)
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
                if u.path == "/api/correct":
                    app.correct(body["scenario"], body["supplier"], body["field"], body.get("value"))
                elif u.path == "/api/reset":
                    app.reset(body["scenario"])
                else:
                    return self._send(404, {"error": "not found"})
                self._send(200, {"ok": True})
            except (KeyError, ValueError) as e:
                self._send(400, {"error": str(e)})

    return H


def serve(host="127.0.0.1", port=8765, open_browser=True):
    app = App()
    srv = ThreadingHTTPServer((host, port), make_handler(app))
    url = f"http://{host}:{port}/"
    print(f"\nComparison UI: {url}   (LLM extraction: {'ON' if app.use_llm else 'off'}; Ctrl-C to stop)\n")
    if open_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
