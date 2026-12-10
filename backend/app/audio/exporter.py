"""Full-meeting dual-track WAV mixer & MP3 exporter."""

from __future__ import annotations

import io
import logging
import shutil
import subprocess
import tempfile
import wave
from pathlib import Path

import numpy as np

from app.audio.recorder import CHANNELS, SAMPLE_RATE, SAMPLE_WIDTH
from app.db.repository import MeetingRepository

logger = logging.getLogger("meeting_ai.audio.exporter")

MAX_EXPORT_SECONDS = 6 * 3600  # Safety cap: 6 hours (~690MB float32 peak)


def _find_ffmpeg() -> str | None:
    found = shutil.which("ffmpeg")
    if found:
        return found
    # Also check alongside frozen executable if portable user placed ffmpeg.exe next to Parlance.exe
    import sys

    if getattr(sys, "frozen", False):
        local = Path(sys.executable).resolve().parent / "ffmpeg.exe"
        if local.is_file():
            return str(local)
    return None


def _build_mixed_wav_bytes(repo: MeetingRepository, meeting_id: str) -> bytes | None:
    """
    Mix all recorded audio tracks (mic + system) aligned by timeline_start_ms
    into a single clean 16kHz 16-bit Mono WAV. Returns None if no audio exists.
    """
    segments = repo.list_audio_segments(meeting_id)
    if not segments:
        return None

    loaded: list[tuple[str, int, np.ndarray]] = []
    max_end_sample = 0

    for seg in segments:
        wav_path = Path(seg["file_path"])
        if not wav_path.exists():
            continue
        file_size = wav_path.stat().st_size
        if file_size <= 44:
            continue
        try:
            with open(wav_path, "rb") as fp:
                fp.seek(44)
                raw = fp.read()
            usable = (len(raw) // 2) * 2
            if usable <= 0:
                continue
            samples = np.frombuffer(raw[:usable], dtype=np.int16).astype(np.float32) / 32768.0
            start_ms = max(0, int(seg.get("timeline_start_ms") or 0))
            start_sample = int(start_ms * SAMPLE_RATE // 1000)
            end_sample = start_sample + samples.size
            if end_sample > MAX_EXPORT_SECONDS * SAMPLE_RATE:
                samples = samples[: max(0, MAX_EXPORT_SECONDS * SAMPLE_RATE - start_sample)]
                end_sample = start_sample + samples.size
            if samples.size == 0:
                continue
            loaded.append((str(seg.get("channel") or "system"), start_sample, samples))
            if end_sample > max_end_sample:
                max_end_sample = end_sample
        except Exception as exc:
            logger.warning("Skipping unreadable audio segment %s: %s", wav_path, exc)

    if not loaded or max_end_sample <= 0:
        return None

    mix = np.zeros(max_end_sample, dtype=np.float32)
    channels_seen: set[str] = set()
    for ch, start_sample, samples in loaded:
        channels_seen.add(ch)
        mix[start_sample : start_sample + samples.size] += samples

    # Gentle soft-limiting if dual tracks overlap and peak exceeds 0.98
    peak = float(np.max(np.abs(mix))) if mix.size else 0.0
    if peak > 0.98:
        mix = np.tanh(mix / max(1.0, peak * 0.92)) * 0.96

    pcm16 = (np.clip(mix, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        wf.writeframes(pcm16)
    return buf.getvalue()


def export_meeting_audio(
    repo: MeetingRepository, meeting_id: str, *, prefer_mp3: bool = True
) -> tuple[bytes, str, str] | None:
    """
    Export full mixed meeting recording.
    Returns (audio_bytes, extension_without_dot, media_type) or None if no recording exists.
    """
    wav_bytes = _build_mixed_wav_bytes(repo, meeting_id)
    if not wav_bytes:
        return None

    if not prefer_mp3:
        return wav_bytes, "wav", "audio/wav"

    ffmpeg_bin = _find_ffmpeg()
    if not ffmpeg_bin:
        logger.warning("ffmpeg not found; falling back to lossless WAV export")
        return wav_bytes, "wav", "audio/wav"

    with tempfile.TemporaryDirectory() as td:
        in_wav = Path(td) / "mix.wav"
        out_mp3 = Path(td) / "mix.mp3"
        in_wav.write_bytes(wav_bytes)
        cmd = [
            ffmpeg_bin,
            "-y",
            "-loglevel",
            "error",
            "-i",
            str(in_wav),
            "-codec:a",
            "libmp3lame",
            "-b:a",
            "128k",
            str(out_mp3),
        ]
        try:
            subprocess.run(cmd, check=True, timeout=180)
            if out_mp3.exists() and out_mp3.stat().st_size > 0:
                return out_mp3.read_bytes(), "mp3", "audio/mpeg"
        except Exception as exc:
            logger.warning("MP3 encode failed (%s), falling back to WAV", exc)

    return wav_bytes, "wav", "audio/wav"
