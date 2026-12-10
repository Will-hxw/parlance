"""Unified multi-provider async LLM router (OpenAI-compatible, Gemini, Anthropic)."""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import time
import wave
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Literal
from urllib.parse import urlparse

import httpx
from pydantic import BaseModel

from app.config import LLMSlotConfig, SettingsManager
from app.llm.json_repair import parse_structured, strip_thinking_blocks

logger = logging.getLogger("meeting_ai.llm")

SlotName = Literal["llm_refine", "llm_advisor", "llm_vision", "llm_audio"]
ReasoningEffort = Literal["disabled", "low", "medium", "high", "xhigh", "max"]


@dataclass
class LLMUsage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cached_tokens: int = 0
    estimated_cost_usd: float = 0.0


@dataclass
class LLMResponse:
    content: str
    reasoning_content: str = ""
    usage: LLMUsage = field(default_factory=LLMUsage)
    latency_ms: int = 0
    model: str = ""


class LLMError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None, retryable: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.retryable = retryable


def _estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int, cached_tokens: int) -> float:
    m = (model or "").lower()
    uncached = max(0, prompt_tokens - cached_tokens)
    # Approximate 2026 USD per 1M tokens
    if "deepseek-flash" in m:
        return (uncached * 0.30 + cached_tokens * 0.006 + completion_tokens * 1.20) / 1_000_000
    if "deepseek" in m:
        return (uncached * 1.32 + cached_tokens * 0.044 + completion_tokens * 3.96) / 1_000_000
    if "minimax-m4" in m:
        return (uncached * 0.60 + cached_tokens * 0.12 + completion_tokens * 2.40) / 1_000_000
    if "flash" in m or "mini" in m:
        return (uncached * 0.25 + cached_tokens * 0.05 + completion_tokens * 1.00) / 1_000_000
    return (uncached * 1.00 + cached_tokens * 0.20 + completion_tokens * 3.00) / 1_000_000


def _classify_http_error(status_code: int, body_text: str) -> LLMError:
    short = body_text.strip().replace("\n", " ")[:300]
    if status_code == 401:
        return LLMError(f"API Key 无效或未授权 (HTTP 401)：{short}", 401, retryable=False)
    if status_code == 402:
        return LLMError(f"账号余额不足或欠费，请充值后重试 (HTTP 402)：{short}", 402, retryable=False)
    if status_code == 403:
        return LLMError(f"权限不足或地区受限 (HTTP 403)：{short}", 403, retryable=False)
    if status_code == 404:
        return LLMError(f"接口路径或模型名不存在 (HTTP 404)：{short}", 404, retryable=False)
    if status_code == 429:
        return LLMError(f"触发限流或余额不足 (HTTP 429)：{short}", 429, retryable=True)
    if status_code >= 500:
        return LLMError(f"上游模型服务端异常 (HTTP {status_code})：{short}", status_code, retryable=True)
    return LLMError(f"请求参数或模型能力不支持 (HTTP {status_code})：{short}", status_code, retryable=False)


def _normalize_openai_endpoint(base_url: str) -> str:
    url = base_url.strip().rstrip("/")
    if url.endswith("/chat/completions"):
        return url
    return f"{url}/chat/completions"


_CN_DIRECT_DOMAINS: tuple[str, ...] = (
    "minimaxi.com",
    "aliyuncs.com",
    "deepseek.com",
    "moonshot.cn",
    "bigmodel.cn",
    "ant-ling.com",
    "hunyuan.cloud.tencent.com",
    "stepfun.com",
    "baichuan-ai.com",
    "volces.com",
    "xf-yun.com",
)


def _is_cn_direct_endpoint(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    if not host:
        return False
    return any(host == d or host.endswith(f".{d}") for d in _CN_DIRECT_DOMAINS)


class LLMRouter:
    def __init__(self, settings_mgr: SettingsManager) -> None:
        self.settings_mgr = settings_mgr
        # Persistent HTTP/TLS connection pools keyed by (event_loop_id, proxy_url, trust_env)
        self._clients: dict[tuple[int, str, bool], httpx.AsyncClient] = {}

    def get_slot(self, slot_name: SlotName) -> LLMSlotConfig:
        return getattr(self.settings_mgr.current, slot_name)

    def _get_client(self, target_url: str = "") -> httpx.AsyncClient:
        proxy = self.settings_mgr.current.proxy_url.strip() or None
        trust_env = not (proxy is None and _is_cn_direct_endpoint(target_url))
        loop_id = id(asyncio.get_running_loop())
        key = (loop_id, proxy or "", trust_env)
        client = self._clients.get(key)
        if client is not None and not client.is_closed:
            return client
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(120.0, connect=15.0),
            limits=httpx.Limits(max_connections=32, max_keepalive_connections=16, keepalive_expiry=60.0),
            proxy=proxy if trust_env else None,
            trust_env=trust_env,
            follow_redirects=True,
        )
        self._clients[key] = client
        return client

    async def aclose(self) -> None:
        clients = list(self._clients.values())
        self._clients.clear()
        for c in clients:
            try:
                if not c.is_closed:
                    await c.aclose()
            except Exception:
                pass

    @staticmethod
    def _parse_json_response(r: httpx.Response) -> dict[str, Any]:
        try:
            data = r.json()
        except Exception as exc:
            snippet = (r.text or "").strip().replace("\n", " ")[:220]
            raise LLMError(f"上游返回了非 JSON 响应：{snippet or exc}", r.status_code, retryable=True) from exc
        if not isinstance(data, dict):
            raise LLMError(f"上游 JSON 格式异常（期望对象）：{str(data)[:200]}", r.status_code, retryable=True)
        return data

    async def complete(
        self,
        slot_name: SlotName,
        messages: list[dict[str, Any]],
        *,
        json_mode: bool = False,
        temperature: float | None = None,
        max_tokens: int | None = None,
        slot_override: LLMSlotConfig | None = None,
        retries: int = 2,
        fast_ping: bool = False,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> LLMResponse:
        slot = slot_override or self.get_slot(slot_name)
        if not slot.api_key.strip():
            raise LLMError(f"模型槽位 [{slot_name}] 尚未填写 API Key，请先在设置中心配置。", retryable=False)

        last_err: Exception | None = None
        for attempt in range(retries + 1):
            t0 = time.perf_counter()
            try:
                if slot.protocol == "gemini":
                    resp = await self._call_gemini(
                        slot, messages, json_mode=json_mode, temperature=temperature, max_tokens=max_tokens
                    )
                elif slot.protocol == "anthropic":
                    resp = await self._call_anthropic(
                        slot, messages, temperature=temperature, max_tokens=max_tokens
                    )
                else:
                    resp = await self._call_openai(
                        slot,
                        messages,
                        json_mode=json_mode,
                        temperature=temperature,
                        max_tokens=max_tokens,
                        slot_name=slot_name,
                        fast_ping=fast_ping,
                        reasoning_effort=reasoning_effort,
                    )
                resp.latency_ms = int((time.perf_counter() - t0) * 1000)
                return resp
            except LLMError as err:
                last_err = err
                if not err.retryable or attempt >= retries:
                    raise
                delay = 1.2 * (2 ** attempt)
                logger.warning("LLM [%s] attempt %d failed (%s), retrying in %.1fs", slot_name, attempt + 1, err, delay)
                await asyncio.sleep(delay)
            except httpx.TransportError as err:
                last_err = LLMError(f"网络连接超时或代理异常：{err}", retryable=True)
                if attempt >= retries:
                    raise last_err
                delay = 1.2 * (2 ** attempt)
                logger.warning("LLM [%s] network error (%s), retrying in %.1fs", slot_name, err, delay)
                await asyncio.sleep(delay)

        raise last_err or LLMError("未知 LLM 调用错误")

    async def complete_structured(
        self,
        slot_name: SlotName,
        messages: list[dict[str, Any]],
        schema: type[BaseModel],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        slot_override: LLMSlotConfig | None = None,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> tuple[Any, LLMResponse]:
        """Call LLM with JSON mode + automatic format-repair retry on schema failure."""
        resp = await self.complete(
            slot_name,
            messages,
            json_mode=True,
            temperature=temperature,
            max_tokens=max_tokens,
            slot_override=slot_override,
            reasoning_effort=reasoning_effort,
        )
        try:
            parsed = parse_structured(resp.content, schema)
            return parsed, resp
        except Exception as first_err:
            logger.warning("Structured JSON parse failed on [%s]: %s; retrying once with repair prompt", slot_name, first_err)
            repair_messages = list(messages) + [
                {"role": "assistant", "content": resp.content[:1200]},
                {
                    "role": "user",
                    "content": (
                        f"你刚才的输出未能通过 JSON 校验（错误：{first_err}）。"
                        "请严格只输出合法的 JSON 对象，不要包含任何解释文字或 Markdown 标记。"
                    ),
                },
            ]
            resp2 = await self.complete(
                slot_name,
                repair_messages,
                json_mode=True,
                temperature=0.05,
                max_tokens=max_tokens,
                slot_override=slot_override,
                retries=1,
                reasoning_effort=reasoning_effort,
            )
            parsed = parse_structured(resp2.content, schema)
            # Combine usage
            resp2.usage.prompt_tokens += resp.usage.prompt_tokens
            resp2.usage.completion_tokens += resp.usage.completion_tokens
            resp2.usage.cached_tokens += resp.usage.cached_tokens
            resp2.usage.estimated_cost_usd += resp.usage.estimated_cost_usd
            return parsed, resp2

    def _apply_thinking_policy(
        self,
        payload: dict[str, Any],
        slot: LLMSlotConfig,
        slot_name: SlotName,
        *,
        fast_ping: bool = False,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> None:
        """
        Apply per-task reasoning_effort policy for DeepSeek and MiniMax official slots,
        keeping latency-critical paths fast while reserving deeper reasoning for synthesis.
        """
        m_low = slot.model.lower()
        b_low = slot.base_url.lower()
        is_minimax = "minimax" in m_low or "minimaxi.com" in b_low or "minimax.io" in b_low
        is_deepseek = "deepseek" in m_low and "deepseek.com" in b_low

        min_tokens_by_effort = {
            "low": 4096,
            "medium": 6144,
            "high": 8192,
            "xhigh": 10240,
            "max": 12288,
        }

        if is_minimax:
            # MiniMax requires temperature strictly within (0.0, 1.0]
            temp = float(payload.get("temperature") or 0.2)
            payload["temperature"] = max(0.01, min(1.0, temp))
            if not fast_ping and ("m4" in m_low or "m3" in m_low or "m2.7" in m_low):
                eff = reasoning_effort or ("low" if slot_name == "llm_refine" else "high")
                if eff in ("xhigh", "max"):
                    eff = "high"
                if eff != "disabled":
                    payload["reasoning_effort"] = eff
                    min_tokens = min_tokens_by_effort.get(eff, 6144)
                    if int(payload.get("max_tokens") or 0) < min_tokens:
                        payload["max_tokens"] = min_tokens
            return

        if is_deepseek:
            if fast_ping:
                payload["thinking"] = {"type": "disabled"}
                return
            if reasoning_effort is not None:
                eff = reasoning_effort
            elif slot_name == "llm_refine":
                eff = "medium" if self.settings_mgr.current.pipeline.refine_thinking else "disabled"
            else:
                eff = "max"

            if eff == "disabled":
                payload["thinking"] = {"type": "disabled"}
                return
            payload["reasoning_effort"] = eff
            min_tokens = min_tokens_by_effort.get(eff, 12288)
            if int(payload.get("max_tokens") or 0) < min_tokens:
                payload["max_tokens"] = min_tokens

    async def stream_chat_events(
        self,
        slot_name: SlotName,
        messages: list[dict[str, Any]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        reasoning_effort: ReasoningEffort | None = None,
        tools: list[dict[str, Any]] | None = None,
        tool_executor: Any = None,
        max_tool_rounds: int = 3,
    ) -> AsyncIterator[tuple[str, str]]:
        """Yield ('thinking' | 'status' | 'content', text_chunk) pairs, with optional progressive tool loop."""
        slot = self.get_slot(slot_name)
        if not slot.api_key.strip():
            raise LLMError(f"模型槽位 [{slot_name}] 尚未填写 API Key，请先在设置中心配置。")

        if slot.protocol != "openai":
            resp = await self.complete(
                slot_name,
                messages,
                temperature=temperature,
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
            )
            yield ("content", resp.content)
            return

        endpoint = _normalize_openai_endpoint(slot.base_url)
        headers = {
            "Authorization": f"Bearer {slot.api_key.strip()}",
            "Content-Type": "application/json",
            **slot.extra_headers,
        }
        working_msgs: list[dict[str, Any]] = list(messages)
        use_tools = bool(tools and tool_executor)
        client = self._get_client(endpoint)
        req_timeout = httpx.Timeout(slot.timeout_sec, connect=15.0)

        for round_idx in range(max_tool_rounds + 1):
            payload: dict[str, Any] = {
                "model": slot.model.strip(),
                "messages": working_msgs,
                "temperature": temperature if temperature is not None else slot.temperature,
                "max_tokens": max_tokens or slot.max_tokens,
                "stream": True,
            }
            if use_tools and round_idx < max_tool_rounds:
                payload["tools"] = tools
                payload["tool_choice"] = "auto"
            if "omni" in slot.model.lower():
                payload["modalities"] = ["text"]
            self._apply_thinking_policy(payload, slot, slot_name, reasoning_effort=reasoning_effort)

            round_content: list[str] = []
            round_thinking: list[str] = []
            tool_calls_acc: dict[int, dict[str, Any]] = {}

            async def _consume(resp_obj: httpx.Response) -> AsyncIterator[tuple[str, str]]:
                async for line in resp_obj.aiter_lines():
                    if not line or not line.startswith("data:"):
                        continue
                    data_str = line[5:].strip()
                    if data_str == "[DONE]":
                        break
                    try:
                        chunk = json.loads(data_str)
                    except json.JSONDecodeError:
                        continue
                    choices = chunk.get("choices") or []
                    if not choices:
                        continue
                    delta = choices[0].get("delta") or {}
                    reason_part = delta.get("reasoning_content")
                    if reason_part:
                        round_thinking.append(reason_part)
                        yield ("thinking", reason_part)
                    tcs = delta.get("tool_calls")
                    if tcs and isinstance(tcs, list):
                        for tc in tcs:
                            idx = int(tc.get("index", 0))
                            entry = tool_calls_acc.setdefault(
                                idx,
                                {
                                    "id": "",
                                    "type": "function",
                                    "function": {"name": "", "arguments": ""},
                                },
                            )
                            if tc.get("id"):
                                entry["id"] = str(tc["id"])
                            fn = tc.get("function") or {}
                            if fn.get("name"):
                                entry["function"]["name"] += str(fn["name"])
                            if fn.get("arguments"):
                                entry["function"]["arguments"] += str(fn["arguments"])
                    text_part = delta.get("content")
                    if text_part:
                        round_content.append(text_part)
                        yield ("content", text_part)

            async with client.stream("POST", endpoint, headers=headers, json=payload, timeout=req_timeout) as r:
                if r.status_code in (400, 422) and ("thinking" in payload or "reasoning_effort" in payload):
                    body = await r.aread()
                    b_low = body.decode("utf-8", errors="replace").lower()
                    if "thinking" in b_low or "reasoning_effort" in b_low:
                        payload.pop("thinking", None)
                        payload.pop("reasoning_effort", None)
                        async with client.stream("POST", endpoint, headers=headers, json=payload, timeout=req_timeout) as r2:
                            if r2.status_code >= 400:
                                body2 = await r2.aread()
                                raise _classify_http_error(r2.status_code, body2.decode("utf-8", errors="replace"))
                            async for ev in _consume(r2):
                                yield ev
                    else:
                        raise _classify_http_error(r.status_code, body.decode("utf-8", errors="replace"))
                elif r.status_code >= 400:
                    body = await r.aread()
                    raise _classify_http_error(r.status_code, body.decode("utf-8", errors="replace"))
                else:
                    async for ev in _consume(r):
                        yield ev

            if not tool_calls_acc or not use_tools or round_idx >= max_tool_rounds:
                return

            ordered_calls = [tool_calls_acc[i] for i in sorted(tool_calls_acc.keys())]
            assistant_msg: dict[str, Any] = {
                "role": "assistant",
                "content": "".join(round_content) or None,
                "tool_calls": ordered_calls,
            }
            if round_thinking:
                assistant_msg["reasoning_content"] = "".join(round_thinking)
            working_msgs.append(assistant_msg)

            for tc in ordered_calls:
                fn_name = tc["function"]["name"]
                raw_args = tc["function"]["arguments"] or "{}"
                try:
                    parsed_args = json.loads(raw_args)
                except Exception:
                    parsed_args = {}
                result_text, status_hint = await tool_executor(fn_name, parsed_args)
                if status_hint:
                    yield ("status", status_hint)
                working_msgs.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"] or f"call_{round_idx}_{fn_name}",
                        "content": result_text,
                    }
                )

    async def complete_structured_with_tools(
        self,
        slot_name: SlotName,
        messages: list[dict[str, Any]],
        schema: type[BaseModel],
        *,
        tools: list[dict[str, Any]],
        tool_executor: Any,
        max_tool_rounds: int = 3,
        temperature: float | None = None,
        max_tokens: int | None = None,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> tuple[Any, LLMResponse]:
        """Run optional progressive-disclosure tool calls first, then return strict validated JSON."""
        slot = self.get_slot(slot_name)
        if slot.protocol != "openai" or not tools:
            return await self.complete_structured(
                slot_name,
                messages,
                schema,
                temperature=temperature,
                max_tokens=max_tokens,
                reasoning_effort=reasoning_effort,
            )

        endpoint = _normalize_openai_endpoint(slot.base_url)
        headers = {
            "Authorization": f"Bearer {slot.api_key.strip()}",
            "Content-Type": "application/json",
            **slot.extra_headers,
        }
        client = self._get_client(endpoint)
        req_timeout = httpx.Timeout(slot.timeout_sec, connect=15.0)
        working_msgs: list[dict[str, Any]] = list(messages)
        total_usage = LLMUsage()

        for round_idx in range(max_tool_rounds):
            payload: dict[str, Any] = {
                "model": slot.model.strip(),
                "messages": working_msgs,
                "temperature": temperature if temperature is not None else slot.temperature,
                "max_tokens": max_tokens or slot.max_tokens,
                "tools": tools,
                "tool_choice": "auto",
            }
            self._apply_thinking_policy(payload, slot, slot_name, reasoning_effort=reasoning_effort)
            r = await client.post(endpoint, headers=headers, json=payload, timeout=req_timeout)
            if r.status_code >= 400:
                break
            data = self._parse_json_response(r)
            choices = data.get("choices") or []
            if not choices:
                break
            msg = choices[0].get("message") or {}
            u_raw = data.get("usage") or {}
            pt = int(u_raw.get("prompt_tokens") or 0)
            ct = int(u_raw.get("completion_tokens") or 0)
            cached = int(
                u_raw.get("prompt_cache_hit_tokens")
                or (u_raw.get("prompt_tokens_details") or {}).get("cached_tokens")
                or 0
            )
            total_usage.prompt_tokens += pt
            total_usage.completion_tokens += ct
            total_usage.cached_tokens += cached
            total_usage.estimated_cost_usd += _estimate_cost_usd(slot.model, pt, ct, cached)

            tcs = msg.get("tool_calls") or []
            if not tcs:
                # Model answered directly without needing more tool calls
                content = strip_thinking_blocks(msg.get("content") or "")
                try:
                    parsed = parse_structured(content, schema)
                    return parsed, LLMResponse(
                        content=content,
                        reasoning_content=msg.get("reasoning_content") or "",
                        usage=total_usage,
                        model=slot.model,
                    )
                except Exception:
                    break

            assistant_turn: dict[str, Any] = {
                "role": "assistant",
                "content": msg.get("content"),
                "tool_calls": tcs,
            }
            if msg.get("reasoning_content"):
                assistant_turn["reasoning_content"] = msg["reasoning_content"]
            working_msgs.append(assistant_turn)
            for tc in tcs:
                fn = tc.get("function") or {}
                fn_name = str(fn.get("name") or "")
                try:
                    args = json.loads(fn.get("arguments") or "{}")
                except Exception:
                    args = {}
                res_txt, _ = await tool_executor(fn_name, args)
                working_msgs.append(
                    {
                        "role": "tool",
                        "tool_call_id": str(tc.get("id") or f"call_{round_idx}"),
                        "content": res_txt,
                    }
                )

        parsed, final_resp = await self.complete_structured(
            slot_name,
            working_msgs,
            schema,
            temperature=temperature,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
        )
        final_resp.usage.prompt_tokens += total_usage.prompt_tokens
        final_resp.usage.completion_tokens += total_usage.completion_tokens
        final_resp.usage.cached_tokens += total_usage.cached_tokens
        final_resp.usage.estimated_cost_usd += total_usage.estimated_cost_usd
        return parsed, final_resp

    async def stream_chat(
        self,
        slot_name: SlotName,
        messages: list[dict[str, Any]],
        *,
        temperature: float | None = None,
        max_tokens: int | None = None,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> AsyncIterator[str]:
        """Yield incremental content text chunks (backwards-compatible wrapper)."""
        async for kind, chunk in self.stream_chat_events(
            slot_name,
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            reasoning_effort=reasoning_effort,
        ):
            if kind == "content":
                yield chunk

    # ───────────────────────── Provider Implementations ─────────────────────────

    async def _call_openai(
        self,
        slot: LLMSlotConfig,
        messages: list[dict[str, Any]],
        *,
        json_mode: bool,
        temperature: float | None,
        max_tokens: int | None,
        slot_name: SlotName = "llm_refine",
        fast_ping: bool = False,
        reasoning_effort: ReasoningEffort | None = None,
    ) -> LLMResponse:
        endpoint = _normalize_openai_endpoint(slot.base_url)
        headers = {
            "Authorization": f"Bearer {slot.api_key.strip()}",
            "Content-Type": "application/json",
            **slot.extra_headers,
        }
        payload: dict[str, Any] = {
            "model": slot.model.strip(),
            "messages": messages,
            "temperature": temperature if temperature is not None else slot.temperature,
            "max_tokens": max_tokens or slot.max_tokens,
        }
        if "omni" in slot.model.lower():
            payload["modalities"] = ["text"]
        self._apply_thinking_policy(
            payload,
            slot,
            slot_name,
            fast_ping=fast_ping,
            reasoning_effort=reasoning_effort,
        )
        if json_mode:
            payload["response_format"] = {"type": "json_object"}

        client = self._get_client(endpoint)
        req_timeout = httpx.Timeout(slot.timeout_sec, connect=15.0)
        r = await client.post(endpoint, headers=headers, json=payload, timeout=req_timeout)
        if r.status_code in (400, 422) and ("thinking" in payload or "reasoning_effort" in payload):
            rl = r.text.lower()
            if "thinking" in rl or "reasoning_effort" in rl:
                payload.pop("thinking", None)
                payload.pop("reasoning_effort", None)
                r = await client.post(endpoint, headers=headers, json=payload, timeout=req_timeout)
        # Some providers/models (e.g. certain multimodal endpoints) reject response_format
        if r.status_code in (400, 422) and json_mode and "response_format" in r.text.lower():
            payload.pop("response_format", None)
            r = await client.post(endpoint, headers=headers, json=payload, timeout=req_timeout)

        if r.status_code >= 400:
            raise _classify_http_error(r.status_code, r.text)

        data = self._parse_json_response(r)
        choices = data.get("choices") or []
        if not choices:
            raise LLMError(f"模型返回缺少 choices 字段：{str(data)[:240]}")
        msg = choices[0].get("message") or {}
        content = msg.get("content") or ""
        if isinstance(content, list):
            content = "".join(
                p.get("text", "") for p in content if isinstance(p, dict)
            )
        reasoning = msg.get("reasoning_content") or ""
        usage_raw = data.get("usage") or {}
        prompt_t = int(usage_raw.get("prompt_tokens") or 0)
        comp_t = int(usage_raw.get("completion_tokens") or 0)
        cached_t = int(
            usage_raw.get("prompt_cache_hit_tokens")
            or (usage_raw.get("prompt_tokens_details") or {}).get("cached_tokens")
            or 0
        )
        usage = LLMUsage(
            prompt_tokens=prompt_t,
            completion_tokens=comp_t,
            cached_tokens=cached_t,
            estimated_cost_usd=_estimate_cost_usd(slot.model, prompt_t, comp_t, cached_t),
        )
        return LLMResponse(
            content=strip_thinking_blocks(content),
            reasoning_content=reasoning,
            usage=usage,
            model=slot.model,
        )

    async def _call_gemini(
        self,
        slot: LLMSlotConfig,
        messages: list[dict[str, Any]],
        *,
        json_mode: bool,
        temperature: float | None,
        max_tokens: int | None,
    ) -> LLMResponse:
        base = slot.base_url.strip().rstrip("/") or "https://generativelanguage.googleapis.com/v1beta"
        endpoint = f"{base}/models/{slot.model.strip()}:generateContent"

        system_parts: list[dict[str, Any]] = []
        contents: list[dict[str, Any]] = []

        for m in messages:
            role = m.get("role", "user")
            raw_content = m.get("content", "")
            parts = self._convert_to_gemini_parts(raw_content)
            if role == "system":
                system_parts.extend(parts)
            else:
                g_role = "model" if role == "assistant" else "user"
                contents.append({"role": g_role, "parts": parts})

        gen_cfg: dict[str, Any] = {
            "temperature": temperature if temperature is not None else slot.temperature,
            "maxOutputTokens": max_tokens or slot.max_tokens,
        }
        if json_mode:
            gen_cfg["responseMimeType"] = "application/json"

        payload: dict[str, Any] = {
            "contents": contents,
            "generationConfig": gen_cfg,
        }
        if system_parts:
            payload["systemInstruction"] = {"parts": system_parts}

        headers = {
            "x-goog-api-key": slot.api_key.strip(),
            "Content-Type": "application/json",
            **slot.extra_headers,
        }
        client = self._get_client(endpoint)
        r = await client.post(
            endpoint, headers=headers, json=payload, timeout=httpx.Timeout(slot.timeout_sec, connect=15.0)
        )
        if r.status_code >= 400:
            raise _classify_http_error(r.status_code, r.text)
        data = self._parse_json_response(r)
        cands = data.get("candidates") or []
        if not cands:
            raise LLMError(f"Gemini 返回空 candidates：{str(data)[:240]}")
        parts_out = (cands[0].get("content") or {}).get("parts") or []
        text = "".join(p.get("text", "") for p in parts_out if isinstance(p, dict))
        meta = data.get("usageMetadata") or {}
        prompt_t = int(meta.get("promptTokenCount") or 0)
        comp_t = int(meta.get("candidatesTokenCount") or 0)
        cached_t = int(meta.get("cachedContentTokenCount") or 0)
        usage = LLMUsage(
            prompt_tokens=prompt_t,
            completion_tokens=comp_t,
            cached_tokens=cached_t,
            estimated_cost_usd=_estimate_cost_usd(slot.model, prompt_t, comp_t, cached_t),
        )
        return LLMResponse(content=strip_thinking_blocks(text), usage=usage, model=slot.model)

    def _convert_to_gemini_parts(self, content: Any) -> list[dict[str, Any]]:
        if isinstance(content, str):
            return [{"text": content}]
        parts: list[dict[str, Any]] = []
        if isinstance(content, list):
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "text":
                    parts.append({"text": block.get("text", "")})
                elif btype == "image_url":
                    url = (block.get("image_url") or {}).get("url", "")
                    if url.startswith("data:") and ";base64," in url:
                        header, b64 = url.split(";base64,", 1)
                        mime = header.replace("data:", "")
                        parts.append({"inlineData": {"mimeType": mime, "data": b64}})
                elif btype == "input_audio":
                    audio_obj = block.get("input_audio") or {}
                    data_val = audio_obj.get("data", "")
                    fmt = audio_obj.get("format", "wav")
                    mime = f"audio/{fmt}"
                    if data_val.startswith("data:") and ";base64," in data_val:
                        header, b64 = data_val.split(";base64,", 1)
                        mime = header.replace("data:", "")
                    else:
                        b64 = data_val
                    parts.append({"inlineData": {"mimeType": mime, "data": b64}})
        return parts or [{"text": ""}]

    async def _call_anthropic(
        self,
        slot: LLMSlotConfig,
        messages: list[dict[str, Any]],
        *,
        temperature: float | None,
        max_tokens: int | None,
    ) -> LLMResponse:
        base = slot.base_url.strip().rstrip("/") or "https://api.anthropic.com"
        endpoint = base if base.endswith("/messages") else f"{base}/v1/messages"
        system_chunks: list[str] = []
        anth_msgs: list[dict[str, Any]] = []
        for m in messages:
            role = m.get("role", "user")
            c = m.get("content", "")
            if role == "system":
                system_chunks.append(c if isinstance(c, str) else str(c))
            else:
                anth_msgs.append({"role": role, "content": self._convert_to_anthropic_content(c)})

        payload: dict[str, Any] = {
            "model": slot.model.strip(),
            "max_tokens": max_tokens or slot.max_tokens,
            "temperature": temperature if temperature is not None else slot.temperature,
            "messages": anth_msgs,
        }
        if system_chunks:
            payload["system"] = "\n\n".join(system_chunks)

        headers = {
            "x-api-key": slot.api_key.strip(),
            "anthropic-version": "2023-06-01",
            "Content-Type": "application/json",
            **slot.extra_headers,
        }
        client = self._get_client(endpoint)
        r = await client.post(
            endpoint, headers=headers, json=payload, timeout=httpx.Timeout(slot.timeout_sec, connect=15.0)
        )
        if r.status_code >= 400:
            raise _classify_http_error(r.status_code, r.text)
        data = self._parse_json_response(r)
        blocks = data.get("content") or []
        text = "".join(b.get("text", "") for b in blocks if isinstance(b, dict) and b.get("type") == "text")
        u = data.get("usage") or {}
        prompt_t = int(u.get("input_tokens") or 0)
        comp_t = int(u.get("output_tokens") or 0)
        cached_t = int(u.get("cache_read_input_tokens") or 0)
        usage = LLMUsage(
            prompt_tokens=prompt_t,
            completion_tokens=comp_t,
            cached_tokens=cached_t,
            estimated_cost_usd=_estimate_cost_usd(slot.model, prompt_t, comp_t, cached_t),
        )
        return LLMResponse(content=strip_thinking_blocks(text), usage=usage, model=slot.model)

    def _convert_to_anthropic_content(self, content: Any) -> Any:
        if isinstance(content, str):
            return content
        blocks: list[dict[str, Any]] = []
        for b in content:
            if not isinstance(b, dict):
                continue
            if b.get("type") == "text":
                blocks.append({"type": "text", "text": b.get("text", "")})
            elif b.get("type") == "image_url":
                url = (b.get("image_url") or {}).get("url", "")
                if url.startswith("data:") and ";base64," in url:
                    header, b64 = url.split(";base64,", 1)
                    mime = header.replace("data:", "")
                    blocks.append(
                        {
                            "type": "image",
                            "source": {"type": "base64", "media_type": mime, "data": b64},
                        }
                    )
        return blocks or ""

    # ───────────────────────── Connectivity Test ─────────────────────────

    async def test_slot(self, slot_name: SlotName, slot_override: LLMSlotConfig | None = None) -> dict[str, Any]:
        """Run a fast, concrete connectivity & capability probe for a given slot."""
        slot = slot_override or self.get_slot(slot_name)
        t0 = time.perf_counter()
        try:
            if slot_name == "llm_vision":
                # 1x1 tiny PNG probe
                tiny_png = (
                    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk"
                    "+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="
                )
                messages: list[dict[str, Any]] = [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Reply with OK if you can see this image."},
                            {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{tiny_png}"}},
                        ],
                    }
                ]
            elif slot_name == "llm_audio":
                # 0.3s silent 16kHz WAV probe
                buf = io.BytesIO()
                with wave.open(buf, "wb") as wf:
                    wf.setnchannels(1)
                    wf.setsampwidth(2)
                    wf.setframerate(16000)
                    wf.writeframes(b"\x00\x00" * 4800)
                b64_wav = base64.b64encode(buf.getvalue()).decode("ascii")
                messages = [
                    {
                        "role": "user",
                        "content": [
                            {"type": "text", "text": "Reply with OK if you received this audio clip."},
                            {
                                "type": "input_audio",
                                "input_audio": {
                                    "data": f"data:audio/wav;base64,{b64_wav}",
                                    "format": "wav",
                                },
                            },
                        ],
                    }
                ]
            else:
                messages = [
                    {"role": "system", "content": "Return strict json: {\"status\": \"ok\"}"},
                    {"role": "user", "content": "ping json"},
                ]

            resp = await self.complete(
                slot_name,
                messages,
                json_mode=(slot_name in ("llm_refine", "llm_advisor")),
                max_tokens=512,
                slot_override=slot,
                retries=0,
                fast_ping=True,
            )
            ms = int((time.perf_counter() - t0) * 1000)
            return {
                "ok": True,
                "latency_ms": ms,
                "model": slot.model,
                "preview": resp.content[:120],
                "message": f"连通成功（{ms}ms，模型：{slot.model}）",
            }
        except Exception as exc:
            ms = int((time.perf_counter() - t0) * 1000)
            return {
                "ok": False,
                "latency_ms": ms,
                "model": slot.model,
                "message": str(exc),
            }
