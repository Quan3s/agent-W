"""Minimal MCP client (stdio + streamable HTTP), standard library only.

Config file: ./mcp.json
{
  "mcpServers": {
    "filesystem": {"command": "npx", "args": ["-y", "@modelcontextprotocol/server-filesystem", "/tmp"]},
    "remote":     {"url": "https://example.com/mcp", "headers": {"Authorization": "Bearer ..."}}
  }
}
OpenCode's shape {"mcp": {"servers": {...}}} is accepted too.
"""
from __future__ import annotations

import json
import os
import queue
import subprocess
import threading
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional


class MCPClient:
    def __init__(self, name: str, cfg: Dict[str, Any]):
        self.name = name
        self.cfg = cfg
        self.mode = "http" if cfg.get("url") else "stdio"
        self.tools: List[Dict[str, Any]] = []
        self.error: Optional[str] = None
        self._id = 0
        self._pending: Dict[int, queue.Queue] = {}
        self._lock = threading.Lock()
        self._proc: Optional[subprocess.Popen] = None
        self._reader: Optional[threading.Thread] = None
        self._stderr: Optional[threading.Thread] = None
        self._errbuf: List[str] = []
        self._ready = False

    # ---------------------------------------------------------------- lifecycle
    def start(self, timeout: float = 12.0) -> None:
        if self._ready:
            return
        try:
            if self.mode == "stdio":
                self._start_stdio()
            self.initialize(timeout)
            listing = self.call("tools/list", {}, timeout)
            self.tools = listing.get("tools", []) if isinstance(listing, dict) else []
            self._ready = True
        except Exception as exc:  # pragma: no cover - network/process failure
            self.error = f"{type(exc).__name__}: {exc}"
            self.stop()

    def _start_stdio(self) -> None:
        command = self.cfg.get("command")
        if not command:
            raise ValueError("mcp server has no command or url")
        args = list(self.cfg.get("args") or [])
        env = dict(os.environ)
        env.update({str(k): str(v) for k, v in (self.cfg.get("env") or {}).items()})
        self._proc = subprocess.Popen(
            [command] + args,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            cwd=self.cfg.get("cwd") or None,
            bufsize=1,
        )
        self._reader = threading.Thread(target=self._read_stdout, daemon=True)
        self._reader.start()
        self._stderr = threading.Thread(target=self._read_stderr, daemon=True)
        self._stderr.start()

    def _read_stderr(self) -> None:
        assert self._proc and self._proc.stderr
        for line in self._proc.stderr:
            self._errbuf.append(line.decode("utf-8", "replace").rstrip())
            if len(self._errbuf) > 100:
                self._errbuf.pop(0)

    def _read_stdout(self) -> None:
        assert self._proc and self._proc.stdout
        for line in self._proc.stdout:
            try:
                msg = json.loads(line.decode("utf-8", "replace"))
            except ValueError:
                continue
            mid = msg.get("id")
            if mid is not None:
                with self._lock:
                    waiter = self._pending.pop(int(mid), None)
                if waiter:
                    waiter.put(msg)

    def stop(self) -> None:
        proc = self._proc
        self._proc = None
        if proc:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    # -------------------------------------------------------------- json-rpc
    def _next_id(self) -> int:
        with self._lock:
            self._id += 1
            return self._id

    def call(self, method: str, params: Dict[str, Any], timeout: float = 30.0) -> Dict[str, Any]:
        mid = self._next_id()
        payload = {"jsonrpc": "2.0", "id": mid, "method": method, "params": params}
        waiter: queue.Queue = queue.Queue()
        with self._lock:
            self._pending[mid] = waiter
        try:
            if self.mode == "http":
                result = self._http(payload, timeout)
                waiter.put(result)
            else:
                if not self._proc or self._proc.poll() is not None:
                    raise RuntimeError("mcp process is not running")
                assert self._proc.stdin
                self._proc.stdin.write(json.dumps(payload).encode("utf-8") + b"\n")
                self._proc.stdin.flush()
            try:
                response = waiter.get(timeout=timeout)
            except queue.Empty:
                raise TimeoutError(f"MCP {self.name}: {method} timed out")
            if "error" in response:
                raise RuntimeError(str(response["error"]))
            return response.get("result") or {}
        finally:
            with self._lock:
                self._pending.pop(mid, None)

    def _http(self, payload: Dict[str, Any], timeout: float) -> Dict[str, Any]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        headers.update({str(k): str(v) for k, v in (self.cfg.get("headers") or {}).items()})
        req = urllib.request.Request(
            str(self.cfg["url"]),
            data=json.dumps(payload).encode("utf-8"),
            headers=headers,
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", "replace")
        ctype = resp.headers.get("Content-Type", "")
        if "text/event-stream" in ctype:
            for line in raw.splitlines():
                if line.startswith("data:"):
                    try:
                        return json.loads(line[5:].strip())
                    except ValueError:
                        continue
            return {}
        return json.loads(raw or "{}")

    def initialize(self, timeout: float) -> None:
        self.call("initialize", {
            "protocolVersion": "2024-11-05",
            "capabilities": {},
            "clientInfo": {"name": "termux-agent", "version": "1.0"},
        }, timeout)
        if self.mode == "stdio":
            self.call("notifications/initialized", {}, min(timeout, 5.0))

    # ------------------------------------------------------------------- tools
    def call_tool(self, name: str, args: Dict[str, Any], timeout: float = 60.0) -> str:
        result = self.call("tools/call", {"name": name, "arguments": args}, timeout)
        parts: List[str] = []
        for block in result.get("content", []) or []:
            if not isinstance(block, dict):
                parts.append(str(block))
            elif block.get("type") == "text":
                parts.append(str(block.get("text", "")))
            elif block.get("type") == "resource":
                parts.append(json.dumps(block.get("resource"), ensure_ascii=False))
            else:
                parts.append(json.dumps(block, ensure_ascii=False))
        if result.get("isError"):
            parts.insert(0, "MCP ERROR: ")
        text = "\n".join(parts).strip()
        return text or json.dumps(result, ensure_ascii=False)

    def status(self) -> Dict[str, Any]:
        return {
            "name": self.name,
            "mode": self.mode,
            "tools": [t.get("name") for t in self.tools],
            "error": self.error,
        }


class MCPManager:
    def __init__(self, app_dir: str | Path):
        self.app_dir = Path(app_dir).resolve()
        self.clients: Dict[str, MCPClient] = {}
        self.loaded = False
        self._lock = threading.Lock()

    def _config(self) -> Dict[str, Any]:
        for path in (self.app_dir / "mcp.json",):
            if path.is_file():
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    return data.get("mcpServers") or (data.get("mcp") or {}).get("servers") or {}
                except (ValueError, OSError):
                    return {}
        return {}

    def ensure_loaded(self) -> None:
        with self._lock:
            if self.loaded:
                return
            self.loaded = True
            for name, cfg in self._config().items():
                if not isinstance(cfg, dict) or cfg.get("disabled"):
                    continue
                client = MCPClient(str(name), cfg)
                self.clients[str(name)] = client
                client.start()

    def reload(self) -> None:
        for client in self.clients.values():
            client.stop()
        self.clients.clear()
        self.loaded = False
        self.ensure_loaded()

    def tools(self) -> List[Dict[str, Any]]:
        self.ensure_loaded()
        out: List[Dict[str, Any]] = []
        for client in self.clients.values():
            for tool in client.tools:
                name = tool.get("name")
                if not name:
                    continue
                out.append({
                    "type": "function",
                    "function": {
                        "name": f"mcp__{client.name}__{name}",
                        "description": tool.get("description") or f"MCP tool {name} from {client.name}",
                        "parameters": tool.get("inputSchema") or {"type": "object", "properties": {}},
                    },
                })
        return out

    def find(self, name: str) -> Optional[MCPClient]:
        self.ensure_loaded()
        if name.startswith("mcp__"):
            parts = name.split("__", 2)
            if len(parts) == 3 and parts[1] in self.clients:
                return self.clients[parts[1]]
            return None
        # Native OpenCode tool names (browser / railway) are provided by MCP.
        for client in self.clients.values():
            for tool in client.tools:
                if tool.get("name") == name:
                    return client
        if name.startswith("playwright_browser_") and "playwright" in self.clients:
            return self.clients["playwright"]
        if name.startswith("railway-machine_") and "railway-machine" in self.clients:
            return self.clients["railway-machine"]
        return None

    def call(self, client: MCPClient, name: str, args: Dict[str, Any]) -> str:
        if name.startswith("mcp__"):
            name = name.split("__", 2)[2]
        return client.call_tool(name, args)

    def status(self) -> List[Dict[str, Any]]:
        self.ensure_loaded()
        return [c.status() for c in self.clients.values()]
