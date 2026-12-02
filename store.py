"""Session persistence: plain JSON files under ./session.

No database, no ORM - this runs on Termux with the standard library only.
"""
from __future__ import annotations

import json
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional


SID_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")


def now() -> float:
    return time.time()


class SessionStore:
    def __init__(self, root: str | Path):
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------------ paths
    def _path(self, sid: str) -> Path:
        if not SID_RE.match(sid or ""):
            raise ValueError("invalid session id")
        return self.root / (sid + ".json")

    # ------------------------------------------------------------------- CRUD
    def create(self, title: str = "New chat", meta: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        sid = uuid.uuid4().hex[:16]
        ts = now()
        session = {
            "id": sid,
            "title": title,
            "created_at": ts,
            "updated_at": ts,
            "model": (meta or {}).get("model", ""),
            "base_url": (meta or {}).get("base_url", ""),
            "messages": [],
            "activity": [],
            "totals": {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0},
        }
        self.save(session)
        return session

    def save(self, session: Dict[str, Any]) -> None:
        session["updated_at"] = now()
        path = self._path(session["id"])
        tmp = path.with_suffix(".json.tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            json.dump(session, fh, ensure_ascii=False, indent=2)
        os.replace(tmp, path)

    def get(self, sid: str) -> Optional[Dict[str, Any]]:
        path = self._path(sid)
        if not path.is_file():
            return None
        try:
            with path.open("r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (ValueError, OSError):
            return None
        data.setdefault("messages", [])
        data.setdefault("activity", [])
        data.setdefault("totals", {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0})
        return data

    def delete(self, sid: str) -> bool:
        path = self._path(sid)
        if path.is_file():
            path.unlink()
            return True
        return False

    def list(self, limit: int = 200) -> List[Dict[str, Any]]:
        out: List[Dict[str, Any]] = []
        for path in self.root.glob("*.json"):
            try:
                with path.open("r", encoding="utf-8") as fh:
                    data = json.load(fh)
            except (ValueError, OSError):
                continue
            if not isinstance(data, dict) or "id" not in data:
                continue
            # Subagent sessions are persisted for task_id/sessionID resumes but
            # stay out of the main chat list.
            if data.get("subagent") or data.get("parent_id"):
                continue
            out.append({
                "id": data["id"],
                "title": data.get("title") or "New chat",
                "created_at": data.get("created_at", 0),
                "updated_at": data.get("updated_at", 0),
                "model": data.get("model", ""),
                "message_count": len(data.get("messages", [])),
            })
        out.sort(key=lambda x: x.get("updated_at", 0), reverse=True)
        return out[:limit]

    # --------------------------------------------------------------- messages
    def append(self, session: Dict[str, Any], message: Dict[str, Any]) -> Dict[str, Any]:
        message.setdefault("ts", now())
        session["messages"].append(message)
        if session.get("title") in (None, "", "New chat") and message.get("role") == "user":
            text = message.get("content") or ""
            if isinstance(text, list):
                text = " ".join(
                    str(p.get("text", "")) for p in text if isinstance(p, dict)
                )
            text = re.sub(r"\s+", " ", str(text)).strip()
            if text:
                session["title"] = text[:48] + ("…" if len(text) > 48 else "")
        self.save(session)
        return message

    def append_activity(self, session: Dict[str, Any], item: Dict[str, Any]) -> None:
        item.setdefault("ts", now())
        session.setdefault("activity", []).append(item)
        if len(session["activity"]) > 500:
            session["activity"] = session["activity"][-500:]

    def add_usage(self, session: Dict[str, Any], usage: Dict[str, int]) -> None:
        totals = session.setdefault("totals", {})
        for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
            totals[key] = int(totals.get(key, 0)) + int(usage.get(key, 0) or 0)

    # ------------------------------------------------------- OpenAI conversion
    def to_openai_messages(self, session: Dict[str, Any]) -> List[Dict[str, Any]]:
        """Turn stored transcript into OpenAI chat-completion messages."""
        out: List[Dict[str, Any]] = []
        for msg in session.get("messages", []):
            role = msg.get("role")
            if role == "user":
                parts: List[Dict[str, Any]] = []
                content = msg.get("content")
                if isinstance(content, list):
                    for part in content:
                        if isinstance(part, dict) and part.get("type") == "text":
                            parts.append({"type": "text", "text": part.get("text", "")})
                elif content:
                    parts.append({"type": "text", "text": str(content)})
                for att in msg.get("attachments", []):
                    image_url = att.get("data_url")
                    if isinstance(image_url, str) and image_url.startswith("data:image/"):
                        parts.append({
                            "type": "image_url",
                            "image_url": {
                                "url": image_url,
                                "detail": att.get("detail") or "auto",
                            },
                        })
                        continue
                    body = att.get("inline")
                    if body is None:
                        continue
                    name = att.get("name", "attachment")
                    parts.append({
                        "type": "text",
                        "text": f"\n\n--- file: {name} ---\n{body}\n--- end file: {name} ---\n",
                    })
                if len(parts) == 1 and parts[0].get("type") == "text":
                    out.append({"role": "user", "content": parts[0]["text"]})
                else:
                    out.append({"role": "user", "content": parts or ""})
            elif role == "assistant":
                item: Dict[str, Any] = {
                    "role": "assistant",
                    "content": msg.get("content") or "",
                }
                calls = msg.get("tool_calls") or []
                if calls:
                    item["tool_calls"] = []
                    for call in calls:
                        args = call.get("arguments")
                        if not isinstance(args, str):
                            args = json.dumps(args, ensure_ascii=False)
                        item["tool_calls"].append({
                            "id": call.get("id") or "call_" + uuid.uuid4().hex[:8],
                            "type": "function",
                            "function": {
                                "name": call.get("name", ""),
                                "arguments": args,
                            },
                        })
                out.append(item)
                for result in msg.get("tool_results", []):
                    out.append({
                        "role": "tool",
                        "tool_call_id": result.get("id") or "",
                        "content": str(result.get("content", "")),
                    })
            elif role == "system":
                out.append({"role": "system", "content": str(msg.get("content", ""))})
        return out
