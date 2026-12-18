"""Tool registry: one place that lists every tool, its JSON schema and who may use it.

kind:
  read   - reads state, never changes anything (Steward, Auditor)
  write  - changes the game (Operator only, after approval)
  meta   - skills / random picks / talking to the admin (Steward)
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Literal

ToolKind = Literal["read", "write", "meta"]


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict[str, Any]
    kind: ToolKind
    func: Callable[..., dict]
    retryable: bool = True  # transport errors may be retried (reads); writes are not retried blindly


@dataclass
class Registry:
    tools: dict[str, Tool] = field(default_factory=dict)

    def add(self, tool: Tool) -> None:
        self.tools[tool.name] = tool

    def for_agent(self, kinds: set[str], exclude: set[str] = frozenset()) -> list[Tool]:
        return [t for t in self.tools.values() if t.kind in kinds and t.name not in exclude]

    def get(self, name: str) -> Tool | None:
        return self.tools.get(name)


def obj(properties: dict[str, Any] | None = None, required: list[str] | None = None) -> dict[str, Any]:
    """Small helper for JSON-schema objects."""
    return {"type": "object", "properties": properties or {}, "required": required or []}
