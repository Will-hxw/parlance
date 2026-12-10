"""Meeting lifecycle session orchestrator & WebSocket broadcast hub."""

from __future__ import annotations

import asyncio
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import WebSocket

from app.audio.capture import AudioChunkPacket, DualAudioCaptureEngine
from app.audio.echo_guard import EnergyVADGate
from app.audio.recorder import MeetingAudioRecorder
from app.config import RECORDINGS_DIR, SettingsManager
from app.context.memory import ContextAssembler
from app.db.repository import MeetingRepository
from app.llm.router import LLMRouter
from app.pipeline.advisor import MeetingAdvisorEngine
from app.pipeline.coalescer import CoalescedUtterance, UtteranceCoalescer
from app.pipeline.refiner import RefinementQueue
from app.pipeline.relistener import AudioRelistener
from app.pipeline.reviewer import MeetingReviewer
from app.stt.assemblyai import AssemblyAIRealtimeProvider
from app.stt.base import STTEvent, STTProvider, STTSessionConfig
from app.stt.dashscope_asr import DashScopeRealtimeProvider
from app.stt.file_importer import convert_audio_to_16k_wav
from app.stt.mock_rehearsal import (
    REHEARSAL_CONTEXT_SEED,
    REHEARSAL_SCRIPT,
    generate_synthetic_rehearsal_wav,
)
from app.stt.soniox import SonioxAsyncProvider, SonioxRealtimeProvider

logger = logging.getLogger("meeting_ai.session")


class WebSocketHub:
    """Manages active WebSocket subscribers per meeting_id."""

    def __init__(self) -> None:
        self._clients: dict[str, set[WebSocket]] = {}

    async def register(self, meeting_id: str, ws: WebSocket) -> None:
        await ws.accept()
        self._clients.setdefault(meeting_id, set()).add(ws)

    def unregister(self, meeting_id: str, ws: WebSocket) -> None:
        conns = self._clients.get(meeting_id)
        if conns:
            conns.discard(ws)
            if not conns:
                self._clients.pop(meeting_id, None)

    async def broadcast(self, meeting_id: str, payload: dict[str, Any]) -> None:
        conns = list(self._clients.get(meeting_id) or [])
        if not conns:
            return
        envelope = payload if "meeting_id" in payload else {**payload, "meeting_id": meeting_id}

        async def _send_one(ws: WebSocket) -> WebSocket | None:
            try:
                await asyncio.wait_for(ws.send_json(envelope), timeout=2.0)
                return None
            except Exception:
                return ws

        results = await asyncio.gather(*(_send_one(ws) for ws in conns), return_exceptions=True)
        for res in results:
            if isinstance(res, WebSocket):
                self.unregister(meeting_id, res)


class ActiveRecordingSession:
    """Encapsulates all live resources for an actively recording meeting."""

    def __init__(
        self,
        meeting_id: str,
        manager: "MeetingSessionManager",
    ) -> None:
        self.meeting_id = meeting_id
        self.manager = manager
        self.loop = asyncio.get_running_loop()
        self.mode = "dual"
        self.paused = False

        pipe = manager.settings_mgr.current.pipeline
        self.coalescer = UtteranceCoalescer(
            sentence_pause_sec=pipe.coalesce_sentence_pause_sec,
            incomplete_pause_sec=pipe.coalesce_incomplete_pause_sec,
            max_words=pipe.coalesce_max_words,
            max_chars=pipe.coalesce_max_chars,
            max_duration_sec=pipe.coalesce_max_duration_sec,
        )
        self.recorder = MeetingAudioRecorder(meeting_id, manager.repo)
        self.capture = DualAudioCaptureEngine(
            loop=self.loop,
            on_packet=self._on_audio_packet,
            on_notice=self._on_audio_notice,
        )
        self._stt_providers: dict[str, STTProvider] = {}
        self._stt_tasks: list[asyncio.Task] = []
        self._bg_tasks: set[asyncio.Task] = set()
        self._vad_gates: dict[str, EnergyVADGate] = {}
        self._poll_task: asyncio.Task | None = None
        self._level_task: asyncio.Task | None = None
        self._speaker_cache: dict[tuple[str, str], dict[str, Any]] = {}
        self._mic_level = 0.0
        self._sys_level = 0.0
        self._last_echo_hint = 0.0
        self._connection_status: dict[str, str] = {}
        self._started_mono = time.monotonic()
        self._base_duration_sec = 0

        # Auto-advisor & auto-digest trackers
        self._expert_word_acc = 0
        self._expert_utt_ids: list[str] = []
        self._last_advisor_mono = 0.0
        self._utts_since_digest = 0
        self._last_digest_mono = time.monotonic()

    def _spawn_bg(self, coro: Any) -> asyncio.Task:
        t = asyncio.create_task(coro)
        self._bg_tasks.add(t)
        t.add_done_callback(self._bg_tasks.discard)
        return t

    @property
    def elapsed_duration_sec(self) -> int:
        if self.paused:
            return self._base_duration_sec
        return self._base_duration_sec + max(0, int(time.monotonic() - self._started_mono))

    async def start(
        self,
        *,
        mode: str,
        mic_device_index: int | None,
        system_device_index: int | None,
        echo_guard_enabled: bool,
    ) -> dict[str, Any]:
        self.mode = mode
        self.coalescer.map_mic_single_speaker = mode == "dual"
        meeting = self.manager.repo.get_meeting(self.meeting_id) or {}
        self._base_duration_sec = int(meeting.get("duration_sec") or 0)
        initial_ms = max(
            self._base_duration_sec * 1000,
            self.manager.repo.get_max_audio_end_ms(self.meeting_id),
        )
        self._started_mono = time.monotonic()

        try:
            # Start local lossless WAV backup tracks
            if mode in ("mic", "dual"):
                self.recorder.start_channel("mic", initial_ms)
            if mode in ("system", "dual"):
                self.recorder.start_channel("system", initial_ms)

            # Open Windows dual-channel PyAudioWPatch capture off the event loop
            active_devices = await asyncio.to_thread(
                self.capture.start,
                mode=mode,
                mic_device_index=mic_device_index,
                system_device_index=system_device_index,
                echo_guard_enabled=echo_guard_enabled,
                initial_timeline_ms=initial_ms,
            )

            # Connect STT stream(s)
            stt_settings = self.manager.settings_mgr.current.stt
            pipe = self.manager.settings_mgr.current.pipeline
            ctx = self.manager.assembler.assemble(self.meeting_id, recent_limit=2)

            channels_to_open: list[str] = []
            if mode in ("mic", "dual"):
                channels_to_open.append("mic")
            if mode in ("system", "dual"):
                channels_to_open.append("system")

            for ch in channels_to_open:
                self._vad_gates[ch] = EnergyVADGate(
                    threshold=pipe.vad_energy_threshold,
                    hold_sec=pipe.vad_silence_hold_sec,
                )
                if stt_settings.provider == "mock" or not stt_settings.api_key.strip():
                    self._connection_status[ch] = "offline_backup_only"
                    continue

                provider = self._create_stt_provider(stt_settings.provider)
                stt_cfg = STTSessionConfig(
                    api_key=stt_settings.api_key,
                    channel=ch,
                    model=stt_settings.rt_model,
                    async_model=stt_settings.async_model,
                    language_hints=stt_settings.language_hints,
                    enable_speaker_diarization=(
                        stt_settings.enable_speaker_diarization
                        and not (mode == "dual" and ch == "mic")
                    ),
                    enable_endpoint_detection=stt_settings.enable_endpoint_detection,
                    topic=meeting.get("topic", ""),
                    domain=meeting.get("domain", ""),
                    context_text=ctx.stt_context_text,
                    terms=ctx.glossary_terms_plain,
                    proxy_url=self.manager.settings_mgr.current.proxy_url,
                    ws_url_override=stt_settings.ws_url_override,
                    api_base_override=stt_settings.api_base_override,
                )
                await provider.connect(stt_cfg)
                self._stt_providers[ch] = provider
                self._stt_tasks.append(
                    asyncio.create_task(self._consume_stt_events(ch, provider), name=f"stt-evt-{ch}")
                )

            self._poll_task = asyncio.create_task(self._periodic_housekeeping(), name="session-poll")
            self._level_task = asyncio.create_task(self._level_broadcast_loop(), name="session-levels")
        except Exception:
            # Roll back partial resources cleanly on startup failure
            try:
                await asyncio.to_thread(self.capture.stop)
            except Exception:
                pass
            for p in list(self._stt_providers.values()):
                try:
                    await p.close()
                except Exception:
                    pass
            self._stt_providers.clear()
            for t in self._stt_tasks:
                t.cancel()
            await asyncio.gather(*self._stt_tasks, return_exceptions=True)
            self._stt_tasks.clear()
            self.recorder.stop_all()
            raise

        now_iso = datetime.now(timezone.utc).isoformat()
        self.manager.repo.update_meeting(
            self.meeting_id,
            status="recording",
            audio_mode=mode,
            echo_guard_enabled=echo_guard_enabled,
            started_at=meeting.get("started_at") or now_iso,
            recording_epoch_ms=int(time.time() * 1000) - initial_ms,
        )

        if not self._stt_providers:
            await self.manager.broadcast(
                self.meeting_id,
                {
                    "type": "system_notice",
                    "level": "warning",
                    "message": "尚未配置 STT API Key，当前正在静默本地无损录制 WAV，配置 Key 后将实时转写。",
                },
            )

        await self._broadcast_connection_status()
        return {"active_devices": active_devices, "connection_status": self._connection_status}

    def _create_stt_provider(self, provider_name: str) -> STTProvider:
        if provider_name == "assemblyai":
            return AssemblyAIRealtimeProvider()
        if provider_name == "dashscope":
            return DashScopeRealtimeProvider()
        return SonioxRealtimeProvider()

    def _on_audio_packet(self, pkt: AudioChunkPacket) -> None:
        if self.paused:
            return
        # Always write unmodified raw audio to crash-safe local WAV backup
        self.recorder.write(pkt.channel, pkt.raw_pcm16_bytes)

        if pkt.channel == "mic":
            self._mic_level = pkt.level
        else:
            self._sys_level = pkt.level

        # Warn gently if speaker echo risk detected while echo guard is off
        now = time.monotonic()
        if pkt.echo_risk and not self.capture.echo_guard_enabled and now - self._last_echo_hint > 45.0:
            self._last_echo_hint = now
            self._spawn_bg(
                self.manager.broadcast(
                    self.meeting_id,
                    {
                        "type": "system_notice",
                        "level": "warning",
                        "message": "检测到扬声器外放可能窜入麦克风，建议佩戴耳机或开启顶栏「外放防回声」开关。",
                    },
                )
            )

        # Forward to STT synchronously (strict frame order, zero redundant asyncio.Task churn)
        provider = self._stt_providers.get(pkt.channel)
        gate = self._vad_gates.get(pkt.channel)
        if provider and gate:
            chunks_to_send, _just_went_silent = gate.feed(pkt.pcm_f32, pkt.pcm16_bytes)
            for chunk in chunks_to_send:
                provider.enqueue_audio(chunk, timeline_ms=pkt.timeline_ms)

    async def _level_broadcast_loop(self) -> None:
        """Dedicated ~15fps audio meter broadcaster decoupled from audio packet callbacks."""
        last_sent: tuple[float, float, int] | None = None
        try:
            while True:
                await asyncio.sleep(0.068)
                mic_lv = 0.0 if self.paused else round(self._mic_level, 3)
                sys_lv = 0.0 if self.paused else round(self._sys_level, 3)
                dur_sec = self.elapsed_duration_sec
                cur = (mic_lv, sys_lv, dur_sec)
                if cur == last_sent:
                    continue
                last_sent = cur
                await self.manager.broadcast(
                    self.meeting_id,
                    {
                        "type": "audio_levels",
                        "mic_level": mic_lv,
                        "system_level": sys_lv,
                        "recording_sec": dur_sec,
                    },
                )
        except asyncio.CancelledError:
            pass

    def _on_audio_notice(self, message: str) -> None:
        self._spawn_bg(
            self.manager.broadcast(
                self.meeting_id,
                {"type": "system_notice", "level": "info", "message": message},
            )
        )

    async def _consume_stt_events(self, channel: str, provider: STTProvider) -> None:
        try:
            async for evt in provider.events():
                await self._handle_stt_event(evt)
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("STT event consumer failed on channel %s", channel)

    async def _handle_stt_event(self, evt: STTEvent) -> None:
        if evt.kind == "status":
            self._connection_status[evt.channel] = evt.status
            await self._broadcast_connection_status(evt.message)
        elif evt.kind == "error":
            self._connection_status[evt.channel] = "error"
            await self._broadcast_connection_status(evt.message)
            await self.manager.broadcast(
                self.meeting_id,
                {"type": "system_notice", "level": "error", "message": evt.message},
            )
        elif evt.kind == "tokens":
            flushed, draft = self.coalescer.ingest_tokens(evt.channel, evt.tokens)
            for item in flushed:
                await self._commit_coalesced(item)
            if draft:
                cache_key = (draft["channel"], draft["speaker_label"])
                speaker = self._speaker_cache.get(cache_key)
                if speaker is None:
                    speaker, is_new = self.manager.repo.get_or_create_speaker(
                        self.meeting_id, draft["channel"], draft["speaker_label"]
                    )
                    self._speaker_cache[cache_key] = speaker
                    if is_new:
                        await self.manager.broadcast(
                            self.meeting_id, {"type": "speaker_updated", "speaker": speaker}
                        )
                await self.manager.broadcast(
                    self.meeting_id,
                    {
                        "type": "utterance_draft",
                        "channel": draft["channel"],
                        "speaker_id": speaker["id"],
                        "raw_text": draft["raw_text"],
                        "start_ms": draft["start_ms"],
                        "language": draft["language"],
                    },
                )
        elif evt.kind == "endpoint":
            flushed = self.coalescer.mark_endpoint(evt.channel)
            for item in flushed:
                await self._commit_coalesced(item)
            if flushed:
                await self.manager.broadcast(
                    self.meeting_id, {"type": "utterance_draft", "channel": evt.channel, "raw_text": ""}
                )

    async def _commit_coalesced(self, item: CoalescedUtterance) -> None:
        speaker, is_new = self.manager.repo.get_or_create_speaker(
            self.meeting_id, item.channel, item.speaker_label
        )
        if is_new:
            await self.manager.broadcast(
                self.meeting_id, {"type": "speaker_updated", "speaker": speaker}
            )
        utt = self.manager.repo.create_utterance(
            meeting_id=self.meeting_id,
            speaker_id=speaker["id"],
            channel=item.channel,
            start_ms=item.start_ms,
            end_ms=item.end_ms,
            raw_asr_text=item.text,
            language=item.language,
            status="queued",
        )
        await self.manager.broadcast(
            self.meeting_id,
            {"type": "utterance_created", "utterance": utt, "speaker": speaker},
        )
        await self.manager.broadcast(
            self.meeting_id, {"type": "utterance_draft", "channel": item.channel, "raw_text": ""}
        )
        await self.manager.refiner.enqueue(self.meeting_id, utt["id"])

        # Track triggers for auto-advisor & auto-digest
        self._utts_since_digest += 1
        pipe = self.manager.settings_mgr.current.pipeline
        if speaker.get("role") == "expert" or item.channel == "system":
            words = len(item.text.split()) + len(item.text) // 4
            self._expert_word_acc += words
            self._expert_utt_ids.append(utt["id"])
            now = time.monotonic()
            if (
                pipe.advisor_auto_push
                and self._expert_word_acc >= pipe.advisor_min_words
                and (now - self._last_advisor_mono) >= pipe.advisor_cooldown_sec
            ):
                ids_copy = list(self._expert_utt_ids[-6:])
                self._expert_word_acc = 0
                self._expert_utt_ids.clear()
                self._last_advisor_mono = now
                self._spawn_bg(self._delayed_auto_advisor(ids_copy))

        now = time.monotonic()
        if (
            self._utts_since_digest >= pipe.digest_interval_utterances
            or (self._utts_since_digest >= 4 and (now - self._last_digest_mono) >= pipe.digest_interval_sec)
        ):
            self._utts_since_digest = 0
            self._last_digest_mono = now
            self._spawn_bg(self._safe_refresh_digest())

    async def _delayed_auto_advisor(self, utterance_ids: list[str]) -> None:
        # Poll cleanly up to 12s until target utterances finish Stage-2 refinement
        deadline = time.monotonic() + 12.0
        while time.monotonic() < deadline:
            pending = False
            for uid in utterance_ids:
                u = self.manager.repo.get_utterance(uid)
                if u and u.get("status") in ("queued", "refining"):
                    pending = True
                    break
            if not pending:
                break
            await asyncio.sleep(0.6)
        try:
            await self.manager.advisor.generate_advisor_card(
                self.meeting_id, trigger_type="auto", utterance_ids=utterance_ids
            )
        except Exception as exc:
            logger.warning("Auto advisor card failed: %s", exc)

    async def _safe_refresh_digest(self) -> None:
        await asyncio.sleep(3.0)
        try:
            await self.manager.advisor.refresh_live_digest(self.meeting_id)
        except Exception as exc:
            logger.warning("Auto digest refresh failed: %s", exc)

    async def _periodic_housekeeping(self) -> None:
        last_db_sync = time.monotonic()
        try:
            while True:
                await asyncio.sleep(0.35)
                if not self.paused:
                    for item in self.coalescer.poll_timeouts():
                        await self._commit_coalesced(item)
                now = time.monotonic()
                if now - last_db_sync >= 10.0:
                    last_db_sync = now
                    self.recorder.flush_all()
                    if not self.paused:
                        self.manager.repo.update_meeting(
                            self.meeting_id, duration_sec=self.elapsed_duration_sec
                        )
        except asyncio.CancelledError:
            pass

    async def pause(self) -> None:
        if self.paused:
            return
        self.paused = True
        self.capture.pause()
        dur_sec = self._base_duration_sec + max(0, int(time.monotonic() - self._started_mono))
        self._base_duration_sec = dur_sec
        self._started_mono = time.monotonic()
        for item in self.coalescer.flush_all():
            await self._commit_coalesced(item)
        for p in self._stt_providers.values():
            await p.finalize()
        self.recorder.flush_all()
        self.manager.repo.update_meeting(self.meeting_id, status="paused", duration_sec=dur_sec)

    async def resume(self) -> None:
        if not self.paused:
            return
        self.paused = False
        self._started_mono = time.monotonic()
        self.capture.resume()
        self.manager.repo.update_meeting(self.meeting_id, status="recording")

    def set_echo_guard(self, enabled: bool) -> None:
        self.capture.set_echo_guard(enabled)
        self.manager.repo.update_meeting(self.meeting_id, echo_guard_enabled=enabled)

    async def stop(self) -> None:
        await asyncio.to_thread(self.capture.stop)
        for t in (self._poll_task, self._level_task):
            if t:
                t.cancel()
        await asyncio.gather(
            *(t for t in (self._poll_task, self._level_task) if t),
            return_exceptions=True,
        )
        self._poll_task = None
        self._level_task = None

        for item in self.coalescer.flush_all():
            await self._commit_coalesced(item)
        for p in self._stt_providers.values():
            try:
                await p.finalize()
            except Exception:
                pass
        for p in self._stt_providers.values():
            try:
                await p.close()
            except Exception:
                pass
        for t in self._stt_tasks:
            t.cancel()
        await asyncio.gather(*self._stt_tasks, return_exceptions=True)
        self._stt_tasks.clear()

        for t in list(self._bg_tasks):
            t.cancel()
        if self._bg_tasks:
            await asyncio.gather(*list(self._bg_tasks), return_exceptions=True)
            self._bg_tasks.clear()

        self.recorder.stop_all()

        dur_sec = self.elapsed_duration_sec
        self.manager.repo.update_meeting(
            self.meeting_id,
            status="ended",
            ended_at=datetime.now(timezone.utc).isoformat(),
            duration_sec=dur_sec,
        )
        self._connection_status = {k: "closed" for k in self._connection_status}
        await self._broadcast_connection_status("录音已结束")

    async def _broadcast_connection_status(self, detail: str = "") -> None:
        await self.manager.broadcast(
            self.meeting_id,
            {
                "type": "connection_status",
                "channels": dict(self._connection_status),
                "detail": detail,
            },
        )


class MeetingSessionManager:
    """Singleton application coordinator tying DB, audio, STT, refinement, advisor, and rehearsal together."""

    def __init__(self, repo: MeetingRepository, settings_mgr: SettingsManager) -> None:
        self.repo = repo
        self.settings_mgr = settings_mgr
        self.ws_hub = WebSocketHub()
        self.llm_router = LLMRouter(settings_mgr)
        self.assembler = ContextAssembler(repo)
        self.refiner = RefinementQueue(
            repo=repo,
            llm_router=self.llm_router,
            assembler=self.assembler,
            broadcast=self.broadcast,
            concurrency=settings_mgr.current.pipeline.refine_concurrency,
        )
        self.relistener = AudioRelistener(
            repo=repo,
            llm_router=self.llm_router,
            assembler=self.assembler,
            settings_mgr=settings_mgr,
            broadcast=self.broadcast,
        )
        self.advisor = MeetingAdvisorEngine(
            repo=repo,
            llm_router=self.llm_router,
            assembler=self.assembler,
            broadcast=self.broadcast,
        )
        self.reviewer = MeetingReviewer(
            repo=repo, llm_router=self.llm_router, assembler=self.assembler
        )
        self._active_session: ActiveRecordingSession | None = None
        self._session_lock = asyncio.Lock()
        self._rehearsal_tasks: dict[str, asyncio.Task] = {}

    async def broadcast(self, meeting_id: str, payload: dict[str, Any]) -> None:
        await self.ws_hub.broadcast(meeting_id, payload)

    async def start_recording(
        self,
        meeting_id: str,
        *,
        mode: str = "dual",
        mic_device_index: int | None = None,
        system_device_index: int | None = None,
        echo_guard_enabled: bool = False,
    ) -> dict[str, Any]:
        async with self._session_lock:
            return await self._start_recording_unlocked(
                meeting_id,
                mode=mode,
                mic_device_index=mic_device_index,
                system_device_index=system_device_index,
                echo_guard_enabled=echo_guard_enabled,
            )

    async def _start_recording_unlocked(
        self,
        meeting_id: str,
        *,
        mode: str = "dual",
        mic_device_index: int | None = None,
        system_device_index: int | None = None,
        echo_guard_enabled: bool = False,
    ) -> dict[str, Any]:
        if self._active_session is not None:
            await self._active_session.stop()
            self._active_session = None
        session = ActiveRecordingSession(meeting_id, self)
        res = await session.start(
            mode=mode,
            mic_device_index=mic_device_index,
            system_device_index=system_device_index,
            echo_guard_enabled=echo_guard_enabled,
        )
        self._active_session = session
        return res

    async def pause_recording(self, meeting_id: str) -> None:
        async with self._session_lock:
            if self._active_session and self._active_session.meeting_id == meeting_id:
                await self._active_session.pause()
            else:
                m = self.repo.get_meeting(meeting_id)
                if m and m.get("status") == "recording":
                    self.repo.update_meeting(meeting_id, status="paused")

    async def resume_recording(self, meeting_id: str) -> None:
        async with self._session_lock:
            if self._active_session and self._active_session.meeting_id == meeting_id:
                await self._active_session.resume()
            else:
                m = self.repo.get_meeting(meeting_id)
                if m:
                    prefs = self.settings_mgr.current.audio
                    await self._start_recording_unlocked(
                        meeting_id,
                        mode=m.get("audio_mode") or prefs.default_mode or "dual",
                        mic_device_index=prefs.mic_device_index,
                        system_device_index=prefs.system_device_index,
                        echo_guard_enabled=bool(m.get("echo_guard_enabled", prefs.echo_guard_enabled)),
                    )

    async def stop_recording(self, meeting_id: str) -> None:
        async with self._session_lock:
            if self._active_session and self._active_session.meeting_id == meeting_id:
                await self._active_session.stop()
                self._active_session = None
            else:
                m = self.repo.get_meeting(meeting_id)
                if m and m.get("status") in ("recording", "paused"):
                    self.repo.update_meeting(
                        meeting_id,
                        status="ended",
                        ended_at=datetime.now(timezone.utc).isoformat(),
                    )

    async def cancel_meeting_tasks(self, meeting_id: str) -> None:
        """Stop recording & cancel any background rehearsal before deleting a meeting."""
        await self.stop_recording(meeting_id)
        t = self._rehearsal_tasks.pop(meeting_id, None)
        if t and not t.done():
            t.cancel()
            try:
                await t
            except (asyncio.CancelledError, Exception):
                pass

    def set_echo_guard(self, meeting_id: str, enabled: bool) -> None:
        if self._active_session and self._active_session.meeting_id == meeting_id:
            self._active_session.set_echo_guard(enabled)
        else:
            self.repo.update_meeting(meeting_id, echo_guard_enabled=enabled)

    async def start_mock_rehearsal(self, meeting_id: str, fast: bool = False) -> dict[str, Any]:
        """Run full end-to-end 4-speaker accented bilingual rehearsal with synthetic WAV backing."""
        if meeting_id in self._rehearsal_tasks and not self._rehearsal_tasks[meeting_id].done():
            return {"started": False, "message": "当前会议已有模拟彩排正在运行"}

        # Seed context metadata & glossary if empty so homophone correction can be verified immediately
        meeting = self.repo.get_meeting(meeting_id) or {}
        if not meeting.get("topic") and not meeting.get("background_summary"):
            self.repo.update_meeting(
                meeting_id,
                title=REHEARSAL_CONTEXT_SEED["title"],
                topic=REHEARSAL_CONTEXT_SEED["topic"],
                domain=REHEARSAL_CONTEXT_SEED["domain"],
                goal=REHEARSAL_CONTEXT_SEED["goal"],
                user_stance=REHEARSAL_CONTEXT_SEED["user_stance"],
                background_summary=REHEARSAL_CONTEXT_SEED["background_summary"],
            )
        if not self.repo.list_glossary(meeting_id):
            for src, tgt, note in REHEARSAL_CONTEXT_SEED["glossary"]:
                self.repo.add_glossary_term(meeting_id, src, tgt, note, source="ai_extracted")

        # Generate valid local WAV files for mic & system so single-utterance audio re-listen & playback work!
        rec_dir = RECORDINGS_DIR / meeting_id
        rec_dir.mkdir(parents=True, exist_ok=True)
        for ch in ("system", "mic"):
            if not self.repo.list_audio_segments(meeting_id, channel=ch):
                wav_path = generate_synthetic_rehearsal_wav(rec_dir / f"rehearsal_{ch}.wav")
                seg = self.repo.create_audio_segment(meeting_id, ch, str(wav_path), 0, 0)
                self.repo.update_audio_segment_duration(seg["id"], 48000)

        task = asyncio.create_task(self._run_rehearsal_flow(meeting_id, fast=fast))
        self._rehearsal_tasks[meeting_id] = task
        return {"started": True, "turns": len(REHEARSAL_SCRIPT)}

    async def _run_rehearsal_flow(self, meeting_id: str, fast: bool = False) -> None:
        self.repo.update_meeting(meeting_id, status="recording")
        await self.broadcast(
            meeting_id,
            {
                "type": "connection_status",
                "channels": {"system": "connected", "mic": "connected"},
                "detail": "模拟彩排流运行中（含 4 人中英混说与重口音错词测试）",
            },
        )
        step_delay = 0.08 if fast else 0.55
        turn_gap = 0.15 if fast else 1.2
        await asyncio.sleep(0.05 if fast else 0.18)

        try:
            for idx, turn in enumerate(REHEARSAL_SCRIPT):
                speaker, is_new = self.repo.get_or_create_speaker(
                    meeting_id,
                    turn.channel,
                    turn.speaker_label,
                    default_name=turn.default_name,
                    default_role=turn.default_role,
                )
                if is_new:
                    await self.broadcast(meeting_id, {"type": "speaker_updated", "speaker": speaker})

                # Stage 1: Emit realistic streaming drafts fragment by fragment
                acc = ""
                for frag in turn.fragments:
                    acc += frag
                    await self.broadcast(
                        meeting_id,
                        {
                            "type": "audio_levels",
                            "mic_level": 0.45 if turn.channel == "mic" else 0.04,
                            "system_level": 0.58 if turn.channel == "system" else 0.04,
                            "recording_sec": int(turn.end_ms // 1000),
                        },
                    )
                    await self.broadcast(
                        meeting_id,
                        {
                            "type": "utterance_draft",
                            "channel": turn.channel,
                            "speaker_id": speaker["id"],
                            "raw_text": acc.strip(),
                            "start_ms": turn.start_ms,
                            "language": turn.language,
                        },
                    )
                    await asyncio.sleep(step_delay)

                # Commit coalesced utterance -> enqueue Stage 2 semantic refinement
                utt = self.repo.create_utterance(
                    meeting_id=meeting_id,
                    speaker_id=speaker["id"],
                    channel=turn.channel,
                    start_ms=turn.start_ms,
                    end_ms=turn.end_ms,
                    raw_asr_text=acc.strip(),
                    language=turn.language,
                    status="queued",
                )
                await self.broadcast(
                    meeting_id,
                    {"type": "utterance_created", "utterance": utt, "speaker": speaker},
                )
                await self.broadcast(
                    meeting_id, {"type": "utterance_draft", "channel": turn.channel, "raw_text": ""}
                )

                fallback = {
                    "corrected_original": turn.fallback_corrected,
                    "has_correction": turn.fallback_has_correction,
                    "correction_reason": turn.fallback_correction_reason,
                    "semantic_translation": turn.fallback_translation,
                }
                await self.refiner.enqueue(meeting_id, utt["id"], offline_fallback=fallback)
                self.repo.update_meeting(meeting_id, duration_sec=int(turn.end_ms // 1000))
                await asyncio.sleep(turn_gap)

                # Trigger an automatic advisor card mid-way through expert's explanation
                if idx == 2:
                    await asyncio.sleep(0.6 if fast else 1.5)
                    try:
                        await self.advisor.generate_advisor_card(
                            meeting_id, trigger_type="auto", utterance_ids=[utt["id"]]
                        )
                    except Exception as exc:
                        logger.warning("Rehearsal advisor card error: %s", exc)

            # Wait for queue to settle then update Live Digest
            await asyncio.sleep(0.5 if fast else 1.8)
            try:
                await self.advisor.refresh_live_digest(meeting_id)
            except Exception as exc:
                logger.warning("Rehearsal digest error: %s", exc)

            self.repo.update_meeting(meeting_id, status="ended")
            await self.broadcast(
                meeting_id,
                {
                    "type": "connection_status",
                    "channels": {"system": "closed", "mic": "closed"},
                    "detail": "模拟彩排已完成，可点击说话人改名、体验重听原声或右侧私聊追问",
                },
            )
            await self.broadcast(
                meeting_id,
                {
                    "type": "system_notice",
                    "level": "info",
                    "message": "模拟彩排演练已完成！可以试试悬停查看「已纠偏」依据、点击说话人改名、或向右侧 AI 参谋提问。",
                },
            )
        except asyncio.CancelledError:
            pass

    async def import_audio_file(self, meeting_id: str, src_path: Path) -> dict[str, Any]:
        """Convert uploaded audio file to 16kHz WAV, save as segment, and transcribe via Soniox Async."""
        wav_path = await asyncio.to_thread(convert_audio_to_16k_wav, src_path, meeting_id)
        file_bytes = max(0, wav_path.stat().st_size - 44)
        dur_ms = file_bytes // 32
        existing = self.repo.list_audio_segments(meeting_id, channel="system")
        seg = self.repo.create_audio_segment(meeting_id, "system", str(wav_path), len(existing), 0)
        self.repo.update_audio_segment_duration(seg["id"], dur_ms)

        stt_cfg = self.settings_mgr.current.stt
        if not stt_cfg.api_key.strip():
            raise ValueError("音频文件已转码并保存为会议底稿，但尚未配置 Soniox API Key，请先在设置中心填写 Key 后再执行离线转写。")

        ctx = self.assembler.assemble(meeting_id, recent_limit=2)
        meeting = self.repo.get_meeting(meeting_id) or {}
        batch_provider = SonioxAsyncProvider()
        results = await batch_provider.transcribe_file(
            wav_path,
            STTSessionConfig(
                api_key=stt_cfg.api_key,
                async_model=stt_cfg.async_model or "stt-async-v6",
                language_hints=stt_cfg.language_hints,
                enable_speaker_diarization=stt_cfg.enable_speaker_diarization,
                topic=meeting.get("topic", ""),
                domain=meeting.get("domain", ""),
                context_text=ctx.stt_context_text,
                terms=ctx.glossary_terms_plain,
                proxy_url=self.settings_mgr.current.proxy_url,
            ),
        )

        created_count = 0
        for item in results:
            speaker, is_new = self.repo.get_or_create_speaker(
                meeting_id, "system", item.speaker_label
            )
            if is_new:
                await self.broadcast(meeting_id, {"type": "speaker_updated", "speaker": speaker})
            utt = self.repo.create_utterance(
                meeting_id=meeting_id,
                speaker_id=speaker["id"],
                channel="system",
                start_ms=item.start_ms,
                end_ms=item.end_ms,
                raw_asr_text=item.text,
                language=item.language if item.language in ("en", "zh", "mixed") else "en",
                status="queued",
            )
            await self.broadcast(meeting_id, {"type": "utterance_created", "utterance": utt, "speaker": speaker})
            await self.refiner.enqueue(meeting_id, utt["id"])
            created_count += 1

        self.repo.update_meeting(meeting_id, duration_sec=dur_ms // 1000, status="ended")
        return {"imported_utterances": created_count, "duration_sec": dur_ms // 1000}

    async def shutdown(self) -> None:
        async with self._session_lock:
            if self._active_session:
                await self._active_session.stop()
                self._active_session = None
        tasks = list(self._rehearsal_tasks.values())
        self._rehearsal_tasks.clear()
        for t in tasks:
            t.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self.refiner.stop()
        await self.llm_router.aclose()
