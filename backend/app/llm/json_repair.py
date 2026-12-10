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
    low = cleaned.lower()
    # Handle orphan closing </think> when provider stripped opening <think>
    if "</think>" in low and "<think>" not in low:
        idx = low.rfind("</think>")
        cleaned = cleaned[idx + len("</think>") :].strip()
        low = cleaned.lower()
    # Handle unclosed <think> tag if model truncated before closing
    if "<think>" in low and "</think>" not in low:
        idx = low.find("<think>")
        return cleaned[:idx].strip()
    return cleaned


def _extract_balanced_candidates(text: str) -> list[str]:
    """Scan all top-level balanced JSON object/array candidates in arbitrary prose."""
    results: list[str] = []
    pos = 0
    n = len(text)
    while pos < n and len(results) < 8:
        idx_obj = text.find("{", pos)
        idx_arr = text.find("[", pos)
        if idx_obj == -1 and idx_arr == -1:
            break
        if idx_obj != -1 and (idx_arr == -1 or idx_obj < idx_arr):
            start_idx, open_ch, close_ch = idx_obj, "{", "}"
        else:
            start_idx, open_ch, close_ch = idx_arr, "[", "]"

        depth = 0
        in_string = False
        escape = False
        end_idx = -1
        for i in range(start_idx, n):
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
                    end_idx = i + 1
                    break
        if end_idx != -1:
            results.append(text[start_idx:end_idx])
            pos = end_idx
        else:
            results.append(text[start_idx:])
            break
    # Prefer object candidates and longer spans first
    results.sort(key=lambda s: (0 if s.startswith("{") else 1, -len(s)))
    return results


def _strip_trailing_commas_outside_strings(raw: str) -> str:
    """Remove trailing commas before '}' or ']' without touching commas inside JSON strings."""
    out: list[str] = []
    in_string = False
    escape = False
    n = len(raw)
    i = 0
    while i < n:
        ch = raw[i]
        if in_string:
            out.append(ch)
            if escape:
                escape = False
            elif ch == "\\":
                escape = True
            elif ch == '"':
                in_string = False
            i += 1
            continue
        if ch == '"':
            in_string = True
            out.append(ch)
            i += 1
            continue
        if ch == ",":
            j = i + 1
            while j < n and raw[j] in " \t\r\n":
                j += 1
            if j < n and raw[j] in "}]":
                i += 1
                continue
        out.append(ch)
        i += 1
    return "".join(out)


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

    # Level 2: Extract fenced JSON block or all balanced object/array candidates
    candidates: list[str] = []
    for match in _CODE_FENCE_RE.finditer(cleaned):
        candidates.append(match.group(1).strip())
    for bal in _extract_balanced_candidates(cleaned):
        candidates.append(bal.strip())
    candidates.append(cleaned)

    for cand in candidates:
        try:
            return json.loads(cand)
        except json.JSONDecodeError:
            pass

    # Level 3: Repair trailing commas (string-safe) and literal newlines inside strings
    last_err: Exception | None = None
    for cand in candidates:
        repaired = _strip_trailing_commas_outside_strings(cand)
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
