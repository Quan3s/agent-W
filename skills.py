"""Load Agent Skills from ./skills (SKILL.md with YAML-ish frontmatter)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List


FRONT = re.compile(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", re.S)


def _frontmatter(text: str) -> Dict[str, str]:
    meta: Dict[str, str] = {}
    for line in text.splitlines():
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        meta[key.strip().lower()] = value.strip().strip('"').strip("'")
    return meta


class SkillManager:
    def __init__(self, app_dir: str | Path):
        self.root = Path(app_dir).resolve() / "skills"
        self.root.mkdir(parents=True, exist_ok=True)
        self.skills: Dict[str, Dict[str, Any]] = {}
        self.reload()

    def reload(self) -> None:
        self.skills.clear()
        candidates: List[Path] = []
        candidates.extend(self.root.glob("*/SKILL.md"))
        candidates.extend(self.root.glob("*.md"))
        for path in candidates:
            try:
                raw = path.read_text(encoding="utf-8")
            except OSError:
                continue
            match = FRONT.match(raw)
            if match:
                meta = _frontmatter(match.group(1))
                body = match.group(2)
            else:
                meta = {}
                body = raw
            name = meta.get("name") or path.parent.name if path.name == "SKILL.md" else path.stem
            name = name or path.stem
            description = meta.get("description") or body.strip().splitlines()[0][:160] if body.strip() else ""
            self.skills[name] = {
                "id": name,
                "name": name,
                "description": description,
                "path": str(path),
                "content": body.strip(),
                "source": str(path.relative_to(self.root.parent)),
            }

    def list(self) -> List[Dict[str, Any]]:
        return [
            {k: v for k, v in skill.items() if k != "content"}
            for skill in self.skills.values()
        ]

    def get(self, name: str) -> Dict[str, Any] | None:
        skill = self.skills.get(name)
        if skill:
            return skill
        lowered = (name or "").lower()
        for key, value in self.skills.items():
            if key.lower() == lowered:
                return value
        return None

    def load(self, name: str) -> str:
        skill = self.get(name)
        if not skill:
            available = ", ".join(sorted(self.skills)) or "(none)"
            return f"Skill '{name}' not found. Available skills: {available}"
        return f"# Skill: {skill['name']}\n\n{skill['content']}"

    def index(self) -> str:
        if not self.skills:
            return ""
        lines = ["Available skills (use the `skill` tool to load full instructions):"]
        for skill in self.skills.values():
            lines.append(f"- {skill['name']}: {skill['description']}")
        return "\n".join(lines)
