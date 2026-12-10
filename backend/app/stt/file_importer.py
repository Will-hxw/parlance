"""Local audio file importer using FFmpeg -> 16kHz Mono WAV + batch/streaming replay."""

from __future__ import annotations

import logging
import subprocess
import uuid
from pathlib import Path

from app.config import RECORDINGS_DIR

logger = logging.getLogger("meeting_ai.stt.file_importer")


def convert_audio_to_16k_wav(src_path: Path, meeting_id: str) -> Path:
    """Convert any audio format (.mp3/.m4a/.webm/.ogg/.wav) to 16kHz 16-bit Mono WAV via FFmpeg."""
    out_dir = RECORDINGS_DIR / meeting_id
    out_dir.mkdir(parents=True, exist_ok=True)
    dst_path = out_dir / f"imported_{uuid.uuid4().hex[:8]}.wav"

    cmd = [
        "ffmpeg",
        "-y",
        "-i",
        str(src_path),
        "-ac",
        "1",
        "-ar",
        "16000",
        "-sample_fmt",
        "s16",
        str(dst_path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0 or not dst_path.exists():
        raise RuntimeError(f"FFmpeg 音频转码失败：{proc.stderr[-300:]}")
    return dst_path
