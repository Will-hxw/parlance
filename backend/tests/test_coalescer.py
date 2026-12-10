"""Unit tests for same-speaker utterance coalescer."""

from app.pipeline.coalescer import UtteranceCoalescer
from app.stt.base import STTToken


def test_coalescer_merges_same_speaker_fragments_and_flushes_on_silence():
    c = UtteranceCoalescer(sentence_pause_sec=1.5, incomplete_pause_sec=2.5)

    flushed, draft = c.ingest_tokens(
        "system",
        [STTToken(text="Uh, when we ran", is_final=True, speaker="1", language="en", start_ms=1000, end_ms=2200)],
        now_mono=10.0,
    )
    assert flushed == []
    assert draft is not None and "when we ran" in draft["raw_text"]

    # After 1.8s silence, sentence has no strong punctuation -> still waits (< 2.5s)
    assert c.poll_timeouts(now_mono=11.8) == []

    # Speaker finishes sentence at t=12.0
    flushed, _ = c.ingest_tokens(
        "system",
        [STTToken(text="the ablation study.", is_final=True, speaker="1", language="en", start_ms=2400, end_ms=3600)],
        now_mono=12.0,
    )
    assert flushed == []

    # After 1.6s silence with strong period -> flushes merged utterance!
    timed = c.poll_timeouts(now_mono=13.6)
    assert len(timed) == 1
    assert timed[0].text == "Uh, when we ran the ablation study."
    assert timed[0].start_ms == 1000
    assert timed[0].end_ms == 3600


def test_coalescer_flushes_immediately_on_speaker_switch():
    c = UtteranceCoalescer()
    c.ingest_tokens(
        "system",
        [STTToken(text="First speaker talking", is_final=True, speaker="1", start_ms=0, end_ms=1500)],
        now_mono=1.0,
    )
    flushed, _ = c.ingest_tokens(
        "system",
        [STTToken(text="Second speaker replies.", is_final=True, speaker="2", start_ms=1600, end_ms=3000)],
        now_mono=2.0,
    )
    assert len(flushed) == 1
    assert flushed[0].speaker_label == "1"
    assert flushed[0].text == "First speaker talking"

    rem = c.flush_all()
    assert len(rem) == 1
    assert rem[0].speaker_label == "2"
