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


def test_coalescer_preserves_soniox_subword_bpe_tokens_without_extra_spaces():
    c = UtteranceCoalescer(map_mic_single_speaker=False)
    subwords = [
        (" Ok", 0, 100),
        ("ay", 100, 200),
        (",", 200, 250),
        (" Fe", 300, 400),
        ("el", 400, 500),
        (" fre", 500, 600),
        ("e", 600, 650),
        (".", 650, 700),
        (" we'll", 800, 950),
        (" transl", 950, 1100),
        ("ate", 1100, 1200),
        (" lat", 1200, 1300),
        ("er.", 1300, 1400),
    ]
    tokens = [
        STTToken(
            text=txt,
            is_final=True,
            speaker="1",
            language="en",
            start_ms=s,
            end_ms=e,
            is_subword=True,
        )
        for txt, s, e in subwords
    ]
    flushed, draft = c.ingest_tokens("mic", tokens, now_mono=5.0)
    assert flushed == []
    assert draft is not None
    assert draft["raw_text"] == "Okay, Feel free. we'll translate later."
    # Offline single-mic mode must NOT force Speaker 1 into 'mic_local' ("我")
    assert draft["speaker_label"] == "1"

    rem = c.flush_all()
    assert len(rem) == 1
    assert rem[0].text == "Okay, Feel free. we'll translate later."
    assert rem[0].speaker_label == "1"


def test_coalescer_drops_pure_filler_noise_and_splits_on_punctuation_boundary():
    c = UtteranceCoalescer(max_duration_sec=16.0)
    # Pure filler noise should be dropped silently instead of creating a wasted card
    c.ingest_tokens(
        "mic",
        [STTToken(text="嗯。", is_final=True, speaker="1", language="zh", start_ms=0, end_ms=400, is_subword=True)],
        now_mono=1.0,
    )
    assert c.poll_timeouts(now_mono=5.0) == []

    # Soft ceiling (>75% of 16s = 12s) waits for punctuation instead of cutting mid-word
    flushed, _ = c.ingest_tokens(
        "system",
        [
            STTToken(
                text=" We need to evaluate the differences between Quasar Sandbox and containers",
                is_final=True,
                speaker="1",
                language="en",
                start_ms=0,
                end_ms=13000,
                is_subword=True,
            )
        ],
        now_mono=13.0,
    )
    assert flushed == []  # No punctuation yet -> keep accumulating cleanly

    flushed2, _ = c.ingest_tokens(
        "system",
        [
            STTToken(
                text=" in tomorrow's review.",
                is_final=True,
                speaker="1",
                language="en",
                start_ms=13000,
                end_ms=14500,
                is_subword=True,
            )
        ],
        now_mono=14.5,
    )
    assert len(flushed2) == 1
    assert flushed2[0].text.endswith("review.")
