"""Abstract base interfaces and unified event dataclasses for STT providers."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import AsyncIterator, Literal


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
