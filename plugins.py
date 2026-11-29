"""Tiny plugin loader: drop a .py file in ./plugins.

A plugin may export:
    TOOLS    - list of OpenAI function tool schemas
    HANDLERS - dict name -> callable(args, ctx) -> str
    register(ctx) - optional hook run once at load time
"""
from __future__ import annotations

import importlib.util
import sys
import traceback
from pathlib import Path
from typing import Any, Callable, Dict, List


class PluginManager:
    def __init__(self, app_dir: str | Path, context: Dict[str, Any] | None = None):
        self.root = Path(app_dir).resolve() / "plugins"
        self.root.mkdir(parents=True, exist_ok=True)
        self.context = context or {}
        self.plugins: Dict[str, Dict[str, Any]] = {}
        self.tools: List[Dict[str, Any]] = []
        self.handlers: Dict[str, Callable[..., Any]] = {}
        self.reload()

    def reload(self) -> None:
        self.plugins.clear()
        self.tools = []
        self.handlers = {}
        for path in sorted(self.root.glob("*.py")):
            try:
                spec = importlib.util.spec_from_file_location("agent_plugin_" + path.stem, path)
                if not spec or not spec.loader:
                    continue
                module = importlib.util.module_from_spec(spec)
                sys.modules[spec.name] = module
                spec.loader.exec_module(module)
                register = getattr(module, "register", None)
                if callable(register):
                    register(dict(self.context))
                tools = list(getattr(module, "TOOLS", []) or [])
                handlers = dict(getattr(module, "HANDLERS", {}) or {})
                self.plugins[path.stem] = {
                    "name": getattr(module, "NAME", path.stem),
                    "description": getattr(module, "DESCRIPTION", ""),
                    "path": str(path),
                    "tools": [t.get("function", {}).get("name") for t in tools],
                    "error": None,
                }
                self.tools.extend(tools)
                self.handlers.update(handlers)
            except Exception as exc:
                self.plugins[path.stem] = {
                    "name": path.stem,
                    "description": "",
                    "path": str(path),
                    "tools": [],
                    "error": f"{type(exc).__name__}: {exc}\n{traceback.format_exc(limit=3)}",
                }

    def list(self) -> List[Dict[str, Any]]:
        return list(self.plugins.values())

    def has(self, name: str) -> bool:
        return name in self.handlers

    def call(self, name: str, args: Dict[str, Any]) -> str:
        handler = self.handlers[name]
        result = handler(args, dict(self.context))
        return str(result)
