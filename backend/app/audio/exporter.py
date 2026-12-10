"""Full-meeting dual-track WAV mixer & MP3 exporter (constant-RAM chunked streaming mixer)."""

from __future__ import annotations

import logging
import math
import os
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path

import numpy as np

from app.audio.recorder import CHANNELS, SAMPLE_RATE, SAMPLE_WIDTH
from app.audio.wav_utils import parse_wav_data_span
from app.db.repository import MeetingRepository

logger = logging.getLogger("meeting_ai.audio.exporter")

MAX_EXPORT_SECONDS = 6 * 3600  # Safety cap: 6 hours
_MIX_WINDOW_SAMPLES = SAMPLE_RATE * 30  # 30s constant-RAM window (~1.9MB float32)
_TANH_NORM = math.tanh(0.88)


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


def _collect_valid_segments(
    repo: MeetingRepository, meeting_id: str
) -> tuple[list[tuple[Path, int, int, int]], int]:
    """
    Inspect meeting segments without loading audio into RAM.
    Returns (list of (wav_path, data_offset, start_sample, usable_samples), max_end_sample).
    """
    segments = repo.list_audio_segments(meeting_id)
    if not segments:
        return [], 0

    cap_samples = MAX_EXPORT_SECONDS * SAMPLE_RATE
    valid_meta: list[tuple[Path, int, int, int]] = []
    max_end_sample = 0

    for seg in segments:
        wav_path = Path(seg["file_path"])
        if not wav_path.is_file():
            continue
        data_offset, data_bytes = parse_wav_data_span(wav_path)
        num_samples = data_bytes // SAMPLE_WIDTH
        if num_samples <= 0:
            continue
        start_ms = max(0, int(seg.get("timeline_start_ms") or 0))
        start_sample = int(start_ms * SAMPLE_RATE // 1000)
        if start_sample >= cap_samples:
            continue
        usable_samples = min(num_samples, cap_samples - start_sample)
        valid_meta.append((wav_path, data_offset, start_sample, usable_samples))
        end_sample = start_sample + usable_samples
        if end_sample > max_end_sample:
            max_end_sample = end_sample

    return valid_meta, max_end_sample


def _iter_mixed_pcm16_chunks(
    valid_meta: list[tuple[Path, int, int, int]], max_end_sample: int
):
    """
    Yield 30-second PCM16 mixed audio chunks using O(1) RAM (< 4MB even for 6-hour dual-track meetings).
    Applies smooth per-sample soft-clipping ONLY when dual-track sum exceeds headroom so a single
    mic pop never attenuates the entire recording.
    """
    buf = np.zeros(_MIX_WINDOW_SAMPLES, dtype=np.float32)

    for win_start in range(0, max_end_sample, _MIX_WINDOW_SAMPLES):
        win_len = min(_MIX_WINDOW_SAMPLES, max_end_sample - win_start)
        win_end = win_start + win_len
        sl = buf[:win_len]
        sl.fill(0.0)

        for wav_path, data_offset, seg_start, seg_len in valid_meta:
            seg_end = seg_start + seg_len
            ov_start = max(win_start, seg_start)
            ov_end = min(win_end, seg_end)
            if ov_end <= ov_start:
                continue
            read_samples = ov_end - ov_start
            rel_sample = ov_start - seg_start
            byte_off = data_offset + rel_sample * SAMPLE_WIDTH
            byte_len = read_samples * SAMPLE_WIDTH
            try:
                with open(wav_path, "rb") as fp:
                    fp.seek(byte_off)
                    raw = fp.read(byte_len)
                n = len(raw) // SAMPLE_WIDTH
                if n <= 0:
                    continue
                samples = np.frombuffer(raw[: n * SAMPLE_WIDTH], dtype=np.int16).astype(np.float32) / 32768.0
                dst_off = ov_start - win_start
                sl[dst_off : dst_off + n] += samples
            except Exception as exc:
                logger.warning("Skipping unreadable chunk in %s: %s", wav_path, exc)

        # Gentle local soft-limiter: preserves normal speech level even if one moment clips
        if float(np.max(np.abs(sl))) > 0.96:
            np.tanh(sl * 0.88, out=sl)
            sl /= _TANH_NORM
            np.clip(sl, -0.99, 0.99, out=sl)

        yield (np.clip(sl, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()


def export_meeting_audio_to_file(
    repo: MeetingRepository, meeting_id: str, *, prefer_mp3: bool = True
) -> tuple[Path, str, str] | None:
    """
    Stream-mix full meeting recording directly to a temporary MP3 (via ffmpeg pipe) or WAV file
    with < 10MB peak RAM regardless of recording length.
    Caller owns unlinking the returned Path.
    """
    valid_meta, max_end_sample = _collect_valid_segments(repo, meeting_id)
    if not valid_meta or max_end_sample <= 0:
        return None

    ffmpeg_bin = find_ffmpeg() if prefer_mp3 else None
    if ffmpeg_bin:
        tf = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
        out_mp3 = Path(tf.name)
        tf.close()
        cmd = [
            ffmpeg_bin,
            "-y",
            "-loglevel",
            "error",
            "-f",
            "s16le",
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            str(CHANNELS),
            "-i",
            "pipe:0",
            "-codec:a",
            "libmp3lame",
            "-b:a",
            "128k",
            str(out_mp3),
        ]
        proc = None
        try:
            proc = subprocess.Popen(
                cmd,
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                **_subprocess_no_window_kwargs(),
            )
            assert proc.stdin is not None
            for pcm_chunk in _iter_mixed_pcm16_chunks(valid_meta, max_end_sample):
                proc.stdin.write(pcm_chunk)
            proc.stdin.close()
            stderr_bytes = proc.stderr.read() if proc.stderr else b""
            ret = proc.wait(timeout=600)
            if ret == 0 and out_mp3.is_file() and out_mp3.stat().st_size > 0:
                return out_mp3, "mp3", "audio/mpeg"
            logger.warning(
                "FFmpeg streamed MP3 encode failed (rc=%s): %s",
                ret,
                stderr_bytes.decode("utf-8", errors="replace")[:220],
            )
            out_mp3.unlink(missing_ok=True)
        except Exception as exc:
            logger.warning("MP3 streamed encode failed (%s), falling back to WAV", exc)
            if proc is not None:
                try:
                    proc.kill()
                    proc.wait(timeout=5)
                except Exception:
                    pass
            out_mp3.unlink(missing_ok=True)

    # Streamed lossless WAV fallback
    tf_wav = tempfile.NamedTemporaryFile(suffix=".wav", delete=False)
    out_wav = Path(tf_wav.name)
    tf_wav.close()
    try:
        with wave.open(str(out_wav), "wb") as wf:
            wf.setnchannels(CHANNELS)
            wf.setsampwidth(SAMPLE_WIDTH)
            wf.setframerate(SAMPLE_RATE)
            for pcm_chunk in _iter_mixed_pcm16_chunks(valid_meta, max_end_sample):
                wf.writeframes(pcm_chunk)
        if out_wav.is_file() and out_wav.stat().st_size > 44:
            return out_wav, "wav", "audio/wav"
        out_wav.unlink(missing_ok=True)
        return None
    except Exception:
        out_wav.unlink(missing_ok=True)
        raise


def export_meeting_audio(
    repo: MeetingRepository, meeting_id: str, *, prefer_mp3: bool = True
) -> tuple[bytes, str, str] | None:
    """Backward-compatible bytes wrapper around streamed export_meeting_audio_to_file."""
    res = export_meeting_audio_to_file(repo, meeting_id, prefer_mp3=prefer_mp3)
    if not res:
        return None
    out_path, ext, mime = res
    try:
        return out_path.read_bytes(), ext, mime
    finally:
        out_path.unlink(missing_ok=True)
