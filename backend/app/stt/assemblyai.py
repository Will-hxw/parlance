"""AssemblyAI real-time streaming STT backup provider."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any, AsyncIterator
from urllib.parse import urlencode

import httpx
import websockets

from app.stt.base import FatalSTTError, STTEvent, STTProvider, STTSessionConfig, STTToken

logger = logging.getLogger("meeting_ai.stt.assemblyai")

ASSEMBLYAI_WS_BASE = "wss://streaming.assemblyai.com/v3/ws"


class AssemblyAIRealtimeProvider(STTProvider):
    """Backup streaming STT provider using AssemblyAI Universal Streaming WebSocket."""

    def __init__(self) -> None:
        self._config: STTSessionConfig | None = None
        self._ws: Any = None
        self._closed = False
        self._event_queue: asyncio.Queue[STTEvent | None] = asyncio.Queue()
        self._audio_queue: asyncio.Queue[bytes | None] = asyncio.Queue(maxsize=400)
        self._runner_task: asyncio.Task | None = None
        self._last_timeline_ms = 0

    async def connect(self, config: STTSessionConfig) -> None:
        self._config = config
        self._closed = False
        self._runner_task = asyncio.create_task(self._supervisor(), name=f"aai-{config.channel}")

    def enqueue_audio(self, pcm16_bytes: bytes, timeline_ms: int = 0) -> None:
        if self._closed or not pcm16_bytes:
            return
        self._last_timeline_ms = timeline_ms
        try:
            self._audio_queue.put_nowait(pcm16_bytes)
        except asyncio.QueueFull:
            try:
                self._audio_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                self._audio_queue.put_nowait(pcm16_bytes)
            except asyncio.QueueFull:
                pass

    async def send_audio(self, pcm16_bytes: bytes, timeline_ms: int = 0) -> None:
        self.enqueue_audio(pcm16_bytes, timeline_ms=timeline_ms)

    def _drain_audio_queue(self) -> None:
        while True:
            try:
                self._audio_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

    async def send_keepalive(self) -> None:
        pass

    async def finalize(self) -> None:
        if self._ws is not None and not self._closed:
            try:
                await self._ws.send(json.dumps({"type": "ForceEndpoint"}))
            except Exception:
                pass

    async def close(self) -> None:
        self._closed = True
        try:
            self._audio_queue.put_nowait(None)
        except asyncio.QueueFull:
            self._drain_audio_queue()
            try:
                self._audio_queue.put_nowait(None)
            except asyncio.QueueFull:
                pass
        if self._runner_task:
            try:
                await asyncio.wait_for(asyncio.shield(self._runner_task), timeout=0.4)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                pass
            if not self._runner_task.done():
                self._runner_task.cancel()
                try:
                    await self._runner_task
                except (asyncio.CancelledError, Exception):
                    pass
            self._runner_task = None
        if self._ws is not None:
            try:
                await self._ws.close()
            except Exception:
                pass
            self._ws = None
        await self._event_queue.put(None)

    async def events(self) -> AsyncIterator[STTEvent]:
        while True:
            evt = await self._event_queue.get()
            if evt is None:
                break
            yield evt

    async def _supervisor(self) -> None:
        assert self._config is not None
        cfg = self._config
        params = urlencode({"sample_rate": 16000, "encoding": "pcm_s16le"})
        ws_url = cfg.ws_url_override.strip() or f"{ASSEMBLYAI_WS_BASE}?{params}"
        backoff = 1.0

        while not self._closed:
            try:
                kwargs: dict[str, Any] = {
                    "additional_headers": {"Authorization": cfg.api_key.strip()},
                    "open_timeout": 15,
                }
                if cfg.proxy_url.strip():
                    kwargs["proxy"] = cfg.proxy_url.strip()

                async with websockets.connect(ws_url, **kwargs) as ws:
                    self._ws = ws
                    self._drain_audio_queue()
                    backoff = 1.0
                    await self._event_queue.put(
                        STTEvent(kind="status", channel=cfg.channel, status="connected", message="AssemblyAI 已连接")
                    )
                    sender = asyncio.create_task(self._send_loop(ws))
                    receiver = asyncio.create_task(self._recv_loop(ws, cfg.channel))
                    try:
                        done, pending = await asyncio.wait(
                            {sender, receiver}, return_when=asyncio.FIRST_COMPLETED
                        )
                        for p in pending:
                            p.cancel()
                        await asyncio.gather(*pending, return_exceptions=True)
                        for d in done:
                            if not d.cancelled():
                                exc = d.exception()
                                if exc and not isinstance(exc, asyncio.CancelledError):
                                    raise exc
                    finally:
                        for task in (sender, receiver):
                            if not task.done():
                                task.cancel()
                        await asyncio.gather(sender, receiver, return_exceptions=True)
            except asyncio.CancelledError:
                break
            except FatalSTTError:
                break
            except Exception as exc:
                if self._closed:
                    break
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                if status_code in (400, 401, 402, 403, 404):
                    await self._event_queue.put(
                        STTEvent(kind="error", channel=cfg.channel, message=f"AssemblyAI 鉴权错误 (HTTP {status_code})：{str(exc)[:140]}")
                    )
                    break
                logger.warning("AssemblyAI [%s] error: %s; retrying in %.1fs", cfg.channel, exc, backoff)
                await self._event_queue.put(
                    STTEvent(kind="status", channel=cfg.channel, status="reconnecting", message=f"AssemblyAI 重连中：{exc}")
                )
                await asyncio.sleep(backoff)
                backoff = min(15.0, backoff * 2.0)
            finally:
                self._ws = None

        await self._event_queue.put(STTEvent(kind="status", channel=cfg.channel, status="closed"))

    async def _send_loop(self, ws: Any) -> None:
        try:
            while not self._closed:
                chunk = await self._audio_queue.get()
                if chunk is None:
                    try:
                        await ws.send(json.dumps({"type": "Terminate"}))
                    except Exception:
                        pass
                    return
                await ws.send(chunk)
        except websockets.exceptions.ConnectionClosedOK:
            return
        except websockets.exceptions.ConnectionClosed:
            if self._closed:
                return
            raise

    async def _recv_loop(self, ws: Any, channel: str) -> None:
        async for raw in ws:
            if isinstance(raw, bytes):
                continue
            try:
                data = json.loads(raw)
            except json.JSONDecodeError:
                continue
            msg_type = data.get("type", "")
            if msg_type == "Turn":
                text = (data.get("transcript") or "").strip()
                is_final = bool(data.get("end_of_turn", False))
                if text:
                    tk = STTToken(
                        text=text + (" " if is_final else ""),
                        is_final=is_final,
                        speaker="1",
                        language="en",
                        start_ms=max(0, self._last_timeline_ms - 1500),
                        end_ms=self._last_timeline_ms,
                    )
                    await self._event_queue.put(STTEvent(kind="tokens", channel=channel, tokens=[tk]))
                if is_final:
                    await self._event_queue.put(STTEvent(kind="endpoint", channel=channel))


async def test_assemblyai_connection(config: STTSessionConfig) -> dict[str, Any]:
    if not config.api_key.strip():
        return {"ok": False, "message": "尚未填写 AssemblyAI API Key"}
    t0 = time.perf_counter()
    proxy = config.proxy_url.strip() or None
    try:
        async with httpx.AsyncClient(timeout=12.0, proxy=proxy) as client:
            r = await client.get(
                "https://api.assemblyai.com/v2/transcript?limit=1",
                headers={"Authorization": config.api_key.strip()},
            )
            ms = int((time.perf_counter() - t0) * 1000)
            if r.status_code == 200:
                return {"ok": True, "latency_ms": ms, "message": f"AssemblyAI 连通成功（{ms}ms）"}
            return {"ok": False, "latency_ms": ms, "message": f"AssemblyAI 鉴权失败 (HTTP {r.status_code})：{r.text[:200]}"}
    except Exception as exc:
        return {"ok": False, "latency_ms": int((time.perf_counter() - t0) * 1000), "message": f"连接异常：{exc}"}
