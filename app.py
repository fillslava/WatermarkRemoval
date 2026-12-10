"""Local Word watermark cleaner. Run python app.py, or double-click Start Watermark.cmd."""
from __future__ import annotations

import argparse
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, quote, urlsplit
import webbrowser

from cleaner import Document, DocumentError, MAX_FILE
import providers
import revision

ROOT = Path(__file__).resolve().parent
TOKEN = secrets.token_urlsafe(32)
JOBS = OrderedDict()
JOB_LOCK = threading.Lock()
WORD_LOCK = threading.Lock()
MAX_JOBS = 8
MAX_STORED = 96 * 1024 * 1024
TTL = 45 * 60
REVISION_SLOTS = threading.BoundedSemaphore(2)


def word_available():
    if sys.platform != "win32":
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, r"Word.Application\CLSID"):
            return True
    except OSError:
        return False


def convert_doc(data):
    if not word_available():
        raise DocumentError("Older .doc files need Microsoft Word installed for local conversion. Save this file as .docx in Word or LibreOffice, then try again.")
    if not data.startswith(bytes.fromhex("D0CF11E0A1B11AE1")):
        raise DocumentError("This is not a supported binary .doc file. Save it as .docx in Word first.")
    with WORD_LOCK, tempfile.TemporaryDirectory(prefix="watermark-convert-") as folder:
        source = Path(folder) / "input.doc"
        dest = Path(folder) / "converted.docx"
        pid_file = Path(folder) / "word-process.txt"
        source.write_bytes(data)
        try:
            result = subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                 "-File", str(ROOT / "convert-doc.ps1"), "-Source", str(source), "-Destination", str(dest), "-PidFile", str(pid_file)],
                capture_output=True, timeout=90, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired as exc:
            # The helper records only a newly-created Word process, never one
            # that was already open. Close that isolated instance on timeout.
            if pid_file.exists() and (created_pid := pid_file.read_text().strip()).isdigit():
                subprocess.run(["taskkill.exe", "/PID", created_pid, "/T", "/F"],
                               capture_output=True, timeout=10,
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            raise DocumentError("Word conversion took too long. Open the file in Word and save a .docx copy manually.") from exc
        if result.returncode or not dest.exists():
            raise DocumentError("Word could not convert this .doc file. Open it in Word, remove any password, and save it as .docx.")
        return dest.read_bytes()


def cancel_job(job):
    task = job.get("revision")
    if task and task["status"] == "running":
        task["control"].event.set()
        # Do not hold the job lock while closing sockets or stopping a CLI.
        threading.Thread(target=task["control"].cancel, daemon=True).start()


def expire_jobs():
    now = time.monotonic()
    for key in list(JOBS):
        if now - JOBS[key]["touched"] > TTL:
            cancel_job(JOBS[key])
            del JOBS[key]


def get_job(key):
    with JOB_LOCK:
        expire_jobs()
        job = JOBS.get(key)
        if job is None:
            raise DocumentError("This file session has expired. Choose the document again.")
        job["touched"] = time.monotonic()
        JOBS.move_to_end(key)
        return job


def _revision_status(task):
    return {k: task[k] for k in ("id", "status", "completed", "total", "error", "results")}


def run_revision(task, chosen, settings):
    try:
        batches, batch, size = [], [], 0
        for p in chosen:
            if batch and (size + len(p["text"]) > 6000 or len(batch) >= 12):
                batches.append(batch)
                batch, size = [], 0
            batch.append(p)
            size += len(p["text"])
        if batch:
            batches.append(batch)
        results = []
        for batch in batches:
            task["control"].check()
            prompt = revision.prompt_for(batch, settings["instructions"], settings["sample"], settings["terms"])
            response = providers.generate(settings["provider"], settings["model"], prompt, task["control"], settings["route"])
            results.extend(revision.parse_result(response, batch, settings["terms"]))
            with JOB_LOCK:
                task["completed"] += len(batch)
        task["control"].check()
        with JOB_LOCK:
            task["results"] = results
            task["status"] = "done"
    except providers.Cancelled:
        with JOB_LOCK:
            task["status"] = "cancelled"
            task["error"] = "Revision cancelled. No document changes were applied."
    except Exception as exc:
        with JOB_LOCK:
            task["status"] = "cancelled" if task["control"].event.is_set() else "error"
            task["error"] = str(exc) if isinstance(exc, DocumentError) else "The revision could not be completed. No document changes were applied."
    finally:
        REVISION_SLOTS.release()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def service_actions(self):
        with JOB_LOCK:
            expire_jobs()


class Handler(BaseHTTPRequestHandler):
    server_version = "WatermarkLocal/1.0"

    def log_message(self, format, *args):
        pass  # Do not log document names or metadata.

    def setup(self):
        super().setup()
        self.connection.settimeout(100)

    def send(self, status, body, content_type="application/json; charset=utf-8", extra=None):
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        if isinstance(body, str):
            body = body.encode()
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; connect-src 'self'; object-src 'none'; base-uri 'none'; frame-ancestors 'none'; form-action 'none'")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def allowed(self, mutation=False):
        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if self.headers.get("Host") not in hosts:
            self.send(403, {"error": "Open the app from its local address."})
            return False
        origin = self.headers.get("Origin")
        if origin and origin not in {f"http://{h}" for h in hosts}:
            self.send(403, {"error": "Only the local app can access documents."})
            return False
        if mutation and not secrets.compare_digest(self.headers.get("X-Watermark-Token", ""), TOKEN):
            self.send(403, {"error": "Refresh the app before trying again."})
            return False
        return True

    def read_body(self, limit):
        if self.headers.get("Transfer-Encoding"):
            raise DocumentError("This upload format is not supported.")
        try:
            size = int(self.headers.get("Content-Length", "0"))
        except ValueError as exc:
            raise DocumentError("The upload has an invalid size.") from exc
        if not 0 < size <= limit:
            raise DocumentError("Choose a non-empty document smaller than 32 MB.")
        data = self.rfile.read(size)
        if len(data) != size:
            raise DocumentError("The upload was interrupted. Please try again.")
        return data

    def do_GET(self):
        if not self.allowed():
            return
        path = urlsplit(self.path).path
        try:
            if path == "/api/session":
                return self.send(200, {"token": TOKEN, "word_available": word_available(), "app": "watermark-local", "version": 2})
            if path == "/api/providers":
                return self.send(200, providers.discover())
            if path.startswith("/api/paragraphs/"):
                job = get_job(path.split("/")[-1])
                return self.send(200, {"paragraphs": revision.paragraphs(job["document"])})
            if path.startswith("/api/revision-status/"):
                chunks = path.split("/")
                if len(chunks) != 5:
                    raise DocumentError("Invalid revision session.")
                job = get_job(chunks[3])
                with JOB_LOCK:
                    task = job.get("revision")
                    if not task or task["id"] != chunks[4]:
                        raise DocumentError("This revision is out of date. Generate a new review.")
                    status = _revision_status(task)
                return self.send(200, status)
            if path.startswith("/api/image/"):
                chunks = path.split("/")
                if len(chunks) != 5:
                    return self.send(404, {"error": "Image not found."})
                job = get_job(chunks[3])
                c = next((c for c in job["document"].candidates if c.id == chunks[4]), None)
                if c and c.image:
                    return self.send(200, job["document"].raw[c.image], mimetypes.guess_type(c.image)[0] or "image/png")
                return self.send(404, {"error": "Image not found."})
            files = {"/": "index.html", "/app.js": "app.js", "/revision.js": "revision.js", "/style.css": "style.css", "/icon.svg": "icon.svg"}
            if path in files:
                name = files[path]
                return self.send(200, (ROOT / "static" / name).read_bytes(), mimetypes.guess_type(name)[0] or "text/plain")
            self.send(404, {"error": "Not found."})
        except DocumentError as exc:
            self.send(400, {"error": str(exc)})

    def do_POST(self):
        if not self.allowed(mutation=True):
            return
        parsed = urlsplit(self.path)
        try:
            if parsed.path == "/api/inspect":
                data = self.read_body(MAX_FILE)
                name = parse_qs(parsed.query).get("name", ["document.docx"])[0]
                name = name.replace("\\", "/").rsplit("/", 1)[-1]
                name = "".join(c for c in name if ord(c) >= 32)[:200] or "document.docx"
                suffix = Path(name).suffix.lower()
                if suffix not in {".docx", ".doc"}:
                    raise DocumentError("Choose a Word .docx or .doc file.")
                converted = suffix == ".doc"
                if converted:
                    data = convert_doc(data)
                doc = Document(data)
                key = secrets.token_urlsafe(24)
                with JOB_LOCK:
                    expire_jobs()
                    weight = len(data) + sum(map(len, doc.raw.values()))
                    while JOBS and (len(JOBS) >= MAX_JOBS or sum(j["weight"] for j in JOBS.values()) + weight > MAX_STORED):
                        _, evicted = JOBS.popitem(last=False)
                        cancel_job(evicted)
                    JOBS[key] = {"document": doc, "name": name, "weight": weight, "touched": time.monotonic()}
                return self.send(200, {"id": key, "name": name, "size": len(data), "converted": converted,
                                       "candidates": [c.public() for c in doc.candidates]})
            if parsed.path in {"/api/revise", "/api/cancel-revision", "/api/export-revision", "/api/review-paragraph"}:
                payload = json.loads(self.read_body(1024 * 1024))
                if not isinstance(payload, dict) or not isinstance(payload.get("id"), str):
                    raise DocumentError("Choose a document first.")
                job = get_job(payload["id"])
                if parsed.path == "/api/revise":
                    settings = {"provider": payload.get("provider"), "model": payload.get("model", ""),
                                "route": payload.get("route", "connector"),
                                "instructions": payload.get("instructions", ""), "sample": payload.get("sample", ""),
                                "terms": payload.get("terms", [])}
                    chosen = revision.prepare(job["document"], payload.get("paragraphs"),
                                              settings["instructions"], settings["sample"], settings["terms"])
                    providers.validate_options(settings["provider"], settings["model"], payload.get("allow_cloud"), settings["route"])
                    with JOB_LOCK:
                        prior = job.get("revision")
                        if prior and prior["status"] == "running":
                            raise DocumentError("A revision is already running for this document.")
                        if not REVISION_SLOTS.acquire(blocking=False):
                            raise DocumentError("Two revisions are already running. Wait for one to finish.")
                        task = {"id": secrets.token_urlsafe(24), "status": "running", "completed": 0,
                                "total": len(chosen), "error": "", "results": [], "terms": settings["terms"],
                                "control": providers.RunControl()}
                        job["revision"] = task
                    threading.Thread(target=run_revision, args=(task, chosen, settings), daemon=True).start()
                    return self.send(202, {"revision_id": task["id"], "total": len(chosen)})
                with JOB_LOCK:
                    task = job.get("revision")
                    if not task or task["id"] != payload.get("revision_id"):
                        raise DocumentError("The revision is out of date. Generate a new review.")
                if parsed.path == "/api/cancel-revision":
                    task["control"].cancel()
                    return self.send(200, {"ok": True})
                if parsed.path == "/api/review-paragraph":
                    if task["status"] != "done":
                        raise DocumentError("Wait for the revision to finish.")
                    original = next((r["original"] for r in task["results"] if r["id"] == payload.get("paragraph_id")), None)
                    if original is None:
                        raise DocumentError("This paragraph does not belong to the revision.")
                    value = revision.validate_text(payload.get("text"))
                    return self.send(200, {"issues": revision.protection_issues(original, value, task["terms"]),
                                           "diff": revision.word_diff(original, value)})
                if task["status"] != "done" or payload.get("reviewed") is not True:
                    raise DocumentError("Review and accept the edits before saving.")
                edits = payload.get("edits")
                if not isinstance(edits, dict) or not edits:
                    raise DocumentError("Accept at least one revision before saving a revised copy.")
                originals = {r["id"]: r["original"] for r in task["results"]}
                for key, value in edits.items():
                    if key not in originals:
                        raise DocumentError("An accepted edit does not belong to this revision.")
                    revision.validate_text(value)
                    issues = revision.protection_issues(originals[key], value, task["terms"])
                    if issues:
                        raise DocumentError(issues[0])
                cleaned = job["document"].clean(payload.get("selected", []), edits)
                filename = Path(job["name"]).stem + ".revised.docx"
                return self.send(200, cleaned, "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                 {"Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename, safe="")})
            if parsed.path in {"/api/clean", "/api/forget"}:
                payload = json.loads(self.read_body(64 * 1024))
                if not isinstance(payload, dict) or not isinstance(payload.get("id"), str):
                    raise DocumentError("Choose a document first.")
                if parsed.path == "/api/forget":
                    with JOB_LOCK:
                        forgotten = JOBS.pop(payload["id"], None)
                    if forgotten and (task := forgotten.get("revision")) and task["status"] == "running":
                        task["control"].cancel()
                    return self.send(200, {"ok": True})
                job = get_job(payload["id"])
                cleaned = job["document"].clean(payload.get("selected"))
                filename = Path(job["name"]).stem + ".cleaned.docx"
                return self.send(200, cleaned,
                                 "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                 {"Content-Disposition": "attachment; filename*=UTF-8''" + quote(filename, safe="")})
            self.send(404, {"error": "Not found."})
        except (DocumentError, json.JSONDecodeError) as exc:
            self.send(400, {"error": str(exc)})
        except Exception:
            self.send(500, {"error": "This document could not be processed. Your original file has not been changed."})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-browser", action="store_true")
    args = parser.parse_args()
    try:
        server = Server(("127.0.0.1", args.port), Handler)
    except OSError:
        # Reopen our running instance, or choose a free port if another app owns it.
        from urllib.request import urlopen
        try:
            with urlopen(f"http://127.0.0.1:{args.port}/api/session", timeout=2) as response:
                existing = json.load(response)
            if existing.get("app") == "watermark-local":
                if not args.no_browser:
                    webbrowser.open(f"http://127.0.0.1:{args.port}")
                return
        except Exception:
            pass
        server = Server(("127.0.0.1", 0), Handler)
    url = f"http://127.0.0.1:{server.server_port}"
    print(f"Watermark is running at {url}\nWord files are handled locally. Cloud revision is optional. Press Ctrl+C to stop.", flush=True)
    if not args.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        with JOB_LOCK:
            controls = [job["revision"]["control"] for job in JOBS.values()
                        if job.get("revision", {}).get("status") == "running"]
            JOBS.clear()
        for control in controls:
            control.cancel()


if __name__ == "__main__":
    main()
