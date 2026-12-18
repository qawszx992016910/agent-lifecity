"""Skills = markdown files in skills/. Only name + description go into the system prompt;
the full text is loaded on demand with the load_skill tool (so the log shows which skill was used)."""
from __future__ import annotations

import re
from pathlib import Path

_FRONT = re.compile(r"^---\s*\n(.*?)\n---\s*\n", re.S)


def _parse(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    meta = {"name": path.stem, "description": ""}
    m = _FRONT.match(text)
    if m:
        for line in m.group(1).splitlines():
            if ":" in line:
                k, v = line.split(":", 1)
                meta[k.strip()] = v.strip()
        text = text[m.end():]
    meta["body"] = text
    return meta


class Skills:
    def __init__(self, folder: Path):
        self.folder = folder

    def index(self) -> list[dict]:
        return [{"name": s["name"], "description": s["description"]}
                for s in (_parse(p) for p in sorted(self.folder.glob("*.md")))]

    def load(self, name: str) -> dict:
        path = self.folder / f"{name}.md"
        if not path.exists() or path.parent != self.folder:
            return {"ok": False, "error": "skill_not_found", "detail": name,
                    "available": [s["name"] for s in self.index()]}
        return {"ok": True, "data": {"name": name, "content": _parse(path)["body"]}}
