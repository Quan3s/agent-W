#!/usr/bin/env python3
"""Termux Agent - a ChatGPT-style web UI for any OpenAI-compatible API.

Pure Python standard library. No pip installs, no litellm, no databases.

    python3 server.py --port 8080
"""
from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import os
import re
import sys
import threading
import traceback
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional

from agent import Agent
from mcp import MCPManager
from plugins import PluginManager
from skills import SkillManager
from store import SessionStore
from tools import ToolRegistry


APP_DIR = Path(__file__).resolve().parent
DEFAULT_CONFIG: Dict[str, Any] = {
    "base_url": os.environ.get("AI_BASE_URL", ""),
    "api_key": os.environ.get("AI_API_KEY", os.environ.get("OPENAI_API_KEY", "")),
    "model": os.environ.get("AI_MODEL", ""),
    "model_name": os.environ.get("AI_MODEL_NAME", "Assistant"),
    "temperature": 0.7,
    "max_tokens": 8192,
    "cwd": str(APP_DIR),
    "system_prompt_extra": "",
    "include_usage": True,
    "theme": "dark",
}


class AppState:
    def __init__(self, app_dir: Path):
        self.app_dir = app_dir
        self.config_path = app_dir / "config.json"
        self.config = self._load_config()
        self.store = SessionStore(app_dir / "session")
        self.mcp = MCPManager(app_dir)
        self.skills = SkillManager(app_dir)
        self.plugins = PluginManager(app_dir, {"app_dir": str(app_dir), "config": self.config})
        self.registry = ToolRegistry(
            app_dir, self.config.get("cwd") or app_dir, self.mcp,
            self.skills, self.plugins, self.config,
        )
        self.agent = Agent(self.config, self.store, self.registry)
        self.registry.agent = self.agent
        self._cancel_lock = threading.Lock()
        self._cancels: Dict[str, threading.Event] = {}

    def begin_cancel(self, sid: str) -> threading.Event:
        event = threading.Event()
        with self._cancel_lock:
            self._cancels[sid] = event
        return event

    def request_cancel(self, sid: str) -> bool:
        with self._cancel_lock:
            event = self._cancels.get(sid)
        if not event:
            return False
        event.set()
        # Unblock a stream that is waiting for the next LLM token.
        response = getattr(event, "response", None)
        if response is not None:
            try:
                response.close()
            except Exception:
                pass
        return True

    def end_cancel(self, sid: str, event: threading.Event) -> None:
        with self._cancel_lock:
            if self._cancels.get(sid) is event:
                self._cancels.pop(sid, None)

    def _load_config(self) -> Dict[str, Any]:
        config = dict(DEFAULT_CONFIG)
        if self.config_path.is_file():
            try:
                data = json.loads(self.config_path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    config.update(data)
            except (ValueError, OSError):
                pass
        return config

    def save_config(self, incoming: Dict[str, Any]) -> Dict[str, Any]:
        allowed = list(DEFAULT_CONFIG.keys()) + ["headers"]
        for key in allowed:
            if key in incoming:
                self.config[key] = incoming[key]
        # Tool-call loops are unlimited now; drop the legacy setting.
        self.config.pop("max_iterations", None)
        self.config["cwd"] = str(self.config.get("cwd") or self.app_dir)
        self.registry.workspace = str(Path(self.config["cwd"]).resolve())
        self.config_path.write_text(
            json.dumps(self.config, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        return self.config

    def public_config(self) -> Dict[str, Any]:
        cfg = dict(self.config)
        cfg["has_api_key"] = bool(cfg.get("api_key"))
        return cfg


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "TermuxAgent/1.0"
    state: AppState

    # ------------------------------------------------------------------ utils
    def log_message(self, fmt: str, *args: Any) -> None:
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, status: int, body: bytes, ctype: str, extra: Optional[Dict[str, str]] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _json(self, obj: Any, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8")

    def _error(self, message: str, status: int = 400) -> None:
        self._json({"error": message, "ok": False}, status)

    def _read_json(self) -> Dict[str, Any]:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def _query(self) -> Dict[str, str]:
        parsed = urllib.parse.urlparse(self.path)
        return {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}

    def _route(self) -> str:
        return urllib.parse.urlparse(self.path).path

    # ------------------------------------------------------------------- GET
    def do_GET(self) -> None:
        route = self._route()
        try:
            if route in ("/", "/index.html", "/agent.html"):
                # Keep the chat UI in its own file: other agents on this VM may
                # overwrite web/index.html for unrelated projects.
                return self._static("agent.html")
            if route.startswith("/api/"):
                return self._api_get(route)
            return self._static(route.lstrip("/"))
        except Exception as exc:
            traceback.print_exc()
            self._error(f"Server error: {exc}", 500)

    def _api_get(self, route: str) -> None:
        state = self.state
        if route == "/api/config":
            return self._json({"ok": True, "config": state.public_config()})
        if route == "/api/sessions":
            return self._json({"ok": True, "sessions": state.store.list()})
        if route.startswith("/api/session/"):
            sid = route.rsplit("/", 1)[-1]
            session = state.store.get(sid)
            if not session:
                return self._error("Session not found", 404)
            return self._json({"ok": True, "session": session})
        if route == "/api/tools":
            tools = state.registry.definitions()
            return self._json({
                "ok": True,
                "count": len(tools),
                "tools": [{"name": t.get("function", {}).get("name"),
                           "description": (t.get("function", {}).get("description") or "")[:200]}
                          for t in tools],
            })
        if route == "/api/skills":
            return self._json({"ok": True, "skills": state.skills.list()})
        if route == "/api/plugins":
            return self._json({"ok": True, "plugins": state.plugins.list()})
        if route == "/api/mcp":
            return self._json({"ok": True, "servers": state.mcp.status()})
        if route == "/api/commands":
            commands = [
                {"id": "/new", "label": "New chat", "description": "Tạo session mới"},
                {"id": "/clear", "label": "Clear chat", "description": "Xoá nội dung session hiện tại"},
                {"id": "/settings", "label": "Settings", "description": "Base URL, API key, model"},
                {"id": "/model", "label": "Change model", "description": "Chọn model nhanh"},
                {"id": "/tools", "label": "Tools", "description": "Xem tool / skill / plugin / MCP"},
                {"id": "/usage", "label": "Token usage", "description": "Hiện số token đã dùng"},
                {"id": "/help", "label": "Help", "description": "Hướng dẫn dùng"},
            ]
            for skill in state.skills.list():
                commands.append({"id": "/" + skill["name"], "label": skill["name"],
                                 "description": "Skill: " + (skill.get("description") or "")[:80]})
            return self._json({"ok": True, "commands": commands})
        if route == "/api/models":
            return self._proxy_models()
        if route == "/api/file":
            return self._serve_upload(self._query().get("path", ""))
        return self._error("Not found", 404)

    def _static(self, name: str) -> None:
        root = (self.state.app_dir / "web").resolve()
        candidate = (root / name).resolve()
        if root not in candidate.parents and candidate != root:
            return self._error("Forbidden", 403)
        if name in ("", "."):
            candidate = root / "agent.html"
        if not candidate.is_file():
            return self._error("Not found", 404)
        ctype = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or "javascript" in ctype or "json" in ctype:
            ctype += "; charset=utf-8"
        self._send(200, candidate.read_bytes(), ctype)

    def _serve_upload(self, rel: str) -> None:
        root = (self.state.app_dir / "uploads").resolve()
        candidate = (root / rel).resolve()
        if root not in candidate.parents or not candidate.is_file():
            return self._error("File not found", 404)
        ctype = mimetypes.guess_type(candidate.name)[0] or "application/octet-stream"
        self._send(200, candidate.read_bytes(), ctype)

    def _proxy_models(self) -> None:
        cfg = self.state.config
        base = str(cfg.get("base_url") or "").rstrip("/")
        if not base:
            return self._error("Chưa cấu hình base URL")
        url = base.rstrip("/")
        if not url.endswith("/v1"):
            url += "/v1"
        url += "/models"
        headers = {"Accept": "application/json"}
        if cfg.get("api_key"):
            headers["Authorization"] = "Bearer " + str(cfg["api_key"])
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=20) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            ids = [m.get("id") for m in data.get("data", []) if isinstance(m, dict) and m.get("id")]
            self._json({"ok": True, "models": ids})
        except Exception as exc:
            self._error(f"Không lấy được danh sách model: {exc}", 502)

    # ------------------------------------------------------------------ POST
    def do_POST(self) -> None:
        route = self._route()
        try:
            if route == "/api/config":
                return self._post_config()
            if route == "/api/session/new":
                return self._new_session()
            if route == "/api/upload":
                return self._upload()
            if route == "/api/test":
                return self._test_connection()
            if route == "/api/reload":
                self.state.skills.reload()
                self.state.plugins.reload()
                self.state.mcp.reload()
                return self._json({"ok": True})
            if route == "/api/stop":
                return self._stop()
            if route == "/api/chat":
                return self._chat()
            return self._error("Not found", 404)
        except Exception as exc:
            traceback.print_exc()
            self._error(f"Server error: {exc}", 500)

    def _post_config(self) -> None:
        incoming = self._read_json()
        config = self.state.save_config(incoming.get("config", incoming))
        self._json({"ok": True, "config": self.state.public_config()})

    def _new_session(self) -> None:
        body = self._read_json()
        meta = {"model": self.state.config.get("model", ""), "base_url": self.state.config.get("base_url", "")}
        session = self.state.store.create(str(body.get("title") or "New chat"), meta)
        self._json({"ok": True, "session": session})

    def _upload(self) -> None:
        body = self._read_json()
        sid = str(body.get("session_id") or "shared")
        if not re.match(r"^[A-Za-z0-9_-]{1,64}$", sid):
            sid = "shared"
        target = self.state.app_dir / "uploads" / sid
        target.mkdir(parents=True, exist_ok=True)
        files = body.get("files") or []
        saved = []
        for item in files:
            if not isinstance(item, dict):
                continue
            name = os.path.basename(str(item.get("name") or "file.txt"))
            name = re.sub(r"[^\w.\-() ]", "_", name)[:120] or "file.txt"
            try:
                raw = base64.b64decode(str(item.get("data") or ""), validate=False)
            except Exception:
                continue
            if len(raw) > 20 * 1024 * 1024:
                continue
            path = target / name
            suffix = 1
            while path.exists():
                path = target / (f"{Path(name).stem}_{suffix}{Path(name).suffix}")
                suffix += 1
            path.write_bytes(raw)
            rel = str(path.relative_to(self.state.app_dir))
            mime = str(item.get("type") or "") or mimetypes.guess_type(name)[0] or "application/octet-stream"
            inline = None
            data_url = None
            if mime.startswith("image/"):
                # Images are sent to the model as OpenAI `image_url` parts. Keep the
                # data URL in the session so the conversation stays self-contained.
                if len(raw) <= 8 * 1024 * 1024:
                    data_url = f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
            elif len(raw) < 200_000:
                try:
                    inline = raw.decode("utf-8")[:20_000]
                except UnicodeDecodeError:
                    inline = None
            saved.append({
                "name": name,
                "path": rel,
                "absolute_path": str(path),
                "size": len(raw),
                "type": mime,
                "inline": inline,
                "data_url": data_url,
                "detail": item.get("detail") or "auto",
                "url": "/api/file?path=" + urllib.parse.quote(rel.replace("uploads/", "", 1)),
            })
        self._json({"ok": True, "files": saved})

    def _test_connection(self) -> None:
        body = self._read_json()
        cfg = dict(self.state.config)
        if body.get("config"):
            cfg.update(body["config"])
        base = str(cfg.get("base_url") or "").rstrip("/")
        if not base.endswith("/v1"):
            base += "/v1"
        if not str(cfg.get("model") or ""):
            return self._error("Thiếu model name")
        headers = {"Content-Type": "application/json"}
        if cfg.get("api_key"):
            headers["Authorization"] = "Bearer " + str(cfg["api_key"])
        payload = {
            "model": cfg["model"],
            "messages": [{"role": "user", "content": "Reply with the single word: ok"}],
            "max_tokens": 16,
            "stream": False,
        }
        try:
            req = urllib.request.Request(base + "/chat/completions", data=json.dumps(payload).encode(),
                                         headers=headers, method="POST")
            with urllib.request.urlopen(req, timeout=40) as resp:
                data = json.loads(resp.read().decode("utf-8", "replace"))
            text = data.get("choices", [{}])[0].get("message", {}).get("content", "")
            self._json({"ok": True, "reply": str(text)[:200]})
        except urllib.error.HTTPError as exc:
            self._error(f"HTTP {exc.code}: {exc.read().decode('utf-8', 'replace')[:500]}", 502)
        except Exception as exc:
            self._error(f"Kết nối thất bại: {exc}", 502)

    def _stop(self) -> None:
        body = self._read_json()
        sid = str(body.get("session_id") or "")
        stopped = self.state.request_cancel(sid) if sid else False
        return self._json({"ok": True, "stopped": stopped})

    def _chat(self) -> None:
        body = self._read_json()
        sid = str(body.get("session_id") or "")
        session = self.state.store.get(sid)
        if not session:
            return self._error("Session not found", 404)
        text = str(body.get("text") or "").strip()
        attachments = body.get("attachments") or []
        if not text and not attachments:
            return self._error("Hãy nhập nội dung hoặc đính kèm file")
        cancel = self.state.begin_cancel(sid)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-transform")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()
        self.close_connection = True
        try:
            for event in self.state.agent.run(session, text, attachments, cancel=cancel):
                if cancel.is_set():
                    break
                payload = json.dumps(event, ensure_ascii=False)
                try:
                    self.wfile.write(("event: " + str(event.get("type", "message")) + "\n" +
                                      "data: " + payload + "\n\n").encode("utf-8"))
                    self.wfile.flush()
                except (BrokenPipeError, ConnectionResetError):
                    cancel.set()
                    break
        finally:
            self.state.end_cancel(sid, cancel)

    # ---------------------------------------------------------------- DELETE
    def do_DELETE(self) -> None:
        route = self._route()
        if route.startswith("/api/session/"):
            sid = route.rsplit("/", 1)[-1]
            if self.state.store.delete(sid):
                return self._json({"ok": True})
            return self._error("Session not found", 404)
        self._error("Not found", 404)


def main() -> None:
    parser = argparse.ArgumentParser(description="Termux Agent web server")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", 8080)))
    parser.add_argument("--dir", default=str(APP_DIR), help="application data directory")
    args = parser.parse_args()
    app_dir = Path(args.dir).resolve()
    Handler.state = AppState(app_dir)
    server = ThreadingHTTPServer((args.host, args.port), Handler)
    server.daemon_threads = True
    cfg = Handler.state.config
    print(f"Termux Agent ready at http://{args.host}:{args.port}", flush=True)
    print(f"base_url={cfg.get('base_url') or '(unset)'}  model={cfg.get('model') or '(unset)'}", flush=True)
    print(f"sessions={app_dir / 'session'}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
