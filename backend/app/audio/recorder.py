"""Crash-safe dual-track WAV backup recorder & millisecond-accurate audio slicer."""

from __future__ import annotations

import io
import logging
import struct
import time
import wave
from pathlib import Path
from threading import Lock

from app.audio.wav_utils import parse_wav_data_span
from app.config import RECORDINGS_DIR
from app.db.repository import MeetingRepository

logger = logging.getLogger("meeting_ai.audio.recorder")

SAMPLE_RATE = 16000
CHANNELS = 1
SAMPLE_WIDTH = 2  # 16-bit PCM
BYTES_PER_MS = (SAMPLE_RATE * CHANNELS * SAMPLE_WIDTH) // 1000  # 32 bytes/ms


class CrashSafeWavWriter:
    """
    Writes 16kHz 16-bit Mono PCM directly to disk and updates WAV RIFF/data headers
    every 5 seconds so even abrupt power loss leaves a valid playable WAV file.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = Lock()
        self._data_bytes = 0
        self._last_flush = time.monotonic()
        self._fp = open(self.path, "wb")
        self._write_header(0)
        self._fp.flush()

    def _write_header(self, data_size: int) -> None:
        riff_size = 36 + data_size
        byte_rate = SAMPLE_RATE * CHANNELS * SAMPLE_WIDTH
        block_align = CHANNELS * SAMPLE_WIDTH
        header = struct.pack(
            "<4sI4s4sIHHIIHH4sI",
            b"RIFF",
            riff_size,
            b"WAVE",
            b"fmt ",
            16,
            1,  # PCM
            CHANNELS,
            SAMPLE_RATE,
            byte_rate,
            block_align,
            SAMPLE_WIDTH * 8,
            b"data",
            data_size,
        )
        self._fp.seek(0)
        self._fp.write(header)

    def write(self, pcm16_bytes: bytes) -> int:
        """Append PCM bytes and return total recorded duration in ms."""
        if not pcm16_bytes:
            return self.duration_ms
        with self._lock:
            if self._fp.closed:
                return self.duration_ms
            self._fp.seek(0, io.SEEK_END)
            self._fp.write(pcm16_bytes)
            self._data_bytes += len(pcm16_bytes)
            now = time.monotonic()
            if now - self._last_flush >= 5.0:
                self._sync_header_locked()
                self._last_flush = now
            return self._data_bytes // BYTES_PER_MS

    def flush(self) -> None:
        with self._lock:
            if not self._fp.closed:
                self._sync_header_locked()

    def _sync_header_locked(self) -> None:
        self._write_header(self._data_bytes)
        self._fp.seek(0, io.SEEK_END)
        self._fp.flush()

    @property
    def duration_ms(self) -> int:
        return self._data_bytes // BYTES_PER_MS

    def close(self) -> int:
        with self._lock:
            if not self._fp.closed:
                self._sync_header_locked()
                self._fp.close()
            return self._data_bytes // BYTES_PER_MS


class MeetingAudioRecorder:
    """Manages mic & system track WAV segments for a single meeting."""

    def __init__(self, meeting_id: str, repo: MeetingRepository, base_dir: Path = RECORDINGS_DIR) -> None:
        self.meeting_id = meeting_id
        self.repo = repo
        self.meeting_dir = base_dir / meeting_id
        self.meeting_dir.mkdir(parents=True, exist_ok=True)
        self._writers: dict[str, CrashSafeWavWriter] = {}
        self._segment_ids: dict[str, str] = {}
        self._segment_starts_ms: dict[str, int] = {}
        self._lock = Lock()

    def start_channel(self, channel: str, timeline_start_ms: int) -> Path:
        with self._lock:
            old_writer = self._writers.pop(channel, None)
            old_seg_id = self._segment_ids.pop(channel, None)
            if old_writer is not None:
                dur_ms = old_writer.close()
                if old_seg_id:
                    self.repo.update_audio_segment_duration(old_seg_id, dur_ms)

            existing = self.repo.list_audio_segments(self.meeting_id, channel=channel)
            seg_idx = max((int(s.get("segment_index") or 0) for s in existing), default=-1) + 1
            wav_path = self.meeting_dir / f"{channel}_seg{seg_idx:03d}.wav"
            while wav_path.exists():
                seg_idx += 1
                wav_path = self.meeting_dir / f"{channel}_seg{seg_idx:03d}.wav"
            writer = CrashSafeWavWriter(wav_path)
            try:
                seg = self.repo.create_audio_segment(
                    meeting_id=self.meeting_id,
                    channel=channel,
                    file_path=str(wav_path),
                    segment_index=seg_idx,
                    timeline_start_ms=timeline_start_ms,
                )
            except Exception:
                writer.close()
                wav_path.unlink(missing_ok=True)
                raise
            self._writers[channel] = writer
            self._segment_ids[channel] = seg["id"]
            self._segment_starts_ms[channel] = timeline_start_ms
            return wav_path

    def write(self, channel: str, pcm16_bytes: bytes) -> int:
        with self._lock:
            writer = self._writers.get(channel)
            if not writer:
                return 0
            try:
                return writer.write(pcm16_bytes)
            except OSError as exc:
                logger.error("Disk write failed for %s (%s): %s", channel, self.meeting_id, exc)
                return writer.duration_ms

    def write_with_wav_start_ms(self, channel: str, pcm16_bytes: bytes) -> int | None:
        """Append PCM bytes and return the exact meeting timeline start_ms of this chunk in the WAV file."""
        with self._lock:
            writer = self._writers.get(channel)
            if not writer:
                return None
            seg_start = self._segment_starts_ms.get(channel, 0)
            chunk_start_rel_ms = writer.duration_ms
            try:
                writer.write(pcm16_bytes)
            except OSError as exc:
                logger.error("Disk write failed for %s (%s): %s", channel, self.meeting_id, exc)
            return seg_start + chunk_start_rel_ms

    def flush_all(self) -> None:
        with self._lock:
            for ch, w in self._writers.items():
                w.flush()
                seg_id = self._segment_ids.get(ch)
                if seg_id:
                    self.repo.update_audio_segment_duration(seg_id, w.duration_ms)

    def stop_all(self) -> None:
        with self._lock:
            for ch, w in list(self._writers.items()):
                dur_ms = w.close()
                seg_id = self._segment_ids.get(ch)
                if seg_id:
                    self.repo.update_audio_segment_duration(seg_id, dur_ms)
            self._writers.clear()
            self._segment_ids.clear()
            self._segment_starts_ms.clear()


def slice_meeting_audio_wav(
    repo: MeetingRepository,
    meeting_id: str,
    channel: str,
    start_ms: int,
    end_ms: int,
    padding_ms: int = 800,
    max_duration_ms: int = 35000,
) -> bytes | None:
    """
    Extract a millisecond-accurate 16kHz Mono WAV clip covering [start_ms - padding_ms, end_ms + padding_ms]
    from the meeting's recorded segments. Returns full WAV bytes or None if no audio covers the range.
    """
    segments = repo.list_audio_segments(meeting_id, channel=channel)
    if not segments:
        # Fallback to a single alternate channel (never concatenate two channels end-to-end)
        alt_channel = "mic" if channel == "system" else "system"
        segments = repo.list_audio_segments(meeting_id, channel=alt_channel)
    if not segments:
        return None

    win_start = max(0, start_ms - padding_ms)
    win_end = max(win_start + 1000, end_ms + padding_ms)
    if win_end - win_start > max_duration_ms:
        win_end = win_start + max_duration_ms

    pcm_parts: list[bytes] = []
    cursor_ms = win_start
    for seg in sorted(segments, key=lambda s: (int(s["timeline_start_ms"]), int(s.get("segment_index") or 0))):
        wav_path = Path(seg["file_path"])
        if not wav_path.exists():
            continue
        data_offset, actual_data_bytes = parse_wav_data_span(wav_path)
        if actual_data_bytes <= 0:
            continue
        seg_start = int(seg["timeline_start_ms"])
        actual_dur_ms = actual_data_bytes // BYTES_PER_MS
        seg_end = seg_start + actual_dur_ms

        ov_start = max(cursor_ms, seg_start)
        ov_end = min(win_end, seg_end)
        if ov_end <= ov_start:
            continue

        rel_start_ms = ov_start - seg_start
        rel_end_ms = ov_end - seg_start
        byte_offset = data_offset + (rel_start_ms * BYTES_PER_MS)
        # Ensure 2-byte sample alignment relative to data_offset
        byte_offset -= (byte_offset - data_offset) % SAMPLE_WIDTH
        byte_len = (rel_end_ms - rel_start_ms) * BYTES_PER_MS
        byte_len -= byte_len % SAMPLE_WIDTH
        max_avail = max(0, (data_offset + actual_data_bytes) - byte_offset)
        byte_len = min(byte_len, max_avail - (max_avail % SAMPLE_WIDTH))
        if byte_len <= 0:
            continue

        with open(wav_path, "rb") as fp:
            fp.seek(byte_offset)
            chunk = fp.read(byte_len)
            if chunk:
                pcm_parts.append(chunk)
                cursor_ms = ov_end

    if not pcm_parts:
        return None

    combined_pcm = b"".join(pcm_parts)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(combined_pcm)
    return buf.getvalue()
