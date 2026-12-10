"""Alibaba Cloud DashScope (Fun-ASR / Paraformer-Realtime) domestic direct-access STT provider."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from typing import Any, AsyncIterator

import websockets

from app.stt.base import AudioTimelineMapper, FatalSTTError, STTEvent, STTProvider, STTSessionConfig, STTToken

logger = logging.getLogger("meeting_ai.stt.dashscope")

DASHSCOPE_WS_URL = "wss://dashscope.aliyuncs.com/api-ws/v1/inference/"


class DashScopeRealtimeProvider(STTProvider):
    """Domestic direct-access real-time bilingual STT via Alibaba Cloud Model Studio."""

    def __init__(self) -> None:
        self._config: STTSessionConfig | None = None
        self._ws: Any = None
        self._closed = False
        self._task_id = ""
        self._event_queue: asyncio.Queue[STTEvent | None] = asyncio.Queue()
        self._audio_queue: asyncio.Queue[tuple[int, bytes] | None] = asyncio.Queue(maxsize=400)
        self._runner_task: asyncio.Task | None = None
        self._last_timeline_ms = 0
        self._timeline_mapper = AudioTimelineMapper()

    async def connect(self, config: STTSessionConfig) -> None:
        self._config = config
        self._closed = False
        self._runner_task = asyncio.create_task(self._supervisor(), name=f"dashscope-{config.channel}")

    def enqueue_audio(self, pcm16_bytes: bytes, timeline_ms: int = 0) -> None:
        if self._closed or not pcm16_bytes:
            return
        self._last_timeline_ms = timeline_ms
        item = (timeline_ms, pcm16_bytes)
        try:
            self._audio_queue.put_nowait(item)
        except asyncio.QueueFull:
            try:
                self._audio_queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
            try:
                self._audio_queue.put_nowait(item)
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
        ws_url = cfg.ws_url_override.strip() or DASHSCOPE_WS_URL
        backoff = 1.0

        while not self._closed:
            try:
                headers = {"Authorization": f"bearer {cfg.api_key.strip()}"}
                ws_proxy = cfg.proxy_url.strip() or None
                async with websockets.connect(
                    ws_url, additional_headers=headers, open_timeout=15, proxy=ws_proxy
                ) as ws:
                    self._ws = ws
                    self._task_id = uuid.uuid4().hex
                    run_task_msg = {
                        "header": {
                            "action": "run-task",
                            "task_id": self._task_id,
                            "streaming": "duplex",
                        },
                        "payload": {
                            "task_group": "audio",
                            "task": "asr",
                            "function": "recognition",
                            "model": cfg.model or "paraformer-realtime-v2",
                            "parameters": {
                                "format": "pcm",
                                "sample_rate": 16000,
                                "language_hints": cfg.language_hints or ["zh", "en"],
                                "punctuation_prediction_enabled": True,
                            },
                            "input": {},
                        },
                    }
                    await ws.send(json.dumps(run_task_msg, ensure_ascii=False))
                    # Wait for DashScope 'task-started' before streaming binary PCM frames
                    raw_ack = await asyncio.wait_for(ws.recv(), timeout=8.0)
                    if isinstance(raw_ack, str):
                        ack = json.loads(raw_ack)
                        ack_ev = (ack.get("header") or {}).get("event", "")
                        if ack_ev == "task-failed":
                            err = (ack.get("header") or {}).get("error_message", raw_ack)
                            await self._event_queue.put(
                                STTEvent(kind="error", channel=cfg.channel, message=f"百炼启动失败：{err}")
                            )
                            raise FatalSTTError(err)

                    self._drain_audio_queue()
                    self._timeline_mapper.reset()
                    backoff = 1.0
                    await self._event_queue.put(
                        STTEvent(kind="status", channel=cfg.channel, status="connected", message="阿里云百炼语音引擎已连接")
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
                        STTEvent(kind="error", channel=cfg.channel, message=f"百炼鉴权失败 (HTTP {status_code})：{str(exc)[:140]}")
                    )
                    break
                logger.warning("DashScope ASR [%s] error: %s; retry in %.1fs", cfg.channel, exc, backoff)
                await self._event_queue.put(
                    STTEvent(kind="status", channel=cfg.channel, status="reconnecting", message=f"百炼重连中：{exc}")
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
                    if self._task_id:
                        try:
                            await ws.send(
                                json.dumps(
                                    {
                                        "header": {"action": "finish-task", "task_id": self._task_id, "streaming": "duplex"},
                                        "payload": {"input": {}},
                                    }
                                )
                            )
                        except Exception:
                            pass
                    return
                wav_start_ms, pcm_bytes = chunk
                self._timeline_mapper.record_sent(wav_start_ms, len(pcm_bytes))
                await ws.send(pcm_bytes)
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
            event = (data.get("header") or {}).get("event", "")
            if event == "task-failed":
                err = (data.get("header") or {}).get("error_message", str(data))
                await self._event_queue.put(STTEvent(kind="error", channel=channel, message=f"百炼识别报错：{err}"))
                raise RuntimeError(err)
            if event == "result-generated":
                sentence = ((data.get("payload") or {}).get("output") or {}).get("sentence") or {}
                text = (sentence.get("text") or "").strip()
                is_final = bool(sentence.get("sentence_end", False))
                if text:
                    b_ms = sentence.get("begin_time")
                    e_ms = sentence.get("end_time")
                    start_ms = (
                        self._timeline_mapper.map_to_wav_ms(int(b_ms), self._last_timeline_ms)
                        if b_ms is not None
                        else max(0, self._last_timeline_ms - 1500)
                    )
                    end_ms = (
                        self._timeline_mapper.map_to_wav_ms(int(e_ms), start_ms)
                        if e_ms is not None
                        else self._last_timeline_ms
                    )
                    tk = STTToken(
                        text=text,
                        is_final=is_final,
                        speaker="1",
                        language="mixed",
                        start_ms=start_ms,
                        end_ms=max(start_ms, end_ms),
                    )
                    await self._event_queue.put(STTEvent(kind="tokens", channel=channel, tokens=[tk]))
                if is_final:
                    await self._event_queue.put(STTEvent(kind="endpoint", channel=channel))


async def test_dashscope_asr_connection(config: STTSessionConfig) -> dict[str, Any]:
    if not config.api_key.strip():
        return {"ok": False, "message": "尚未填写阿里云百炼 API Key"}
    ws_url = config.ws_url_override.strip() or DASHSCOPE_WS_URL
    t0 = time.perf_counter()
    try:
        headers = {"Authorization": f"bearer {config.api_key.strip()}"}
        ws_proxy = config.proxy_url.strip() or None
        async with websockets.connect(
            ws_url, additional_headers=headers, open_timeout=12, proxy=ws_proxy
        ) as ws:
            tid = uuid.uuid4().hex
            await ws.send(
                json.dumps(
                    {
                        "header": {"action": "run-task", "task_id": tid, "streaming": "duplex"},
                        "payload": {
                            "task_group": "audio",
                            "task": "asr",
                            "function": "recognition",
                            "model": config.model or "paraformer-realtime-v2",
                            "parameters": {"format": "pcm", "sample_rate": 16000},
                            "input": {},
                        },
                    }
                )
            )
            raw = await asyncio.wait_for(ws.recv(), timeout=5.0)
            data = json.loads(raw) if isinstance(raw, str) else {}
            ev = (data.get("header") or {}).get("event", "")
            ms = int((time.perf_counter() - t0) * 1000)
            if ev == "task-failed":
                return {"ok": False, "latency_ms": ms, "message": f"百炼鉴权/参数失败：{(data.get('header') or {}).get('error_message', raw)}"}
            return {"ok": True, "latency_ms": ms, "message": f"阿里云百炼流式语音引擎连通成功（{ms}ms）"}
    except Exception as exc:
        return {"ok": False, "latency_ms": int((time.perf_counter() - t0) * 1000), "message": f"百炼连接失败：{exc}"}
