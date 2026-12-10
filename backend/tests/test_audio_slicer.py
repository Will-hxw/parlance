"""Unit tests for crash-safe WAV header writer and millisecond audio slicer."""

import io
import wave
from pathlib import Path

from app.audio.recorder import BYTES_PER_MS, MeetingAudioRecorder, slice_meeting_audio_wav
from app.db.database import Database
from app.db.repository import MeetingRepository


def test_crash_safe_wav_and_millisecond_slicing(tmp_path: Path):
    db = Database(tmp_path / "audio.db")
    repo = MeetingRepository(db)
    m = repo.create_meeting(title="Audio Slice Test")

    rec = MeetingAudioRecorder(m["id"], repo, base_dir=tmp_path / "rec")
    wav_path = rec.start_channel("system", timeline_start_ms=0)
    # Write 5 seconds of PCM16 (16000Hz * 2 bytes * 5 = 160,000 bytes)
    rec.write("system", b"\x01\x00" * (16000 * 5))
    rec.stop_all()

    assert wav_path.exists()
    with wave.open(str(wav_path), "rb") as wf:
        assert wf.getframerate() == 16000
        assert wf.getnchannels() == 1
        assert wf.getnframes() == 16000 * 5

    # Slice [1000ms, 2500ms] with 500ms padding -> [500ms, 3000ms] = 2500ms
    clip_bytes = slice_meeting_audio_wav(repo, m["id"], "system", start_ms=1000, end_ms=2500, padding_ms=500)
    assert clip_bytes is not None
    with wave.open(io.BytesIO(clip_bytes), "rb") as wf:
        assert wf.getframerate() == 16000
        expected_frames = int(2.5 * 16000)
        assert abs(wf.getnframes() - expected_frames) <= 16
    db.close()
