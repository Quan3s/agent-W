"""OpenAI-compatible streaming client + tool-calling agent loop.

Supports:
  * custom OpenAI base URL / API key / model (set from the web UI)
  * real tool-call loops with the OpenCode tool schemas
  * reasoning streams (reasoning_content or <think>...</think> tags)
  * token usage accounting
  * skills, MCP tools and plugins through ToolRegistry
"""
from __future__ import annotations

import datetime
import json
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional


class AgentCancelled(Exception):
    """Raised when the user stops the agent while it is streaming or using tools."""


OPENERS = ["<think>", "<thinking>", "<reasoning>", "<scratchpad>"]
CLOSERS = ["</think>", "</thinking>", "</reasoning>", "</scratchpad>"]
CLOSE_FOR = dict(zip(OPENERS, CLOSERS))


def _partial_tail(text: str, tokens: List[str]) -> int:
    longest = 0
    for token in tokens:
        for n in range(1, len(token)):
            if text.endswith(token[:n]):
                longest = max(longest, n)
    return longest


class ThinkRouter:
    """Route streamed text into normal content vs. hidden reasoning."""

    def __init__(self) -> None:
        self.buffer = ""
        self.tag: Optional[str] = None

    def feed(self, delta: str) -> tuple[str, str]:
        if not delta:
            return "", ""
        self.buffer += delta
        content: List[str] = []
        reasoning: List[str] = []
        guard = 0
        while self.buffer and guard < 10000:
            guard += 1
            if self.tag is None:
                found = [(self.buffer.find(op), op) for op in OPENERS if self.buffer.find(op) >= 0]
                if found:
                    pos, opener = min(found)
                    if pos > 0:
                        content.append(self.buffer[:pos])
                        self.buffer = self.buffer[pos:]
                        continue
                    self.tag = opener
                    self.buffer = self.buffer[len(opener):]
                    continue
                hold = _partial_tail(self.buffer, OPENERS)
                if hold and len(self.buffer) == hold:
                    break
                if hold:
                    content.append(self.buffer[:-hold])
                    self.buffer = self.buffer[-hold:]
                    break
                content.append(self.buffer)
                self.buffer = ""
                break
            closer = CLOSE_FOR.get(self.tag, "</think>")
            pos = self.buffer.find(closer)
            if pos >= 0:
                reasoning.append(self.buffer[:pos])
                self.buffer = self.buffer[pos + len(closer):]
                self.tag = None
                continue
            hold = _partial_tail(self.buffer, [closer])
            if hold and len(self.buffer) == hold:
                break
            if hold:
                reasoning.append(self.buffer[:-hold])
                self.buffer = self.buffer[-hold:]
                break
            reasoning.append(self.buffer)
            self.buffer = ""
            break
        return "".join(content), "".join(reasoning)

    def flush(self) -> tuple[str, str]:
        rest = self.buffer
        self.buffer = ""
        if self.tag and rest:
            return "", rest
        return rest, ""


class Agent:
    def __init__(self, config: Dict[str, Any], store: Any, registry: Any):
        self.config = config
        self.store = store
        self.registry = registry
        self.app_dir = Path(__file__).resolve().parent

    # --------------------------------------------------------------- settings
    def _base_url(self) -> str:
        base = str(self.config.get("base_url") or "").strip().rstrip("/")
        if not base:
            raise RuntimeError("Chưa cấu hình OpenAI Base URL. Mở Settings và điền vào.")
        if base.endswith("/chat/completions"):
            base = base[:-len("/chat/completions")]
        if base.endswith("/v1"):
            return base
        return base + "/v1"

    def _headers(self) -> Dict[str, str]:
        headers = {
            "Content-Type": "application/json",
            "Accept": "text/event-stream, application/json",
            "User-Agent": "termux-agent/1.0",
        }
        key = str(self.config.get("api_key") or "").strip()
        if key:
            headers["Authorization"] = "Bearer " + key
        extra = self.config.get("headers") or {}
        if isinstance(extra, dict):
            headers.update({str(k): str(v) for k, v in extra.items()})
        return headers

    def system_prompt(self) -> str:
        path = self.app_dir / "assets" / "opencode_system_prompt.txt"
        prompt = path.read_text(encoding="utf-8")
        cwd = str(self.config.get("cwd") or self.registry.workspace)
        is_git = "true" if (Path(cwd) / ".git").exists() else "false"
        prompt = (prompt
                  .replace("{{MODEL_NAME}}", str(self.config.get("model_name") or "Assistant"))
                  .replace("{{MODEL_ID}}", str(self.config.get("model") or "custom"))
                  .replace("{{DATE}}", datetime.date.today().isoformat())
                  .replace("{{CWD}}", cwd)
                  .replace("{{IS_GIT}}", is_git))
        notes: List[str] = []
        skills_index = self.registry.skills.index()
        if skills_index:
            notes.append(skills_index)
        plugins = self.registry.plugins.list()
        if plugins:
            notes.append("Loaded plugins: " + ", ".join(
                p.get("name", "?") for p in plugins if not p.get("error")))
        notes.append(
            "This agent is the Python/Termux build. Tools are exposed directly as OpenAI "
            "function tools named e.g. shell, read, write, edit, glob, grep, webfetch, "
            "websearch, execute (Node.js Code Mode), skill, subagent, question. Browser and "
            "Railway tools are bridged through MCP servers when configured in ./mcp.json. "
            "When using Code Mode, call tools directly (tools.shell({...})) or via "
            "tools.opencode.shell({...}); both work."
        )
        extra = str(self.config.get("system_prompt_extra") or "").strip()
        if extra:
            notes.append(extra)
        if notes:
            prompt += "\n\n<system-reminder>\n" + "\n\n".join(notes) + "\n</system-reminder>\n"
        return prompt

    def build_messages(self, session: Dict[str, Any]) -> List[Dict[str, Any]]:
        messages: List[Dict[str, Any]] = [
            {"role": "system", "content": self.system_prompt()},
        ]
        stored = self.store.to_openai_messages(session)
        # Do not send a second system message from the transcript.
        messages.extend(m for m in stored if m.get("role") != "system")
        return messages

    # ------------------------------------------------------------ LLM streaming
    def _post(self, payload: Dict[str, Any], timeout: int = 300):
        url = self._base_url() + "/chat/completions"
        req = urllib.request.Request(
            url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers=self._headers(), method="POST",
        )
        return urllib.request.urlopen(req, timeout=timeout)

    @staticmethod
    def _legacy_messages(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Sanitise history from sessions saved by older builds.

        Old transcripts can contain assistant tool-call turns without matching
        tool replies, legacy attachment shapes or non-string content. Some
        OpenAI-compatible gateways reject those with HTTP 400. This keeps the
        conversation readable for the model without touching the saved JSON.
        """
        out: List[Dict[str, Any]] = []
        for msg in messages or []:
            role = msg.get("role")
            if role == "system":
                out.append({"role": "system", "content": str(msg.get("content") or "")})
            elif role == "tool":
                continue
            elif role == "user":
                content = msg.get("content")
                if isinstance(content, list):
                    parts: List[Dict[str, Any]] = []
                    for part in content:
                        if not isinstance(part, dict):
                            continue
                        if part.get("type") == "text":
                            parts.append({"type": "text", "text": str(part.get("text") or "")})
                        elif part.get("type") == "image_url" and part.get("image_url"):
                            parts.append(part)
                    content = parts or ""
                out.append({"role": "user", "content": content})
            elif role == "assistant":
                content = msg.get("content")
                if isinstance(content, list):
                    content = " ".join(
                        str(p.get("text") or "") for p in content if isinstance(p, dict)
                    )
                out.append({"role": "assistant", "content": str(content or "")})
        system = [m for m in out if m.get("role") == "system"]
        rest = [m for m in out if m.get("role") != "system"]
        return system + rest[-24:]

    def stream_once(self, messages: List[Dict[str, Any]], use_tools: bool = True,
                    cancel: Optional[threading.Event] = None) -> Dict[str, Any]:
        """One LLM round trip. Returns aggregated text/reasoning/tool_calls/usage."""
        model = str(self.config.get("model") or "").strip()
        if not model:
            raise RuntimeError("Chưa cấu hình Model name. Mở Settings và điền vào.")
        payload: Dict[str, Any] = {
            "model": model,
            "messages": messages,
            "stream": True,
        }
        temp = self.config.get("temperature")
        if temp not in (None, ""):
            try:
                payload["temperature"] = float(temp)
            except (TypeError, ValueError):
                pass
        max_tokens = self.config.get("max_tokens")
        if max_tokens not in (None, ""):
            try:
                payload["max_tokens"] = int(max_tokens)
                payload["max_completion_tokens"] = int(max_tokens)
            except (TypeError, ValueError):
                pass
        if use_tools:
            tools = self.registry.definitions()
            if tools:
                payload["tools"] = tools
                payload["tool_choice"] = "auto"
        if self.config.get("include_usage", True):
            payload["stream_options"] = {"include_usage": True}

        result: Dict[str, Any] = {
            "text": "", "reasoning": "", "tool_calls": [], "usage": {}, "finish_reason": None,
            "events": [], "legacy_repair": False,
        }

        # Retry HTTP 400 with progressively safer payloads. Old sessions saved by
        # earlier builds are the usual cause (tool-call turns without tool
        # replies, legacy attachment fields, unsupported streaming options).
        variants: List[Dict[str, Any]] = [payload]
        if "stream_options" in payload:
            trimmed = dict(payload)
            trimmed.pop("stream_options", None)
            variants.append(trimmed)
        if "max_completion_tokens" in payload:
            trimmed = dict(variants[-1])
            trimmed.pop("max_completion_tokens", None)
            variants.append(trimmed)
        legacy = dict(variants[-1])
        legacy["messages"] = self._legacy_messages(messages)
        variants.append(legacy)

        resp = None
        last_error = ""
        for index, attempt in enumerate(variants):
            if cancel is not None and cancel.is_set():
                raise AgentCancelled()
            try:
                resp = self._post(attempt)
                result["legacy_repair"] = index == len(variants) - 1
                break
            except urllib.error.HTTPError as exc:
                body = exc.read().decode("utf-8", "replace")
                last_error = self._http_error(exc)
                if exc.code != 400:
                    raise RuntimeError(last_error) from exc
            except urllib.error.URLError as exc:
                raise RuntimeError(f"Không kết nối được tới API: {exc.reason}") from exc
        if resp is None:
            raise RuntimeError(last_error or "API trả về HTTP 400")

        router = ThinkRouter()
        calls: Dict[int, Dict[str, Any]] = {}
        if cancel is not None:
            cancel.response = resp
        with resp:
            ctype = resp.headers.get("Content-Type", "")
            if "text/event-stream" not in ctype:
                raw = resp.read().decode("utf-8", "replace")
                payload_json = None
                try:
                    payload_json = json.loads(raw)
                except ValueError:
                    for line in raw.splitlines():
                        if line.startswith("data:"):
                            try:
                                payload_json = json.loads(line[5:].strip())
                            except ValueError:
                                continue
                if payload_json:
                    chunks = [payload_json]
                else:
                    raise RuntimeError("API trả về dữ liệu không phải SSE: " + raw[:500])
            else:
                chunks = self._iter_sse(resp, cancel=cancel)

            for chunk in chunks:
                if not isinstance(chunk, dict):
                    continue
                if chunk.get("usage"):
                    result["usage"] = chunk["usage"] or {}
                choices = chunk.get("choices") or []
                if not choices:
                    continue
                choice = choices[0] or {}
                if choice.get("finish_reason"):
                    result["finish_reason"] = choice["finish_reason"]
                delta = choice.get("delta") or choice.get("message") or {}
                if not isinstance(delta, dict):
                    continue
                explicit = delta.get("reasoning_content") or delta.get("reasoning")
                if explicit:
                    result["reasoning"] += str(explicit)
                    result["events"].append({"type": "reasoning", "delta": str(explicit)})
                content = delta.get("content")
                if content:
                    if isinstance(content, list):
                        content = "".join(
                            str(p.get("text", "")) for p in content
                            if isinstance(p, dict) and p.get("type") == "text"
                        )
                    content = str(content)
                    normal, thought = router.feed(content)
                    if normal:
                        result["text"] += normal
                        result["events"].append({"type": "token", "delta": normal})
                    if thought:
                        result["reasoning"] += thought
                        result["events"].append({"type": "reasoning", "delta": thought})
                for tc in delta.get("tool_calls") or []:
                    idx = int(tc.get("index") or 0)
                    entry = calls.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                    if tc.get("id"):
                        entry["id"] = tc["id"]
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        entry["name"] += str(fn["name"])
                    if fn.get("arguments"):
                        entry["arguments"] += str(fn["arguments"])

        tail_text, tail_thought = router.flush()
        if tail_text:
            result["text"] += tail_text
            result["events"].append({"type": "token", "delta": tail_text})
        if tail_thought:
            result["reasoning"] += tail_thought
            result["events"].append({"type": "reasoning", "delta": tail_thought})
        for idx in sorted(calls):
            entry = calls[idx]
            args = entry["arguments"]
            try:
                parsed = json.loads(args) if args else {}
            except ValueError:
                parsed = {}
            result["tool_calls"].append({
                "id": entry["id"] or f"call_{idx}_{int(time.time() * 1000)}",
                "name": entry["name"],
                "arguments": parsed,
            })
        return result

    @staticmethod
    def _iter_sse(resp, cancel: Optional[threading.Event] = None) -> Iterator[Dict[str, Any]]:
        data_lines: List[str] = []
        for raw in resp:
            if cancel is not None and cancel.is_set():
                raise AgentCancelled()
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if line == "":
                if data_lines:
                    payload = "\n".join(data_lines)
                    data_lines = []
                    if payload.strip() == "[DONE]":
                        return
                    try:
                        yield json.loads(payload)
                    except ValueError:
                        continue
                continue
            if line.startswith("data:"):
                data_lines.append(line[5:].lstrip())
            # ignore : comments, event:, id:, retry:
        if data_lines:
            payload = "\n".join(data_lines)
            if payload.strip() != "[DONE]":
                try:
                    yield json.loads(payload)
                except ValueError:
                    pass

    @staticmethod
    def _http_error(exc: urllib.error.HTTPError) -> str:
        body = exc.read().decode("utf-8", "replace")
        try:
            obj = json.loads(body)
            message = (obj.get("error") or {}).get("message") if isinstance(obj.get("error"), dict) else obj.get("error")
            if not message:
                message = obj.get("message") or body
        except ValueError:
            message = body
        return f"HTTP {exc.code}: {str(message)[:1500]}"

    # -------------------------------------------------------------- main loop
    @staticmethod
    def _cleanup_cancelled(session: Dict[str, Any]) -> None:
        """Keep a stopped session API-valid by removing unfinished tool calls."""
        for msg in reversed(session.get("messages") or []):
            if msg.get("role") == "assistant" and msg.get("tool_calls"):
                pending_ids = {c.get("id") for c in msg["tool_calls"] if c.get("status") == "pending"}
                if pending_ids:
                    msg["tool_calls"] = [c for c in msg["tool_calls"] if c.get("id") not in pending_ids]
                    msg["tool_results"] = [r for r in (msg.get("tool_results") or [])
                                           if r.get("id") not in pending_ids]
                break

    def run(self, session: Dict[str, Any], text: str,
            attachments: Optional[List[Dict[str, Any]]] = None,
            cancel: Optional[threading.Event] = None) -> Iterator[Dict[str, Any]]:
        attachments = attachments or []

        def stopped() -> bool:
            return cancel is not None and cancel.is_set()
        user_msg: Dict[str, Any] = {"role": "user", "content": text, "attachments": attachments}
        self.store.append(session, user_msg)
        session["model"] = str(self.config.get("model") or "")
        session["base_url"] = str(self.config.get("base_url") or "")
        self.store.append_activity(session, {"type": "user", "text": text[:240]})
        self.store.save(session)
        self.store.append_activity(session, {"type": "status", "text": "Đang kết nối tới model…"})
        yield {"type": "status", "text": "Đang kết nối tới model…"}

        # No hard cap on tool-call rounds: the agent keeps working until it
        # produces a final answer or the user stops it.
        iteration = 0
        final_message: Optional[Dict[str, Any]] = None
        used_iteration = 0
        last_usage: Dict[str, Any] = {}
        legacy_mode = bool(session.get("legacy_repair"))
        try:
            while True:
                if stopped():
                    raise AgentCancelled()
                used_iteration = iteration + 1
                iteration += 1
                messages = self.build_messages(session)
                if legacy_mode:
                    messages = self._legacy_messages(messages)
                status_text = "Đang suy nghĩ…" if iteration == 0 else f"Đang chạy tool (vòng {used_iteration})…"
                self.store.append_activity(session, {"type": "status", "text": status_text})
                yield {"type": "status", "text": status_text}
                turn = self.stream_once(messages, use_tools=True, cancel=cancel)
                if turn.get("usage"):
                    last_usage = turn["usage"]
                    self.store.add_usage(session, turn["usage"])
                    self.store.save(session)
                if turn.get("legacy_repair") and not legacy_mode:
                    legacy_mode = True
                    session["legacy_repair"] = True
                    self.store.append_activity(session, {
                        "type": "status", "text": "Đã chuyển phiên cũ sang định dạng tương thích",
                    })
                    yield {"type": "status", "text": "Đã chuyển phiên cũ sang định dạng tương thích"}
                    self.store.save(session)
                for event in turn["events"]:
                    if stopped():
                        raise AgentCancelled()
                    yield event
                if stopped():
                    raise AgentCancelled()
                calls = turn["tool_calls"]
                assistant: Dict[str, Any] = {
                    "role": "assistant",
                    "content": turn["text"],
                    "reasoning": turn["reasoning"],
                    "tool_calls": [],
                    "tool_results": [],
                }
                if calls:
                    for call in calls:
                        assistant["tool_calls"].append({
                            "id": call["id"],
                            "name": call["name"],
                            "arguments": call["arguments"],
                            "status": "pending",
                            "duration_ms": 0,
                            "result": "",
                        })
                    self.store.append(session, assistant)
                    for call, record in zip(calls, assistant["tool_calls"]):
                        if stopped():
                            raise AgentCancelled()
                        label = self._tool_label(call["name"], call["arguments"])
                        self.store.append_activity(session, {"type": "tool_start", "name": call["name"], "label": label})
                        yield {"type": "tool_start", "id": call["id"], "name": call["name"],
                               "label": label, "args": call["arguments"]}
                        started = time.time()
                        side_events: List[Dict[str, Any]] = []

                        def collect(kind: str, data: Dict[str, Any]) -> None:
                            side_events.append({"type": kind, **data})

                        # Subagents read the per-run cancel event from the emitter
                        # so stopping the parent also stops the child.
                        collect.cancel = cancel  # type: ignore[attr-defined]
                        collect.session = session  # type: ignore[attr-defined]

                        output = self.registry.execute(call["name"], call["arguments"], emit=collect)
                        duration = int((time.time() - started) * 1000)
                        for side in side_events:
                            summary = side.get("questions") or side.get("text") or side.get("message") or ""
                            if side.get("type") == "todos":
                                todos = side.get("todos") or []
                                summary = ", ".join(
                                    f"[{t.get('status', '?')}] {t.get('content', '')}"
                                    for t in todos[:8] if isinstance(t, dict)
                                )
                            self.store.append_activity(session, {
                                "type": side.get("type", "event"), "text": str(summary)[:300],
                            })
                            yield side
                        is_error = output.startswith("TOOL ERROR") or output.startswith("CODE MODE ERROR") or output.startswith("MCP ERROR")
                        record["status"] = "error" if is_error else "ok"
                        record["duration_ms"] = duration
                        record["result"] = output
                        assistant["tool_results"].append({"id": call["id"], "content": output})
                        self.store.append_activity(session, {
                            "type": "tool_end", "name": call["name"], "error": is_error,
                            "duration_ms": duration, "label": label,
                        })
                        self.store.save(session)
                        yield {"type": "tool_end", "id": call["id"], "name": call["name"],
                               "result": output, "error": is_error, "duration_ms": duration}
                    if stopped():
                        raise AgentCancelled()
                    continue
                if stopped():
                    raise AgentCancelled()
                self.store.append(session, assistant)
                final_message = assistant
                break
        except (AgentCancelled, OSError, ValueError) as exc:
            # Closing the LLM response to interrupt it can surface as a read
            # error; treat that as a normal user stop.
            if not stopped() and not isinstance(exc, AgentCancelled):
                raise
            self._cleanup_cancelled(session)
            self.store.append_activity(session, {"type": "status", "text": "Đã dừng bởi người dùng"})
            self.store.save(session)
            yield {"type": "status", "text": "Đã dừng"}
            return
        except Exception as exc:
            if stopped():
                self._cleanup_cancelled(session)
                self.store.save(session)
                yield {"type": "status", "text": "Đã dừng"}
                return
            message = f"Lỗi: {type(exc).__name__}: {exc}"
            self.store.append_activity(session, {"type": "error", "text": message})
            yield {"type": "error", "message": message}
            final_message = {"role": "assistant", "content": message, "reasoning": "",
                             "tool_calls": [], "tool_results": []}
            self.store.append(session, final_message)

        self.store.append_activity(session, {
            "type": "done", "iterations": used_iteration,
            "tokens": (session.get("totals") or {}).get("total_tokens", 0),
        })
        self.store.save(session)
        usage = last_usage
        totals = session.get("totals", {})
        yield {"type": "usage", "usage": usage, "totals": totals, "iterations": used_iteration}
        yield {"type": "done", "message": final_message or {}, "totals": totals}
        yield {"type": "status", "text": ""}

    @staticmethod
    def _tool_label(name: str, args: Any) -> str:
        if isinstance(args, dict):
            for key in ("command", "path", "pattern", "query", "url", "id", "url", "prompt"):
                if key in args and args[key]:
                    value = str(args[key]).replace("\n", " ")
                    return f"{name} · {value[:90]}"
        return name

    # --------------------------------------------------------------- subagent
    SUBAGENT_TYPES: Dict[str, Dict[str, Any]] = {
        "explore": {
            "prompt": (
                "You are an 'explore' subagent: a fast, read-only codebase explorer. "
                "Use glob/grep/read (and web tools when useful) to find files, symbols and "
                "call sites, then answer the task with concrete file paths and line "
                "references. Do not modify files, do not run shell commands and do not "
                "ask the user questions. Return one concise final report."
            ),
            "allowed": {"read", "glob", "grep", "webfetch", "websearch", "skill"},
        },
        "general": {
            "prompt": (
                "You are a 'general' subagent working in a fresh context. Complete the "
                "task autonomously with the available tools: read and edit files, run "
                "commands, and verify your work. Do not spawn more subagents and do not "
                "ask the user questions. When finished, return one final message that "
                "summarises what you did and what the parent agent needs to know."
            ),
            "exclude": {"subagent", "task", "question"},
        },
    }

    def run_subagent(self, description: str, prompt: str, model: Optional[str] = None,
                     agent_type: str = "general", emit: Any = None,
                     session_id: Optional[str] = None) -> str:
        text, _child_id = self._run_subagent(
            description=description, prompt=prompt, model=model,
            agent_type=agent_type, emit=emit, session_id=session_id,
        )
        return text

    def _run_subagent(self, description: str, prompt: str, model: Optional[str] = None,
                      agent_type: str = "general", emit: Any = None,
                      session_id: Optional[str] = None) -> tuple[str, str]:
        """Run a real child agent (tools enabled) in its own persisted session."""
        from tools import ToolRegistry  # local import avoids a startup cycle

        description = str(description or "subagent").strip() or "subagent"
        prompt = str(prompt or "").strip() or description
        requested = str(agent_type or "general").strip().lower()
        preset = self.SUBAGENT_TYPES.get(requested) or self.SUBAGENT_TYPES["general"]
        agent_kind = requested if requested in self.SUBAGENT_TYPES else "general"
        cancel = getattr(emit, "cancel", None)
        parent = getattr(emit, "session", None) or {}

        child: Optional[Dict[str, Any]] = None
        if session_id:
            try:
                child = self.store.get(str(session_id))
            except ValueError:
                child = None
            # Only a persisted subagent session can be resumed.
            if child and not child.get("subagent"):
                child = None
        if child:
            info = child.get("subagent") or {}
            stored_kind = str(info.get("type") or "")
            if stored_kind in self.SUBAGENT_TYPES:
                agent_kind = stored_kind
                preset = self.SUBAGENT_TYPES[stored_kind]
        else:
            child = self.store.create(
                title=f"[{agent_kind}] {description}"[:60],
                meta={"model": model or self.config.get("model"),
                      "base_url": self.config.get("base_url")},
            )
            child["subagent"] = {"type": agent_kind, "description": description}
            if parent.get("id"):
                child["parent_id"] = parent["id"]
            self.store.save(child)

        cfg = dict(self.config)
        if model:
            cfg["model"] = model
        extra = str(cfg.get("system_prompt_extra") or "").strip()
        cfg["system_prompt_extra"] = "\n\n".join(part for part in (
            extra,
            preset["prompt"],
            f"Subagent task: {description}",
        ) if part)

        child_registry = ToolRegistry(
            self.registry.app_dir, self.registry.workspace,
            self.registry.mcp, self.registry.skills, self.registry.plugins,
            cfg, agent=None,
            allowed_tools=preset.get("allowed"),
            exclude_tools=preset.get("exclude"),
        )
        child_agent = Agent(cfg, self.store, child_registry)
        child_registry.agent = child_agent
        child_id = str(child["id"])

        def child_emit(kind: str, data: Dict[str, Any]) -> None:
            if not emit:
                return
            payload = dict(data or {})
            if kind in ("tool_start", "tool_end"):
                payload["id"] = f"{child_id}:{payload.get('id') or ''}"
                label = payload.get("label") or payload.get("name") or ""
                payload["label"] = f"[{agent_kind}] {label}"
            elif kind == "status":
                payload["text"] = f"[{agent_kind}] {payload.get('text') or ''}".strip()
            emit(kind, payload)

        result_text = ""
        try:
            for event in child_agent.run(child, prompt, cancel=cancel):
                etype = event.get("type")
                if etype == "done":
                    message = event.get("message") or {}
                    if message.get("content"):
                        result_text = str(message["content"])
                elif etype in ("tool_start", "tool_end", "status", "todos", "question"):
                    child_emit(etype, event)
                elif etype == "error":
                    result_text = str(event.get("message") or "subagent failed")
        except Exception as exc:
            result_text = f"subagent failed: {type(exc).__name__}: {exc}"

        if not result_text.strip():
            for message in reversed(child.get("messages") or []):
                if message.get("role") == "assistant" and str(message.get("content") or "").strip():
                    result_text = str(message["content"])
                    break
        if not result_text.strip():
            result_text = "(subagent stopped)" if cancel is not None and cancel.is_set() else "(no output from subagent)"
        return result_text, child_id
