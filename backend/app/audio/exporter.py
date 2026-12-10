"""Full-meeting dual-track WAV mixer & MP3 exporter (two-pass low-memory streaming)."""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

from app.audio.recorder import CHANNELS, SAMPLE_RATE, SAMPLE_WIDTH
from app.db.repository import MeetingRepository

logger = logging.getLogger("meeting_ai.audio.exporter")

MAX_EXPORT_SECONDS = 6 * 3600  # Safety cap: 6 hours
_WRITE_CHUNK_SAMPLES = SAMPLE_RATE * 60  # Stream 60s chunks to WAV to curb peak RAM


def find_ffmpeg() -> str | None:
    """Locate ffmpeg on PATH or alongside the frozen portable executable."""
    found = shutil.which("ffmpeg")
    if found:
        return found
    if getattr(sys, "frozen", False):
        local = Path(sys.executable).resolve().parent / "ffmpeg.exe"
        if local.is_file():
            return str(local)
    return None


def _subprocess_no_window_kwargs() -> dict:
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {}


def _write_mixed_wav_file(repo: MeetingRepository, meeting_id: str, out_wav: Path) -> bool:
    """
    Two-pass low-memory mixer:
    Pass 1 computes exact total timeline length from file sizes only.
    Pass 2 accumulates one segment at a time into the single mix buffer, then streams to WAV.
    """
    segments = repo.list_audio_segments(meeting_id)
    if not segments:
        return False

    cap_samples = MAX_EXPORT_SECONDS * SAMPLE_RATE
    valid_meta: list[tuple[Path, int, int]] = []
    max_end_sample = 0

    for seg in segments:
        wav_path = Path(seg["file_path"])
        if not wav_path.is_file():
            continue
        file_size = wav_path.stat().st_size
        if file_size <= 44:
            continue
        num_samples = (file_size - 44) // SAMPLE_WIDTH
        if num_samples <= 0:
            continue
        start_ms = max(0, int(seg.get("timeline_start_ms") or 0))
        start_sample = int(start_ms * SAMPLE_RATE // 1000)
        if start_sample >= cap_samples:
            continue
        usable_samples = min(num_samples, cap_samples - start_sample)
        valid_meta.append((wav_path, start_sample, usable_samples))
        end_sample = start_sample + usable_samples
        if end_sample > max_end_sample:
            max_end_sample = end_sample

    if not valid_meta or max_end_sample <= 0:
        return False

    mix = np.zeros(max_end_sample, dtype=np.float32)
    any_loaded = False

    for wav_path, start_sample, usable_samples in valid_meta:
        try:
            with open(wav_path, "rb") as fp:
                fp.seek(44)
                raw = fp.read(usable_samples * SAMPLE_WIDTH)
            n = len(raw) // SAMPLE_WIDTH
            if n <= 0:
                continue
            samples = np.frombuffer(raw[: n * SAMPLE_WIDTH], dtype=np.int16).astype(np.float32) / 32768.0
            mix[start_sample : start_sample + n] += samples
            any_loaded = True
            del samples, raw
        except Exception as exc:
            logger.warning("Skipping unreadable audio segment %s: %s", wav_path, exc)

    if not any_loaded:
        return False

    peak = float(np.max(np.abs(mix))) if mix.size else 0.0
    if peak > 0.98:
        scale = max(1.0, peak * 0.92)
        np.divide(mix, scale, out=mix)
        np.tanh(mix, out=mix)
        mix *= 0.96

    with wave.open(str(out_wav), "wb") as wf:
        wf.setnchannels(CHANNELS)
        wf.setsampwidth(SAMPLE_WIDTH)
        wf.setframerate(SAMPLE_RATE)
        for off in range(0, mix.size, _WRITE_CHUNK_SAMPLES):
            sl = mix[off : off + _WRITE_CHUNK_SAMPLES]
            pcm16 = (np.clip(sl, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
            wf.writeframes(pcm16)

    return out_wav.is_file() and out_wav.stat().st_size > 44


def export_meeting_audio(
    repo: MeetingRepository, meeting_id: str, *, prefer_mp3: bool = True
) -> tuple[bytes, str, str] | None:
    """
    Export full mixed meeting recording.
    Returns (audio_bytes, extension_without_dot, media_type) or None if no recording exists.
    """
    with tempfile.TemporaryDirectory() as td:
        in_wav = Path(td) / "mix.wav"
        if not _write_mixed_wav_file(repo, meeting_id, in_wav):
            return None

        if not prefer_mp3:
            return in_wav.read_bytes(), "wav", "audio/wav"

        ffmpeg_bin = find_ffmpeg()
        if not ffmpeg_bin:
            logger.warning("ffmpeg not found; falling back to lossless WAV export")
            return in_wav.read_bytes(), "wav", "audio/wav"

        out_mp3 = Path(td) / "mix.mp3"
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
            subprocess.run(
                cmd,
                check=True,
                timeout=180,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                **_subprocess_no_window_kwargs(),
            )
            if out_mp3.exists() and out_mp3.stat().st_size > 0:
                return out_mp3.read_bytes(), "mp3", "audio/mpeg"
        except Exception as exc:
            logger.warning("MP3 encode failed (%s), falling back to WAV", exc)

        return in_wav.read_bytes(), "wav", "audio/wav"
