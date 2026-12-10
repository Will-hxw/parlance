"""Abstract base interfaces and unified event dataclasses for STT providers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncIterator, Literal


class AudioTimelineMapper:
    """
    Exact piecewise mapping from STT audio-stream cursor (cumulative ms of PCM sent over
    the current WebSocket) to exact local WAV timeline offset (ms).

    Eliminates drift caused by VAD silence skipping, sub-80ms frame jitter accumulation,
    pre-roll bursts, pause/resume, and WS reconnects.
    """

    def __init__(self, bytes_per_ms: float = 32.0, max_anchors: int = 2000) -> None:
        self._bytes_per_ms = bytes_per_ms
        self._sent_ms: float = 0.0
        self._anchors: deque[tuple[float, float]] = deque(maxlen=max_anchors)

    def reset(self) -> None:
        self._sent_ms = 0.0
        self._anchors.clear()

    def record_sent(self, wav_start_ms: int, byte_len: int) -> None:
        if byte_len <= 0:
            return
        dur_ms = byte_len / self._bytes_per_ms
        wav_ms = float(wav_start_ms)
        if not self._anchors:
            self._anchors.append((self._sent_ms, wav_ms))
        else:
            # Compare against cumulative projection from the latest anchor (prevents unbounded sub-threshold drift!)
            last_stt, last_wav = self._anchors[-1]
            projected_wav = last_wav + (self._sent_ms - last_stt)
            if abs(wav_ms - projected_wav) > 20.0:
                self._anchors.append((self._sent_ms, wav_ms))
        self._sent_ms += dur_ms

    def map_to_wav_ms(self, stt_ms: int, fallback_wav_ms: int = 0) -> int:
        if not self._anchors:
            return max(0, fallback_wav_ms)
        target = float(stt_ms)
        for anchor_stt, anchor_wav in reversed(self._anchors):
            if anchor_stt <= target:
                return max(0, int(round(anchor_wav + (target - anchor_stt))))
        first_stt, first_wav = self._anchors[0]
        return max(0, int(round(first_wav + (target - first_stt))))

    def map_span_to_wav_ms(
        self, stt_start_ms: int, stt_end_ms: int, fallback_wav_ms: int = 0
    ) -> tuple[int, int]:
        """
        Map a token's (start_ms, end_ms) span while guarding against VAD jump boundary overshoot:
        if stt_end_ms barely crosses a silence-jump anchor by <150ms, clamp end_ms to pre-jump segment
        instead of stretching a 300ms token across a 60-second silence gap!
        """
        wav_start = self.map_to_wav_ms(stt_start_ms, fallback_wav_ms=fallback_wav_ms)
        if stt_end_ms <= stt_start_ms or not self._anchors:
            return wav_start, max(wav_start, wav_start + max(0, stt_end_ms - stt_start_ms))

        wav_end = self.map_to_wav_ms(stt_end_ms, fallback_wav_ms=wav_start)
        stt_dur = stt_end_ms - stt_start_ms
        if wav_end - wav_start > stt_dur + 500:
            # Check if stt_end_ms just crossed a jump anchor right after stt_start_ms
            for anchor_stt, _anchor_wav in reversed(self._anchors):
                if stt_start_ms < anchor_stt <= stt_end_ms and (stt_end_ms - anchor_stt) <= 150:
                    wav_end = wav_start + stt_dur
                    break
        return wav_start, max(wav_start, wav_end)


@dataclass
class STTSessionConfig:
    api_key: str
    channel: str = "system"  # "mic" | "system"
    model: str = "stt-rt-v6"
    async_model: str = "stt-async-v6"
    language_hints: list[str] = field(default_factory=lambda: ["zh", "en"])
    enable_speaker_diarization: bool = True
    enable_endpoint_detection: bool = True
    enable_realtime_translation: bool = True
    topic: str = ""
    domain: str = ""
    context_text: str = ""
    terms: list[str] = field(default_factory=list)
    proxy_url: str = ""
    ws_url_override: str = ""
    api_base_override: str = ""


@dataclass
class STTToken:
    text: str
    is_final: bool = False
    speaker: str = "1"
    language: str = "en"
    start_ms: int = 0
    end_ms: int = 0
    confidence: float = 1.0
    is_subword: bool = False
    is_translation: bool = False
    source_language: str = ""


@dataclass
class STTEvent:
    kind: Literal["tokens", "endpoint", "status", "error"]
    channel: str = "system"
    tokens: list[STTToken] = field(default_factory=list)
    status: str = ""  # connected | reconnecting | closed | error
    message: str = ""
    timeline_offset_ms: int = 0


@dataclass
class BatchUtteranceResult:
    speaker_label: str
    language: str
    text: str
    start_ms: int
    end_ms: int


class FatalSTTError(RuntimeError):
    """Non-retryable STT error (e.g. invalid API key, insufficient balance, invalid model)."""


class STTProvider(ABC):
    """Unified real-time streaming STT interface."""

    @abstractmethod
    async def connect(self, config: STTSessionConfig) -> None: ...

    def enqueue_audio(self, pcm16_bytes: bytes, timeline_ms: int = 0) -> None:
        """Non-blocking synchronous audio enqueue to preserve strict frame order."""
        raise NotImplementedError

    @abstractmethod
    async def send_audio(self, pcm16_bytes: bytes, timeline_ms: int = 0) -> None: ...

    @abstractmethod
    async def send_keepalive(self) -> None: ...

    @abstractmethod
    async def finalize(self) -> None: ...

    @abstractmethod
    async def close(self) -> None: ...

    @abstractmethod
    async def events(self) -> AsyncIterator[STTEvent]: ...


class AsyncBatchSTTProvider(ABC):
    """Unified offline high-accuracy batch transcription interface."""

    @abstractmethod
    async def transcribe_file(
        self, file_path: Path, config: STTSessionConfig
    ) -> list[BatchUtteranceResult]: ...
