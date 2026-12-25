"""Parse pasted agent transcripts (JSON, JSONL or plain text) into chat turns. Pure."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Literal

Format = Literal["auto", "json", "jsonl", "text"]
_LIST_KEYS = ("turns", "events", "steps", "trajectory", "interactions", "messages")
_USER_PREFIXES = ("user:", "human:", "prompt:", "u:")
_AGENT_PREFIXES = ("agent:", "assistant:", "ai:", "model:", "a:", "system:")
_TEXT_FIELDS = ("text", "content", "message", "prompt", "response", "output")
MAX_TURNS = 2000


@dataclass(frozen=True, slots=True)
class Turn:
    role: str    # "user" | "assistant"
    text: str


def _role(raw: Any) -> str:
    value = str(raw or "").lower()
    if value in ("user", "human", "user_input", "user_explicit", "user_prompt", "prompt"):
        return "user"
    return "assistant"


def _text(item: Any) -> str:
    if isinstance(item, str):
        return item
    if not isinstance(item, dict):
        return str(item)
    for name in _TEXT_FIELDS:
        value = item.get(name)
        if isinstance(value, str) and value.strip():
            return value
        if isinstance(value, list):  # e.g. [{"type": "text", "text": "..."}]
            parts = [p.get("text", "") if isinstance(p, dict) else str(p) for p in value]
            if any(parts):
                return "\n".join(x for x in parts if x)
    return ""


def _from_items(items: list[Any]) -> list[Turn]:
    turns = []
    for item in items:
        text = _text(item).strip()
        if not text:
            continue
        role = _role(item.get("role") or item.get("type") or item.get("source") or item.get("event_type")) \
            if isinstance(item, dict) else "user"
        turns.append(Turn(role, text))
    return turns


def _json_items(content: str) -> list[Any] | None:
    """Turns from one JSON document (a list, or an object holding a list), or None if not JSON."""
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return None
    if isinstance(parsed, dict):
        return next((parsed[k] for k in _LIST_KEYS if isinstance(parsed.get(k), list)), [parsed])
    return parsed if isinstance(parsed, list) else [parsed]


def _jsonl_items(content: str) -> list[Any] | None:
    try:
        return [json.loads(ln) for ln in content.splitlines() if ln.strip()]
    except json.JSONDecodeError:
        return None


def _text_turns(content: str) -> list[Turn]:
    """`user:` / `assistant:` prefixed lines; unprefixed lines continue the previous turn."""
    turns: list[Turn] = []
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        low = line.lower()
        if low.startswith(_USER_PREFIXES):
            turns.append(Turn("user", line.split(":", 1)[1].strip()))
        elif low.startswith(_AGENT_PREFIXES):
            turns.append(Turn("assistant", line.split(":", 1)[1].strip()))
        elif turns:
            turns[-1] = Turn(turns[-1].role, f"{turns[-1].text}\n{line}")
        else:
            turns.append(Turn("user", line))
    return [t for t in turns if t.text]


def parse(content: str, fmt: Format = "auto") -> tuple[list[Turn], str]:
    """Return (turns, detected format). `auto` tries JSON, then JSONL, then plain text.
    Raises ValueError for empty content or content that is not the explicitly requested format."""
    content = (content or "").strip()
    if not content:
        raise ValueError("transcript is empty")
    for name, reader in (("json", _json_items), ("jsonl", _jsonl_items)):
        if fmt not in ("auto", name):
            continue
        items = reader(content)
        if items is not None:
            return _from_items(items)[:MAX_TURNS], name
        if fmt == name:
            raise ValueError(f"content is not valid {name.upper()}")
    return _text_turns(content)[:MAX_TURNS], "text"
