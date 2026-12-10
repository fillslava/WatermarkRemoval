"""Local model connector and opt-in cloud CLIs. No document logging or shell strings."""
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time

from cleaner import DocumentError
from revision import OUTPUT_SCHEMA

LOCAL_HOST = "127.0.0.1:11434"
TIMEOUT = 240
MAX_REPLY = 2 * 1024 * 1024
PROVIDERS = {"ollama_local", "ollama_cloud", "codex", "claude"}


class Cancelled(DocumentError):
    pass


class RunControl:
    def __init__(self):
        self.event = threading.Event()
        self.lock = threading.Lock()
        self.process = None
        self.connection = None

    def check(self):
        if self.event.is_set():
            raise Cancelled("Revision cancelled. Your document has not been changed.")

    def cancel(self):
        self.event.set()
        with self.lock:
            if self.connection and self.connection.sock:
                try:
                    self.connection.sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass
                self.connection.close()
            if self.process and self.process.poll() is None:
                try:
                    if os.name == "nt":
                        subprocess.run(["taskkill.exe", "/PID", str(self.process.pid), "/T", "/F"],
                                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=10,
                                       creationflags=subprocess.CREATE_NO_WINDOW)
                    else:
                        os.killpg(self.process.pid, signal.SIGTERM)
                except (OSError, subprocess.TimeoutExpired):
                    if self.process.poll() is None:
                        self.process.kill()


def _http(path, payload=None, control=None, timeout=4, cloud=False):
    conn = (http.client.HTTPSConnection("ollama.com", timeout=timeout) if cloud
            else http.client.HTTPConnection(LOCAL_HOST, timeout=timeout))
    if control:
        control.check()
        with control.lock:
            control.connection = conn
    headers = {"Content-Type": "application/json"}
    if cloud:
        key = os.environ.get("OLLAMA_API_KEY", "")
        if payload is not None and not key:
            raise DocumentError("Set OLLAMA_API_KEY before starting the app, or choose the signed-in Ollama connector.")
        if key:
            headers["Authorization"] = "Bearer " + key
    try:
        conn.connect()
        if control:
            control.check()
        conn.request("GET" if payload is None else "POST", path,
                     body=None if payload is None else json.dumps(payload).encode(), headers=headers)
        response = conn.getresponse()
        body = response.read(MAX_REPLY + 1)
        if len(body) > MAX_REPLY:
            raise DocumentError("The model response was too large. Choose fewer paragraphs.")
        if response.status != 200:
            if response.status in {401, 403}:
                raise DocumentError("Ollama Cloud needs sign-in. Use ollama signin, or check OLLAMA_API_KEY for direct cloud access.")
            if response.status == 404:
                raise DocumentError("This Ollama model is not available. Refresh models or add it to Ollama first.")
            if response.status == 429:
                raise DocumentError("Ollama's usage limit was reached. Wait before trying again.")
            raise DocumentError(f"Ollama returned an error ({response.status}). Check that the model supports text generation.")
        return json.loads(body)
    except (OSError, ValueError, http.client.HTTPException) as exc:
        if control:
            control.check()
        raise DocumentError("Could not reach Ollama. Start Ollama and check the chosen model; a large revision may also time out.") from exc
    finally:
        conn.close()
        if control:
            with control.lock:
                if control.connection is conn:
                    control.connection = None


def executable(name):
    found = shutil.which(name + ".exe" if os.name == "nt" else name)
    return found


def is_remote(info):
    return bool(info.get("remote_host") or info.get("remote_model") or
                re.search(r"(?:[:\-]cloud)(?:$|:)", info.get("name", ""), re.I))


def discover():
    local, cloud, note = [], [], ""
    try:
        for model in _http("/api/tags").get("models", []):
            info = _http("/api/show", {"model": model["name"]})
            merged = model | info
            if is_remote(merged):
                cloud.append(model["name"])
            elif "completion" in info.get("capabilities", []):
                local.append(model["name"])
        if not local:
            note = "Ollama is running, but has no local writing model. Add a text-generation model, then refresh."
    except DocumentError as exc:
        note = str(exc)
    return {"local_models": sorted(local), "cloud_models": sorted(cloud), "ollama_note": note,
            "codex": bool(executable("codex")), "claude": bool(executable("claude")),
            "direct_cloud_key": bool(os.environ.get("OLLAMA_API_KEY"))}


def validate_options(provider, model, cloud_allowed, route="connector"):
    if not isinstance(provider, str) or provider not in PROVIDERS:
        raise DocumentError("Choose a supported revision engine.")
    if not isinstance(model, str) or len(model) > 160 or (model and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_./:@+\-]*", model)):
        raise DocumentError("Use a model name, without spaces or command-line options.")
    if provider in {"ollama_local", "ollama_cloud"} and not model:
        raise DocumentError("Choose or enter an Ollama writing model.")
    if provider != "ollama_local" and cloud_allowed is not True:
        raise DocumentError("Enable cloud processing to send selected text to this provider, or use local Ollama.")
    if not isinstance(route, str) or route not in {"connector", "direct"}:
        raise DocumentError("Choose the local connector or direct Ollama Cloud API.")
    if provider in {"codex", "claude"} and not executable(provider):
        raise DocumentError(f"Install the native {provider} CLI and sign in, then restart the app.")
    if provider == "ollama_local":
        # Check server metadata, not only the name: a cloud model can be aliased.
        info = _http("/api/show", {"model": model})
        if is_remote(info | {"name": model}):
            raise DocumentError("That model runs in the cloud. Select Ollama Cloud and enable cloud processing.")
        if "completion" not in info.get("capabilities", []):
            raise DocumentError("Choose a local text-generation model; embedding models cannot revise text.")


def _run(command, prompt, folder, control, env=None):
    control.check()
    try:
        proc = subprocess.Popen(command, cwd=folder, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env=env,
                                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                                start_new_session=os.name != "nt")
    except OSError as exc:
        raise DocumentError("Could not start the selected CLI. Check its installation.") from exc
    with control.lock:
        control.process = proc
    started = time.monotonic()
    try:
        data = prompt.encode("utf-8")
        while True:
            if control.event.is_set() or time.monotonic() - started > TIMEOUT:
                timed_out = not control.event.is_set()
                control.cancel()
                proc.communicate(timeout=10)
                if timed_out:
                    raise DocumentError("The model took more than four minutes. Try a smaller selection or another model.")
                control.check()
            try:
                out, err = proc.communicate(input=data, timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                data = None
        control.check()
        if proc.returncode:
            details = err.decode("utf-8", errors="replace").lower()
            # Claude reports account errors in its JSON result on stdout.
            # Classify locally without exposing provider output or document text.
            if len(out) <= MAX_REPLY:
                try:
                    envelope = json.loads(out)
                    if isinstance(envelope, dict) and envelope.get("is_error"):
                        details += " " + str(envelope.get("result", "")).lower()
                except (ValueError, UnicodeError):
                    pass
            if any(t in details for t in ("login", "log in", "authentication", "not authenticated", "sign in")):
                raise DocumentError("The CLI needs sign-in. Sign in using its own terminal command, then retry.")
            if any(t in details for t in ("rate limit", "usage limit", "weekly limit", "daily limit", "quota", "credit balance")):
                raise DocumentError("The provider's usage limit was reached. Try later or use another engine.")
            raise DocumentError("The CLI could not generate a revision. Check its sign-in, model name and version in a terminal.")
        if len(out) > MAX_REPLY:
            raise DocumentError("The model response was too large. Try fewer paragraphs.")
        return out.decode("utf-8", errors="strict")
    finally:
        with control.lock:
            control.process = None


def generate(provider, model, prompt, control, route="connector"):
    control.check()
    if provider in {"ollama_local", "ollama_cloud"}:
        if provider == "ollama_local":
            validate_options(provider, model, False)
        cloud = provider == "ollama_cloud" and route == "direct"
        request = {"model": model, "messages": [{"role": "user", "content": prompt}],
                   "stream": False, "options": {"temperature": 0.3, "num_predict": 8192}}
        # Ollama Cloud does not support structured-output schemas on all models.
        # JSON shape is still validated locally for every connector.
        if provider == "ollama_local":
            request["format"] = OUTPUT_SCHEMA
            request["options"]["num_ctx"] = 16384
        response = _http("/api/chat", request, control, TIMEOUT, cloud=cloud)
        control.check()
        content = response.get("message", {}).get("content")
        if not isinstance(content, str) or not content.strip():
            raise DocumentError("Ollama returned no revised text. Choose another text-generation model.")
        return content
    with tempfile.TemporaryDirectory(prefix="watermark-revision-") as folder:
        schema = Path(folder) / "schema.json"
        schema.write_text(json.dumps(OUTPUT_SCHEMA), encoding="utf-8")
        if provider == "codex":
            output = Path(folder) / "result.json"
            command = [executable("codex"), "--no-daemon", "-a", "never", "exec", "--ignore-user-config",
                       "--ephemeral", "--skip-git-repo-check", "--sandbox", "read-only", "--color", "never",
                       "--output-schema", str(schema), "--output-last-message", str(output),
                       "-c", "project_doc_max_bytes=0", "-c", 'web_search="disabled"',
                       "-c", 'model_reasoning_effort="low"']
            for flag in ("shell_tool", "multi_agent", "multi_agent_v2", "apps", "plugins", "hooks", "memories",
                         "skill_search", "browser_use", "browser_use_external", "in_app_browser", "computer_use",
                         "view_image", "image_generation", "workspace_dependencies", "code_mode_host", "goals"):
                command.extend(["--disable", flag])
            if model:
                command.extend(["--model", model])
            command.append("-")
            _run(command, prompt, folder, control)
            if not output.exists() or output.stat().st_size > MAX_REPLY:
                raise DocumentError("Codex did not produce a usable revision.")
            return output.read_text(encoding="utf-8")
        empty_mcp = Path(folder) / "mcp.json"
        empty_mcp.write_text('{"mcpServers":{}}', encoding="utf-8")
        command = [executable("claude"), "-p", "--safe-mode", "--tools", "", "--disable-slash-commands",
                   "--no-chrome", "--no-session-persistence", "--strict-mcp-config", "--mcp-config", str(empty_mcp),
                   "--setting-sources", "", "--permission-mode", "dontAsk", "--settings", '{"disableAllHooks":true}',
                   "--output-format", "json", "--json-schema", json.dumps(OUTPUT_SCHEMA)]
        if model:
            command.extend(["--model", model])
        env = os.environ.copy()
        env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
        raw = _run(command, prompt, folder, control, env)
        try:
            envelope = json.loads(raw)
        except ValueError as exc:
            raise DocumentError("Claude returned an invalid response.") from exc
        if envelope.get("is_error"):
            raise DocumentError("Claude could not finish the revision. Check sign-in, model access and usage limits.")
        return envelope.get("structured_output") or envelope.get("result") or raw
