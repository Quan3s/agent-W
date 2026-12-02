"""The complete OpenCode toolset, implemented in Python (stdlib only).

The schemas are copied verbatim from OpenCode v2.3.0 so any OpenAI-compatible
model that supports tool calls can use them. Browser / Railway tools are
bridged to MCP servers when available. Code Mode `execute` runs real JavaScript
through Node.js and exposes the same tools to the script.
"""
from __future__ import annotations

import fnmatch
import glob as globmod
import html
import json
import os
import re
import select
import shutil
import subprocess
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional


MAX_OUTPUT = 60_000
TRANS = str.maketrans({
    "\u2018": "'", "\u2019": "'", "\u201a": "'", "\u201b": "'",
    "\u201c": '"', "\u201d": '"', "\u201e": '"', "\u201f": '"',
    "\u2010": "-", "\u2011": "-", "\u2012": "-", "\u2013": "-",
    "\u2014": "-", "\u2015": "-", "\u2212": "-",
})


def clip(text: str, limit: int = MAX_OUTPUT) -> str:
    text = str(text)
    if len(text) <= limit:
        return text
    return text[:limit] + f"\n\n... [truncated, {len(text) - limit} chars omitted]"


class ToolRegistry:
    def __init__(self, app_dir: str | Path, workspace: str | Path,
                 mcp: Any, skills: Any, plugins: Any,
                 config: Dict[str, Any], emit: Optional[Callable] = None,
                 agent: Any = None, allowed_tools: Optional[set] = None,
                 exclude_tools: Optional[set] = None):
        self.app_dir = Path(app_dir).resolve()
        self.workspace = str(Path(workspace).resolve() if workspace else self.app_dir)
        self.mcp = mcp
        self.skills = skills
        self.plugins = plugins
        self.config = config
        self.emit = emit or (lambda *_a, **_k: None)
        self.agent = agent
        # Restrict the toolset for subagents (`explore` is read-only).
        self.allowed_tools = set(allowed_tools) if allowed_tools is not None else None
        self.exclude_tools = set(exclude_tools or ())
        # Shared todo state used by the official OpenCode `todowrite` tool.
        self.todos: List[Dict[str, Any]] = []
        path = self.app_dir / "assets" / "opencode_tools.json"
        self.schemas: List[Dict[str, Any]] = json.loads(path.read_text(encoding="utf-8"))
        self.native = {
            name: getattr(self, "tool_" + name.replace("-", "_"))
            for name in self._schema_names()
            if hasattr(self, "tool_" + name.replace("-", "_"))
        }

    def _schema_names(self) -> List[str]:
        return [t.get("function", {}).get("name", "") for t in self.schemas]

    def tool_allowed(self, name: str) -> bool:
        if name in self.exclude_tools:
            return False
        if self.allowed_tools is not None and name not in self.allowed_tools:
            return False
        return True

    # ------------------------------------------------------------------ tools
    def definitions(self) -> List[Dict[str, Any]]:
        tools: List[Dict[str, Any]] = []
        seen = set()
        for schema in self.schemas:
            name = schema.get("function", {}).get("name")
            if name and name not in seen and self.tool_allowed(name):
                tools.append(schema)
                seen.add(name)
        try:
            for schema in self.mcp.tools():
                name = schema.get("function", {}).get("name")
                if name and name not in seen and self.tool_allowed(name):
                    tools.append(schema)
                    seen.add(name)
        except Exception:
            pass
        for schema in self.plugins.tools:
            name = schema.get("function", {}).get("name")
            if name and name not in seen and self.tool_allowed(name):
                tools.append(schema)
                seen.add(name)
        return tools

    def execute(self, name: str, args: Dict[str, Any], emit: Optional[Callable] = None) -> str:
        args = args or {}
        emitter = emit or self.emit
        if not self.tool_allowed(name):
            return (f"Tool '{name}' is not available to this subagent. "
                    f"Use one of its allowed tools or report that it cannot do this.")
        try:
            if name in self.native:
                result = self.native[name](args, emitter)
            elif self.plugins.has(name):
                result = self.plugins.call(name, args)
            elif name.startswith("mcp__") or name.startswith("playwright_browser_") or name.startswith("railway-machine_"):
                client = self.mcp.find(name)
                if not client:
                    kind = "browser" if name.startswith("playwright_") else ("Railway" if name.startswith("railway-") else "MCP")
                    result = (f"{kind} tool '{name}' is unavailable: no MCP server provides it. "
                              f"Add one to ./mcp.json (see README).")
                else:
                    result = self.mcp.call(client, name, args)
            else:
                result = f"Unknown tool: {name}"
        except Exception as exc:
            result = f"TOOL ERROR in {name}: {type(exc).__name__}: {exc}"
        return clip(result)

    # ------------------------------------------------------------- path utils
    def _resolve(self, path: str) -> Path:
        p = Path(os.path.expanduser(os.path.expandvars(str(path or "."))))
        if not p.is_absolute():
            p = Path(self.workspace) / p
        return p

    # ------------------------------------------------------------------ shell
    def tool_shell(self, args: Dict[str, Any], emit: Callable) -> str:
        command = str(args.get("command") or "")
        workdir = args.get("workdir") or self.workspace
        timeout = min(int(args.get("timeout") or 120), 600)
        cwd = str(self._resolve(workdir))
        Path(cwd).mkdir(parents=True, exist_ok=True)
        if args.get("background"):
            marker = tempfile.mktemp(prefix="bg-", suffix=".log", dir=cwd)
            with open(marker, "w", encoding="utf-8") as fh:
                fh.write("")
            if shutil.which("setsid"):
                proc = subprocess.Popen(["setsid", "sh", "-c", f"({command}) >'{marker}' 2>&1"],
                                        cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            else:
                proc = subprocess.Popen(["sh", "-c", f"({command}) >'{marker}' 2>&1"],
                                        cwd=cwd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return f"Started background process pid={proc.pid}; output: {marker}"
        try:
            proc = subprocess.run(["sh", "-c", command], cwd=cwd, capture_output=True,
                                  timeout=timeout, text=True, errors="replace")
        except subprocess.TimeoutExpired:
            return f"Command timed out after {timeout}s: {command}"
        out = (proc.stdout or "") + (proc.stderr or "")
        return clip(f"{out}\n[exit code: {proc.returncode}]", MAX_OUTPUT)

    def tool_bash(self, args: Dict[str, Any], emit: Callable) -> str:
        """OpenCode 1.x alias of `shell`. Its timeout is expressed in ms."""
        forwarded = dict(args or {})
        timeout = forwarded.get("timeout")
        if timeout not in (None, ""):
            try:
                forwarded["timeout"] = max(1, int(float(timeout) / 1000))
            except (TypeError, ValueError):
                forwarded.pop("timeout", None)
        return self.tool_shell(forwarded, emit)

    # ------------------------------------------------------------------- read
    def tool_read(self, args: Dict[str, Any], emit: Callable) -> str:
        path = self._resolve(args.get("path", ""))
        if not path.is_file():
            return f"File not found: {path}"
        try:
            raw = path.read_bytes()
        except OSError as exc:
            return f"Failed to read {path}: {exc}"
        if b"\x00" in raw[:4096]:
            return f"Binary file: {path} ({len(raw)} bytes)"
        text = raw.decode("utf-8", "replace")
        lines = text.splitlines()
        offset = max(0, int(args.get("offset") or 0))
        limit = max(1, int(args.get("limit") or 2000))
        chunk = lines[offset:offset + limit]
        numbered = "\n".join(f"{i + offset + 1:>6}\t{line}" for i, line in enumerate(chunk))
        suffix = "" if offset + limit >= len(lines) else f"\n... [{len(lines) - offset - limit} more lines]"
        return numbered + suffix

    # ------------------------------------------------------------------ write
    def tool_write(self, args: Dict[str, Any], emit: Callable) -> str:
        path = self._resolve(args.get("path", ""))
        path.parent.mkdir(parents=True, exist_ok=True)
        content = str(args.get("content") or "")
        path.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} chars to {path}"

    # ------------------------------------------------------------------- edit
    def _norm_with_map(self, text: str, level: int):
        out: List[str] = []
        mapping: List[int] = []
        i = 0
        while i < len(text):
            j = text.find("\n", i)
            if j < 0:
                j = len(text)
            line = text[i:j]
            if level >= 2:
                line = line.rstrip(" \t")
            for k, ch in enumerate(line):
                out.append(TRANS.get(ch, ch) if level >= 1 else ch)
                mapping.append(i + k)
            if j < len(text):
                out.append("\n")
                mapping.append(j)
            i = j + 1
        mapping.append(len(text))
        return "".join(out), mapping

    def tool_edit(self, args: Dict[str, Any], emit: Callable) -> str:
        path = self._resolve(args.get("path", ""))
        old = str(args.get("oldString") or "")
        new = str(args.get("newString") or "")
        if not old:
            return "oldString must not be empty"
        if not path.is_file():
            return f"File not found: {path}"
        text = path.read_text(encoding="utf-8")
        replace_all = bool(args.get("replaceAll"))
        for level in (0, 1, 2):
            norm_text, mapping = self._norm_with_map(text, level)
            norm_old, _ = self._norm_with_map(old, level)
            count = norm_text.count(norm_old)
            if count == 0:
                continue
            if count > 1 and not replace_all:
                return f"Found {count} matches, but replaceAll is false. Add more context."
            pieces: List[str] = []
            cursor = 0
            start = 0
            while True:
                pos = norm_text.find(norm_old, start)
                if pos < 0:
                    break
                a = mapping[pos]
                b = mapping[pos + len(norm_old)]
                pieces.append(text[cursor:a])
                pieces.append(new)
                cursor = b
                start = pos + len(norm_old)
                if not replace_all:
                    break
            pieces.append(text[cursor:])
            path.write_text("".join(pieces), encoding="utf-8")
            return f"Edited {path} ({count} replacement{'s' if count > 1 else ''})"
        return "oldString was not found in the file"

    # ------------------------------------------------------------------ patch
    def tool_patch(self, args: Dict[str, Any], emit: Callable) -> str:
        """Apply the official OpenCode patch envelope (Add/Update/Move/Delete)."""
        text = str(args.get("patchText") or "").replace("\r\n", "\n")
        lines = text.split("\n")
        if lines and lines[0].strip().startswith("```"):
            lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
        try:
            begin = next(i for i, l in enumerate(lines) if l.strip() == "*** Begin Patch")
            end = next(i for i, l in enumerate(lines)
                       if l.strip() == "*** End Patch" and i > begin)
        except StopIteration:
            return "Invalid patch: missing '*** Begin Patch' / '*** End Patch' markers"
        body = lines[begin + 1:end]
        changed: List[str] = []
        i = 0
        while i < len(body):
            head = body[i].strip()
            if not head:
                i += 1
                continue
            if head.startswith("*** Add File:"):
                rel = head.split(":", 1)[1].strip()
                i += 1
                content: List[str] = []
                while i < len(body) and not body[i].strip().startswith("***"):
                    line = body[i]
                    content.append(line[1:] if line.startswith("+") else "")
                    i += 1
                path = self._resolve(rel)
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("\n".join(content) + ("\n" if content else ""), encoding="utf-8")
                changed.append("added " + rel)
                continue
            if head.startswith("*** Delete File:"):
                rel = head.split(":", 1)[1].strip()
                path = self._resolve(rel)
                if path.is_file():
                    path.unlink()
                    changed.append("deleted " + rel)
                else:
                    changed.append("skip delete (missing) " + rel)
                i += 1
                continue
            if head.startswith("*** Update File:"):
                rel = head.split(":", 1)[1].strip()
                i += 1
                move_to = None
                if i < len(body) and body[i].strip().startswith("*** Move to:"):
                    move_to = body[i].strip().split(":", 1)[1].strip()
                    i += 1
                path = self._resolve(rel)
                if not path.is_file():
                    return f"File not found: {path}"
                file_lines = path.read_text(encoding="utf-8").split("\n")
                hunks: List[tuple[str, List[str]]] = []
                while i < len(body) and not body[i].strip().startswith("***"):
                    if body[i].startswith("@@"):
                        context = body[i][2:].strip()
                        ops: List[str] = []
                        i += 1
                        while (i < len(body) and not body[i].strip().startswith("***")
                               and not body[i].startswith("@@")):
                            ops.append(body[i])
                            i += 1
                        hunks.append((context, ops))
                    else:
                        i += 1
                search_from = 0
                for context, ops in hunks:
                    idx = -1
                    if context:
                        for j in range(search_from, len(file_lines)):
                            if file_lines[j].strip() == context or context in file_lines[j]:
                                idx = j
                                break
                    if idx < 0:
                        removed = [op[1:] for op in ops if op.startswith("-")]
                        if removed:
                            for j in range(search_from, len(file_lines)):
                                if file_lines[j:j + len(removed)] == removed:
                                    idx = j
                                    break
                    if idx < 0:
                        return f"Patch context not found in {rel}: {context!r}"
                    cursor = idx + 1 if context else idx
                    for op in ops:
                        if op.startswith("-"):
                            if cursor < len(file_lines):
                                file_lines.pop(cursor)
                        elif op.startswith("+"):
                            file_lines.insert(cursor, op[1:])
                            cursor += 1
                        else:
                            cursor += 1
                    search_from = max(0, cursor - 1)
                path.write_text("\n".join(file_lines), encoding="utf-8")
                if move_to:
                    dest = self._resolve(move_to)
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    path.replace(dest)
                    changed.append(f"updated {rel} -> {move_to}")
                else:
                    changed.append("updated " + rel)
                continue
            return f"Invalid patch header: {head}"
        return "Patch applied: " + "; ".join(changed) if changed else "Patch applied (no changes)"

    # ------------------------------------------------------------------- glob
    def tool_glob(self, args: Dict[str, Any], emit: Callable) -> str:
        pattern = str(args.get("pattern") or "")
        base = self._resolve(args.get("path") or ".")
        limit = int(args.get("limit") or 100)
        matches = globmod.glob(str(base / pattern), recursive=True)
        if not args.get("hidden"):
            matches = [m for m in matches if not any(
                part.startswith(".") and part not in (".", "..")
                for part in Path(m).relative_to(base).parts if part
            )] if base.is_dir() else matches
        matches = sorted(matches)[:limit]
        return "\n".join(matches) if matches else "No files matched"

    # ------------------------------------------------------------------- grep
    def tool_grep(self, args: Dict[str, Any], emit: Callable) -> str:
        pattern = str(args.get("pattern") or "")
        base = self._resolve(args.get("path") or ".")
        include = str(args.get("include") or "")
        limit = int(args.get("limit") or 100)
        flags = ["--line-number", "--no-heading", "--color", "never"]
        if not args.get("caseSensitive", True):
            flags.append("-i")
        if args.get("literal"):
            flags.append("-F")
        if include:
            flags += ["-g", include]
        rg = shutil.which("rg")
        if rg:
            proc = subprocess.run([rg] + flags + [pattern, str(base)], capture_output=True,
                                  text=True, timeout=30, errors="replace")
            lines = (proc.stdout or "").splitlines()[:limit]
            return "\n".join(lines) if lines else "No matches found"
        regex = re.compile(pattern if args.get("caseSensitive", True) else pattern,
                           0 if args.get("caseSensitive", True) else re.I)
        found: List[str] = []
        if base.is_file():
            files = [base]
        elif base.is_dir():
            files = [p for p in base.rglob("*") if p.is_file()]
        else:
            return f"Path not found: {base}"
        for path in files:
            if include and not fnmatch.fnmatch(path.name, include) and not fnmatch.fnmatch(str(path), include):
                continue
            try:
                raw = path.read_bytes()
                if b"\x00" in raw[:2048]:
                    continue
                for i, line in enumerate(raw.decode("utf-8", "replace").splitlines(), 1):
                    if (args.get("literal") and pattern in line) or (not args.get("literal") and regex.search(line)):
                        found.append(f"{path}:{i}:{line}")
                        if len(found) >= limit:
                            break
            except OSError:
                continue
            if len(found) >= limit:
                break
        return "\n".join(found) if found else "No matches found"

    # --------------------------------------------------------------- webfetch
    def tool_webfetch(self, args: Dict[str, Any], emit: Callable) -> str:
        url = str(args.get("url") or "")
        timeout = min(float(args.get("timeout") or 20), 60)
        fmt = str(args.get("format") or "text")
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; TermuxAgent/1.0)"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read(4_000_000).decode("utf-8", "replace")
        except Exception as exc:
            return f"webfetch failed: {exc}"
        if fmt == "html":
            return clip(raw)
        raw = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw)
        raw = re.sub(r"(?is)<br\s*/?>|</(p|div|li|h[1-6]|tr)>", "\n", raw)
        text = re.sub(r"(?s)<[^>]+>", " ", raw)
        text = html.unescape(text)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n\s*\n+", "\n", text).strip()
        return clip(text, 30_000)

    def tool_websearch(self, args: Dict[str, Any], emit: Callable) -> str:
        query = str(args.get("query") or "")
        url = "https://html.duckduckgo.com/html/?q=" + urllib.parse.quote(query)
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36"})
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                page = resp.read(2_000_000).decode("utf-8", "replace")
        except Exception as exc:
            return f"websearch failed: {exc}"
        blocks = re.findall(r'(?is)<div class="result results_links.*?</div>\s*</div>\s*</div>', page)
        out: List[str] = []
        for block in blocks[:8]:
            link = re.search(r'(?is)class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', block)
            snippet = re.search(r'(?is)class="result__snippet"[^>]*>(.*?)</a>', block)
            if not link:
                continue
            href = html.unescape(link.group(1))
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
            if "uddg" in qs:
                href = qs["uddg"][0]
            title = re.sub(r"<[^>]+>", "", link.group(2)).strip()
            text = re.sub(r"<[^>]+>", "", snippet.group(1)).strip() if snippet else ""
            out.append(f"- {title}\n  {href}\n  {html.unescape(text)}")
        if not out:
            titles = re.findall(r'(?is)class="result__a"[^>]*href="([^"]+)"[^>]*>(.*?)</a>', page)[:8]
            for href, title in titles:
                out.append(f"- {re.sub(r'<[^>]+>', '', title).strip()} — {html.unescape(href)}")
        return "\n".join(out) if out else f"No results for: {query}"

    # ------------------------------------------------------------------ skill
    def tool_skill(self, args: Dict[str, Any], emit: Callable) -> str:
        self.skills.reload()
        return self.skills.load(str(args.get("id") or ""))

    # --------------------------------------------------------------- question
    def tool_question(self, args: Dict[str, Any], emit: Callable) -> str:
        questions = args.get("questions") or []
        emit("question", {"questions": questions})
        return ("The question was rendered in the chat UI. Wait for the user's reply; "
                "do not fabricate an answer. You may finish your turn now.")

    # --------------------------------------------------------------- subagent
    def tool_subagent(self, args: Dict[str, Any], emit: Callable) -> str:
        if not self.agent:
            return "Subagent unavailable: agent context is not initialised."
        text, child_id = self.agent._run_subagent(
            description=str(args.get("description") or "subagent"),
            prompt=str(args.get("prompt") or ""),
            model=str(args.get("model") or "") or None,
            agent_type=str(args.get("agent") or "general"),
            emit=emit,
            session_id=str(args.get("sessionID") or "") or None,
        )
        return f"{text}\n\n[subagent session: {child_id}]"

    def tool_task(self, args: Dict[str, Any], emit: Callable) -> str:
        """OpenCode 1.x alias of `subagent` (supports subagent_type / task_id)."""
        if not self.agent:
            return "Subagent unavailable: agent context is not initialised."
        text, child_id = self.agent._run_subagent(
            description=str(args.get("description") or "task"),
            prompt=str(args.get("prompt") or ""),
            model=str(args.get("model") or "") or None,
            agent_type=str(args.get("subagent_type") or "general"),
            emit=emit,
            session_id=str(args.get("task_id") or "") or None,
        )
        return f"{text}\n\n[task_id: {child_id}]"

    # -------------------------------------------------------------- todo list
    def tool_todowrite(self, args: Dict[str, Any], emit: Callable) -> str:
        """Create/update the shared todo list for the current session."""
        todos = args.get("todos")
        if not isinstance(todos, list):
            return "todos must be an array"
        clean: List[Dict[str, Any]] = []
        for item in todos:
            if not isinstance(item, dict):
                continue
            content = str(item.get("content") or "").strip()
            if not content:
                continue
            clean.append({
                "content": content,
                "status": str(item.get("status") or "pending"),
                "priority": str(item.get("priority") or "medium"),
            })
        self.todos = clean
        emit("todos", {"todos": clean})
        lines = [f"- [{t['status']}] {t['content']} ({t['priority']})" for t in clean]
        return "Todo list updated:\n" + ("\n".join(lines) if lines else "(empty)")

    # --------------------------------------------------------- image generate
    def tool_experimental_image_generate(self, args: Dict[str, Any], emit: Callable) -> str:
        return ("Image generation is not configured in this local agent. "
                "Provide an image-generation MCP server in ./mcp.json to enable it.")

    # ------------------------------------------------------------ code mode
    def tool_execute(self, args: Dict[str, Any], emit: Callable) -> str:
        code = str(args.get("code") or args.get("function") or "")
        node = shutil.which("node")
        if not node:
            return ("Code Mode needs Node.js. Install it on Termux with: pkg install nodejs\n"
                    "Meanwhile, call the native tools directly (shell, read, write, edit, ...).")
        script = self.app_dir / "assets" / "code_mode.js"
        if not script.is_file():
            return "Code Mode runtime missing: assets/code_mode.js"
        with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as fh:
            fh.write(code)
            code_path = fh.name
        started = time.time()
        proc = subprocess.Popen(
            [node, str(script), code_path], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, text=True, bufsize=1,
        )
        result_text = ""
        error_text = ""
        try:
            while True:
                remaining = 180 - (time.time() - started)
                if remaining <= 0:
                    raise TimeoutError("Code Mode exceeded 180s")
                ready, _, _ = select.select([proc.stdout], [], [], remaining)
                if not ready:
                    raise TimeoutError("Code Mode timed out")
                line = proc.stdout.readline()
                if not line:
                    break
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                kind = msg.get("type")
                if kind == "tool_call":
                    tool_name = str(msg.get("tool") or "")
                    tool_args = msg.get("args") or {}
                    if tool_name in ("execute", "mcp__execute"):
                        payload = {"type": "tool_result", "id": msg.get("id"),
                                   "ok": False, "error": "recursive execute() is blocked"}
                    else:
                        payload = {"type": "tool_result", "id": msg.get("id"),
                                   "ok": True, "result": self.execute(tool_name, tool_args, emit=emit)}
                    proc.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
                    proc.stdin.flush()
                elif kind == "done":
                    if msg.get("ok"):
                        parts = []
                        if msg.get("logs"):
                            parts.append("console:\n" + "\n".join(msg["logs"]))
                        value = msg.get("result")
                        parts.append(json.dumps(value, ensure_ascii=False, indent=2) if value is not None else "(no return value)")
                        result_text = "\n".join(parts)
                    else:
                        error_text = str(msg.get("error") or "Code Mode failed")
                    break
        except Exception as exc:
            error_text = f"{type(exc).__name__}: {exc}"
        finally:
            try:
                proc.kill()
            except Exception:
                pass
            try:
                os.unlink(code_path)
            except OSError:
                pass
        if error_text:
            return f"CODE MODE ERROR:\n{clip(error_text, 8000)}"
        return clip(result_text or "(no output)", MAX_OUTPUT)
