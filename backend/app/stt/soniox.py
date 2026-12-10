"""Soniox Real-Time WebSocket (stt-rt-v6) and Async REST (stt-async-v6) providers."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
import websockets

from app.stt.base import (
    AsyncBatchSTTProvider,
    AudioTimelineMapper,
    BatchUtteranceResult,
    FatalSTTError,
    STTEvent,
    STTProvider,
    STTSessionConfig,
    STTToken,
)

logger = logging.getLogger("meeting_ai.stt.soniox")

SONIOX_WS_URL = "wss://stt-rt.soniox.com/transcribe-websocket"
SONIOX_API_BASE = "https://api.soniox.com/v1"


def _build_soniox_context(config: STTSessionConfig) -> dict[str, Any] | None:
    ctx: dict[str, Any] = {}
    general: list[dict[str, str]] = []
    if config.domain.strip():
        general.append({"key": "domain", "value": config.domain.strip()[:120]})
    if config.topic.strip():
        general.append({"key": "topic", "value": config.topic.strip()[:200]})
    if general:
        ctx["general"] = general
    if config.context_text.strip():
        ctx["text"] = config.context_text.strip()[:1500]
    clean_terms = [t.strip() for t in config.terms if t and t.strip()][:200]
    if clean_terms:
        ctx["terms"] = clean_terms
    return ctx or None


class SonioxRealtimeProvider(STTProvider):
    """Soniox stt-rt-v6 WebSocket client with keepalive & exponential backoff auto-reconnect."""

    def __init__(self) -> None:
        self._config: STTSessionConfig | None = None
        self._ws: Any = None
        self._closed = False
        self._connected_evt = asyncio.Event()
        self._event_queue: asyncio.Queue[STTEvent | None] = asyncio.Queue()
        self._audio_queue: asyncio.Queue[tuple[int, bytes] | str | None] = asyncio.Queue(maxsize=400)
        self._runner_task: asyncio.Task | None = None
        self._timeline_mapper = AudioTimelineMapper()
        self._last_timeline_ms = 0
        self.audio_bytes_sent = 0

    async def connect(self, config: STTSessionConfig) -> None:
        self._config = config
        self._closed = False
        self._connected_evt.clear()
        self._runner_task = asyncio.create_task(self._connection_supervisor(), name=f"soniox-{config.channel}")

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

    async def send_keepalive(self) -> None:
        if not self._closed:
            try:
                self._audio_queue.put_nowait(json.dumps({"type": "keepalive"}))
            except asyncio.QueueFull:
                pass

    async def finalize(self) -> None:
        if not self._closed:
            try:
                self._audio_queue.put_nowait(json.dumps({"type": "finalize"}))
            except asyncio.QueueFull:
                pass

    def _drain_audio_queue(self) -> None:
        while True:
            try:
                self._audio_queue.get_nowait()
            except asyncio.QueueEmpty:
                break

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
                await asyncio.wait_for(asyncio.shield(self._runner_task), timeout=0.45)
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

    async def _connection_supervisor(self) -> None:
        assert self._config is not None
        cfg = self._config
        ws_url = cfg.ws_url_override.strip() or SONIOX_WS_URL
        backoff = 1.0

        while not self._closed:
            try:
                await self._event_queue.put(
                    STTEvent(kind="status", channel=cfg.channel, status="connecting", message="正在连接 Soniox 语音引擎...")
                )
                headers = {"Authorization": f"Bearer {cfg.api_key.strip()}"}
                connect_kwargs: dict[str, Any] = {
                    "additional_headers": headers,
                    "open_timeout": 15,
                    "ping_interval": 20,
                    "ping_timeout": 20,
                    "max_size": 4 * 1024 * 1024,
                }
                if cfg.proxy_url.strip():
                    connect_kwargs["proxy"] = cfg.proxy_url.strip()

                async with websockets.connect(ws_url, **connect_kwargs) as ws:
                    self._ws = ws
                    # Flush stale buffered PCM and reset exact piecewise STT->WAV timeline map
                    self._drain_audio_queue()
                    self._timeline_mapper.reset()
                    init_payload: dict[str, Any] = {
                        "api_key": cfg.api_key.strip(),
                        "model": cfg.model or "stt-rt-v6",
                        "audio_format": "pcm_s16le",
                        "sample_rate": 16000,
                        "num_channels": 1,
                        "language_hints": cfg.language_hints or ["zh", "en"],
                        "enable_speaker_diarization": cfg.enable_speaker_diarization,
                        "enable_language_identification": True,
                        "enable_endpoint_detection": cfg.enable_endpoint_detection,
                    }
                    if cfg.enable_realtime_translation:
                        hints_low = {h.lower() for h in (cfg.language_hints or ["zh", "en"])}
                        if "en" in hints_low and "zh" in hints_low:
                            init_payload["translation"] = {
                                "type": "two_way",
                                "language_a": "en",
                                "language_b": "zh",
                            }
                    ctx_obj = _build_soniox_context(cfg)
                    if ctx_obj:
                        init_payload["context"] = ctx_obj

                    await ws.send(json.dumps(init_payload, ensure_ascii=False))
                    self._connected_evt.set()
                    backoff = 1.0
                    logger.info("Soniox WebSocket connected [%s] model=%s", cfg.channel, init_payload["model"])
                    await self._event_queue.put(
                        STTEvent(kind="status", channel=cfg.channel, status="connected", message="Soniox 已连接")
                    )

                    sender = asyncio.create_task(self._send_loop(ws))
                    receiver = asyncio.create_task(self._recv_loop(ws, cfg.channel))
                    try:
                        done, pending = await asyncio.wait(
                            {sender, receiver},
                            return_when=asyncio.FIRST_COMPLETED,
                        )
                        for task in pending:
                            task.cancel()
                        await asyncio.gather(*pending, return_exceptions=True)
                        for task in done:
                            if not task.cancelled():
                                exc = task.exception()
                                if exc and not isinstance(exc, asyncio.CancelledError):
                                    raise exc
                    finally:
                        for task in (sender, receiver):
                            if not task.done():
                                task.cancel()
                        await asyncio.gather(sender, receiver, return_exceptions=True)

            except asyncio.CancelledError:
                break
            except FatalSTTError as exc:
                logger.error("Soniox [%s] fatal error (stopping reconnect): %s", cfg.channel, exc)
                break
            except Exception as exc:
                if self._closed:
                    break
                status_code = getattr(getattr(exc, "response", None), "status_code", None)
                if status_code in (400, 401, 402, 403, 404):
                    await self._event_queue.put(
                        STTEvent(kind="error", channel=cfg.channel, message=f"Soniox 鉴权或配额错误 (HTTP {status_code})：{str(exc)[:140]}")
                    )
                    break
                logger.warning("Soniox [%s] disconnected: %s; retrying in %.1fs", cfg.channel, exc, backoff)
                await self._event_queue.put(
                    STTEvent(
                        kind="status",
                        channel=cfg.channel,
                        status="reconnecting",
                        message=f"Soniox 断开重连中（{backoff:.0f}s）：{str(exc)[:120]}",
                    )
                )
                await asyncio.sleep(backoff)
                backoff = min(15.0, backoff * 2.0)
            finally:
                self._ws = None
                self._connected_evt.clear()

        await self._event_queue.put(
            STTEvent(kind="status", channel=cfg.channel, status="closed", message="STT 连接已关闭")
        )

    async def _send_loop(self, ws: Any) -> None:
        """Send queued PCM/control frames; emit keepalive every 5s during silence (Soniox idle timeout is 20s)."""
        try:
            while not self._closed:
                try:
                    item = await asyncio.wait_for(self._audio_queue.get(), timeout=5.0)
                except asyncio.TimeoutError:
                    await ws.send(json.dumps({"type": "keepalive"}))
                    continue
                if item is None:
                    try:
                        await ws.send(b"")  # graceful EOF signal
                    except Exception:
                        pass
                    return
                if isinstance(item, tuple):
                    wav_start_ms, pcm_bytes = item
                    self._timeline_mapper.record_sent(wav_start_ms, len(pcm_bytes))
                    self.audio_bytes_sent += len(pcm_bytes)
                    await ws.send(pcm_bytes)
                else:
                    await ws.send(item)
        except websockets.exceptions.ConnectionClosedOK:
            return
        except websockets.exceptions.ConnectionClosed:
            if self._closed:
                return
            raise

    async def _recv_loop(self, ws: Any, channel: str) -> None:
        async for raw_msg in ws:
            if isinstance(raw_msg, bytes):
                continue
            try:
                payload = json.loads(raw_msg)
            except json.JSONDecodeError:
                continue

            if payload.get("error_code") or payload.get("error_message"):
                err_code = payload.get("error_code")
                err_msg = payload.get("error_message") or str(payload)
                if err_code == 408 or "timeout" in str(err_msg).lower():
                    # Transient idle/network timeout: reconnect quietly without spamming red error toasts
                    logger.warning("Soniox [%s] transient timeout (%s): %s; reconnecting", channel, err_code, err_msg)
                    raise RuntimeError(f"transient_timeout: {err_msg}")
                await self._event_queue.put(
                    STTEvent(kind="error", channel=channel, message=f"Soniox 错误：{err_msg}")
                )
                if err_code in (400, 401, 402, 403, 404):
                    raise FatalSTTError(f"({err_code}) {err_msg}")
                raise RuntimeError(err_msg)

            raw_tokens = payload.get("tokens") or []
            parsed_tokens: list[STTToken] = []
            hit_endpoint = False

            for tk in raw_tokens:
                txt = str(tk.get("text", ""))
                if not txt:
                    continue
                if txt in ("<end>", "<fin>"):
                    hit_endpoint = True
                    continue
                is_trans = tk.get("translation_status") == "translation"
                # Keep empty speaker on translation tokens so Coalescer matches active Speaker 2..N
                raw_spk = tk.get("speaker")
                speaker = str(raw_spk) if raw_spk not in (None, "") else ("" if is_trans else "1")
                lang = str(tk.get("language") or "en")
                src_lang = str(tk.get("source_language") or "")
                raw_start = tk.get("start_ms")
                raw_end = tk.get("end_ms")
                if raw_start is not None:
                    stt_s = int(raw_start)
                    stt_e = int(raw_end) if raw_end is not None else stt_s
                    start_ms, end_ms = self._timeline_mapper.map_span_to_wav_ms(
                        stt_s, stt_e, fallback_wav_ms=self._last_timeline_ms
                    )
                else:
                    # Never zero-out missing start_ms (prevents 00:00 jumps and false duration ceiling hits)
                    start_ms = self._last_timeline_ms if (not is_trans and self._last_timeline_ms > 0) else -1
                    end_ms = start_ms
                parsed_tokens.append(
                    STTToken(
                        text=txt,
                        is_final=bool(tk.get("is_final", False)),
                        speaker=speaker,
                        language=lang,
                        start_ms=start_ms,
                        end_ms=end_ms,
                        confidence=float(tk.get("confidence") or 1.0),
                        is_subword=True,
                        is_translation=is_trans,
                        source_language=src_lang,
                    )
                )

            if parsed_tokens:
                await self._event_queue.put(
                    STTEvent(kind="tokens", channel=channel, tokens=parsed_tokens)
                )
            if hit_endpoint:
                await self._event_queue.put(STTEvent(kind="endpoint", channel=channel))
            if payload.get("finished"):
                return


class SonioxAsyncProvider(AsyncBatchSTTProvider):
    """Soniox stt-async-v6 REST API for offline re-transcription & imported audio files."""

    async def transcribe_file(
        self, file_path: Path, config: STTSessionConfig
    ) -> list[BatchUtteranceResult]:
        base = config.api_base_override.strip().rstrip("/") or SONIOX_API_BASE
        headers = {"Authorization": f"Bearer {config.api_key.strip()}"}
        proxy = config.proxy_url.strip() or None

        async with httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=20.0), proxy=proxy) as client:
            # 1. Upload audio file off the event loop
            file_bytes = await asyncio.to_thread(file_path.read_bytes)
            files = {"file": (file_path.name, file_bytes, "audio/wav")}
            r_up = await client.post(f"{base}/files", headers=headers, files=files)
            if r_up.status_code >= 400:
                raise RuntimeError(f"Soniox 文件上传失败 (HTTP {r_up.status_code})：{r_up.text[:240]}")
            file_id = r_up.json().get("id")
            if not file_id:
                raise RuntimeError("Soniox 文件上传响应缺少 file id")

            transcription_id: str | None = None
            try:
                # 2. Create async transcription job
                job_payload: dict[str, Any] = {
                    "model": config.async_model or "stt-async-v6",
                    "file_id": file_id,
                    "language_hints": config.language_hints or ["zh", "en"],
                    "enable_speaker_diarization": config.enable_speaker_diarization,
                    "enable_language_identification": True,
                }
                ctx_obj = _build_soniox_context(config)
                if ctx_obj:
                    job_payload["context"] = ctx_obj

                r_job = await client.post(
                    f"{base}/transcriptions",
                    headers={**headers, "Content-Type": "application/json"},
                    json=job_payload,
                )
                if r_job.status_code >= 400:
                    raise RuntimeError(f"创建离线转写任务失败 (HTTP {r_job.status_code})：{r_job.text[:240]}")
                transcription_id = r_job.json().get("id")

                # 3. Poll until completed
                deadline = time.monotonic() + 300.0
                while time.monotonic() < deadline:
                    r_stat = await client.get(f"{base}/transcriptions/{transcription_id}", headers=headers)
                    if r_stat.status_code >= 400:
                        raise RuntimeError(f"轮询转写状态失败：{r_stat.text[:200]}")
                    st = r_stat.json()
                    status = st.get("status", "")
                    if status == "completed":
                        break
                    if status == "error":
                        raise RuntimeError(f"Soniox 离线转写失败：{st.get('error_message', '未知错误')}")
                    await asyncio.sleep(1.5)
                else:
                    raise RuntimeError("Soniox 离线转写超时（> 5 分钟）")

                # 4. Fetch transcript tokens
                r_tr = await client.get(
                    f"{base}/transcriptions/{transcription_id}/transcript", headers=headers
                )
                if r_tr.status_code >= 400:
                    raise RuntimeError(f"获取离线转写结果失败：{r_tr.text[:200]}")
                tr_data = r_tr.json()
                return _group_tokens_to_utterances(tr_data.get("tokens") or [])
            finally:
                # Clean up remote file and transcription record for privacy
                if transcription_id:
                    try:
                        await client.delete(f"{base}/transcriptions/{transcription_id}", headers=headers)
                    except Exception:
                        pass
                try:
                    await client.delete(f"{base}/files/{file_id}", headers=headers)
                except Exception:
                    pass


def _group_tokens_to_utterances(tokens: list[dict[str, Any]]) -> list[BatchUtteranceResult]:
    """Group word-level tokens into speaker-coherent, bounded sentence utterances."""
    from app.pipeline.coalescer import _detect_dominant_language

    results: list[BatchUtteranceResult] = []
    cur_spk: str | None = None
    cur_lang = "en"
    cur_texts: list[str] = []
    cur_start = 0
    cur_end = 0

    def flush() -> None:
        nonlocal cur_texts
        text = "".join(cur_texts).strip()
        if text:
            results.append(
                BatchUtteranceResult(
                    speaker_label=cur_spk or "1",
                    language=_detect_dominant_language(text, cur_lang),
                    text=text,
                    start_ms=cur_start,
                    end_ms=cur_end,
                )
            )
        cur_texts = []

    for tk in tokens:
        txt = str(tk.get("text", ""))
        if not txt or txt in ("<end>", "<fin>"):
            continue
        spk = str(tk.get("speaker") or "1")
        lang = str(tk.get("language") or "en")
        s_ms = int(tk.get("start_ms") or cur_end)
        e_ms = int(tk.get("end_ms") or s_ms)

        gap = s_ms - cur_end if cur_texts else 0
        prev_txt = "".join(cur_texts).strip()
        ends_sentence = bool(prev_txt) and prev_txt[-1] in ".?!。？！"
        dur_ms = max(0, cur_end - cur_start) if cur_texts else 0

        if cur_texts and (
            spk != cur_spk
            or gap > 2200
            or (ends_sentence and (len(prev_txt) > 120 or dur_ms >= 12000))
            or len(prev_txt) >= 280
            or dur_ms >= 25000
        ):
            flush()

        if not cur_texts:
            cur_spk = spk
            cur_lang = lang
            cur_start = s_ms
        cur_end = max(cur_end, e_ms)
        cur_texts.append(txt)

    flush()
    return results


async def test_soniox_connection(config: STTSessionConfig) -> dict[str, Any]:
    """Quick connectivity & auth test against Soniox WebSocket API."""
    if not config.api_key.strip():
        return {"ok": False, "message": "尚未填写 Soniox API Key"}
    ws_url = config.ws_url_override.strip() or SONIOX_WS_URL
    t0 = time.perf_counter()
    try:
        connect_kwargs: dict[str, Any] = {
            "additional_headers": {"Authorization": f"Bearer {config.api_key.strip()}"},
            "open_timeout": 12,
        }
        if config.proxy_url.strip():
            connect_kwargs["proxy"] = config.proxy_url.strip()

        async with websockets.connect(ws_url, **connect_kwargs) as ws:
            await ws.send(
                json.dumps(
                    {
                        "api_key": config.api_key.strip(),
                        "model": config.model or "stt-rt-v6",
                        "audio_format": "pcm_s16le",
                        "sample_rate": 16000,
                        "num_channels": 1,
                        "language_hints": ["zh", "en"],
                    }
                )
            )
            # Send 100ms silent PCM + EOF so Soniox validates real balance/quota (e.g. 402) too
            await ws.send(b"\x00" * 3200)
            await ws.send("")
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=4.0)
                if isinstance(raw, str):
                    data = json.loads(raw)
                    if data.get("error_code") or data.get("error_message"):
                        return {
                            "ok": False,
                            "latency_ms": int((time.perf_counter() - t0) * 1000),
                            "message": f"Soniox 返回错误 ({data.get('error_code', '')})：{data.get('error_message', raw)}",
                        }
            except asyncio.TimeoutError:
                pass
        ms = int((time.perf_counter() - t0) * 1000)
        return {
            "ok": True,
            "latency_ms": ms,
            "message": f"Soniox WebSocket 握手与鉴权成功（{ms}ms，模型：{config.model or 'stt-rt-v6'}）",
        }
    except Exception as exc:
        ms = int((time.perf_counter() - t0) * 1000)
        return {
            "ok": False,
            "latency_ms": ms,
            "message": f"Soniox 连接失败（请检查 Key 与代理设置）：{exc}",
        }
