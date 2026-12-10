"""Resilient JSON extraction and Pydantic validation for LLM structured outputs."""

from __future__ import annotations

import json
import re
from typing import Any, TypeVar

from pydantic import BaseModel

T = TypeVar("T", bound=BaseModel)

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)
_TRAILING_COMMA_RE = re.compile(r",\s*([}\]])")


def strip_thinking_blocks(text: str) -> str:
    """Remove <think>...</think> reasoning tags emitted by reasoning models."""
    if not text:
        return ""
    cleaned = _THINK_BLOCK_RE.sub("", text).strip()
    # Handle unclosed <think> tag if model truncated before closing
    if "<think>" in cleaned.lower() and "</think>" not in cleaned.lower():
        idx = cleaned.lower().find("<think>")
        before = cleaned[:idx].strip()
        if before:
            return before
    return cleaned


def _extract_balanced_json(text: str) -> str | None:
    """Find the first balanced JSON object or array in arbitrary prose."""
    start_idx = -1
    open_ch = ""
    close_ch = ""
    for i, ch in enumerate(text):
        if ch == "{":
            start_idx, open_ch, close_ch = i, "{", "}"
            break
        if ch == "[":
            start_idx, open_ch, close_ch = i, "[", "]"
            break
    if start_idx == -1:
        return None

    depth = 0
    in_string = False
    escape = False
    for i in range(start_idx, len(text)):
        ch = text[i]
        if in_string:
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            continue
        if ch == '"':
            in_string = True
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return text[start_idx : i + 1]
    return text[start_idx:]


def _escape_raw_newlines_in_strings(raw: str) -> str:
    """Escape literal newline characters inside JSON string literals."""
    out: list[str] = []
    in_string = False
    escape = False
    for ch in raw:
        if in_string:
            if escape:
                out.append(ch)
                escape = False
            elif ch == "\\":
                out.append(ch)
                escape = True
            elif ch == '"':
                out.append(ch)
                in_string = False
            elif ch == "\n":
                out.append("\\n")
            elif ch == "\r":
                out.append("\\r")
            elif ch == "\t":
                out.append("\\t")
            else:
                out.append(ch)
        else:
            if ch == '"':
                in_string = True
            out.append(ch)
    return "".join(out)


def parse_json_resilient(raw_text: str) -> Any:
    """Three-level resilient JSON parser for LLM responses."""
    cleaned = strip_thinking_blocks(raw_text)
    if not cleaned:
        raise ValueError("LLM 返回内容为空")

    # Level 1: Direct strict parse
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # Level 2: Extract fenced JSON block or balanced braces
    candidates: list[str] = []
    for match in _CODE_FENCE_RE.finditer(cleaned):
        candidates.append(match.group(1).strip())
    balanced = _extract_balanced_json(cleaned)
    if balanced:
        candidates.append(balanced.strip())
    candidates.append(cleaned)

    for cand in candidates:
        try:
            return json.loads(cand)
        except json.JSONDecodeError:
            pass

    # Level 3: Repair trailing commas and literal newlines inside strings
    last_err: Exception | None = None
    for cand in candidates:
        repaired = _TRAILING_COMMA_RE.sub(r"\1", cand)
        repaired = _escape_raw_newlines_in_strings(repaired)
        try:
            return json.loads(repaired)
        except json.JSONDecodeError as exc:
            last_err = exc

    raise ValueError(f"无法解析模型返回的 JSON：{last_err}")


def parse_structured(raw_text: str, schema: type[T]) -> T:
    """Parse raw LLM output and validate against a Pydantic model."""
    data = parse_json_resilient(raw_text)
    if not isinstance(data, dict):
        raise ValueError(f"期望 JSON 对象，实际得到 {type(data).__name__}")
    return schema.model_validate(data)
