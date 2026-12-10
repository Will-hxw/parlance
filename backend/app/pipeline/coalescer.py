"""Same-speaker utterance coalescing state machine for slow/hesitant non-native speech."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from app.stt.base import STTToken

_STRONG_END_PUNCT = set(".?!。？！")
_INCOMPLETE_TAILS_EN = {
    "and", "but", "or", "so", "because", "that", "which", "who", "where",
    "when", "if", "although", "though", "while", "with", "for", "to", "of",
    "in", "on", "at", "about", "like", "um", "uh", "actually", "basically",
}
_INCOMPLETE_TAILS_ZH = ("的", "了", "但是", "因为", "所以", "而且", "然后", "就是", "那个", "如果")


def _count_words_and_chars(text: str) -> tuple[int, int]:
    en_words = len(re.findall(r"[A-Za-z0-9_'\-]+", text))
    zh_chars = len(re.findall(r"[\u4e00-\u9fff]", text))
    return en_words, zh_chars


def _detect_dominant_language(text: str, hint: str = "en") -> str:
    en_words, zh_chars = _count_words_and_chars(text)
    if zh_chars == 0 and en_words == 0:
        return hint if hint in ("en", "zh", "mixed") else "en"
    if zh_chars >= 4 and en_words >= 4:
        ratio = zh_chars / max(1, zh_chars + en_words)
        if 0.25 <= ratio <= 0.75:
            return "mixed"
    return "zh" if zh_chars > en_words else "en"


def _looks_incomplete(text: str) -> bool:
    s = text.strip()
    if not s:
        return True
    if s[-1] in _STRONG_END_PUNCT:
        return False
    # Check English trailing conjunction/preposition
    words = re.findall(r"[A-Za-z']+", s.lower())
    if words and words[-1] in _INCOMPLETE_TAILS_EN:
        return True
    for tail in _INCOMPLETE_TAILS_ZH:
        if s.endswith(tail):
            return True
    return True


def _is_punct_or_space(text: str) -> bool:
    return not any(ch.isalnum() or "\u4e00" <= ch <= "\u9fff" for ch in text)


def _join_tokens(existing: str, addition: str) -> str:
    if not existing:
        return addition.strip()
    if not addition:
        return existing
    # Smart spacing between Latin tokens without adding double spaces or breaking CJK
    need_space = (
        existing[-1].isascii()
        and existing[-1].isalnum()
        and addition[0].isascii()
        and addition[0].isalnum()
    )
    if need_space:
        return f"{existing} {addition}".strip()
    return f"{existing}{addition}".strip()


@dataclass
class CoalescedUtterance:
    channel: str
    speaker_label: str
    language: str
    text: str
    start_ms: int
    end_ms: int


@dataclass
class _ChannelSlot:
    speaker_label: str = ""
    language_hint: str = "en"
    final_text: str = ""
    draft_text: str = ""
    start_ms: int = 0
    end_ms: int = 0
    last_activity_mono: float = field(default_factory=time.monotonic)
    endpoint_seen: bool = False


class UtteranceCoalescer:
    """
    Coalesces short/fragmented final tokens from the same speaker before firing Stage-2 refinement.
    Flush triggers:
      1. Speaker change on the same channel
      2. Strong sentence punctuation + sentence_pause_sec silence (or incomplete_pause_sec without punctuation)
      3. Length cap (max_words / max_chars) or duration cap (max_duration_sec)
      4. Explicit flush (stop/pause/manual)
    """

    def __init__(
        self,
        *,
        sentence_pause_sec: float = 1.5,
        incomplete_pause_sec: float = 2.6,
        max_words: int = 160,
        max_chars: int = 300,
        max_duration_sec: float = 24.0,
    ) -> None:
        self.sentence_pause_sec = sentence_pause_sec
        self.incomplete_pause_sec = incomplete_pause_sec
        self.max_words = max_words
        self.max_chars = max_chars
        self.max_duration_sec = max_duration_sec
        self._slots: dict[str, _ChannelSlot] = {}

    def _slot(self, channel: str) -> _ChannelSlot:
        if channel not in self._slots:
            self._slots[channel] = _ChannelSlot()
        return self._slots[channel]

    def ingest_tokens(
        self,
        channel: str,
        tokens: list[STTToken],
        now_mono: float | None = None,
    ) -> tuple[list[CoalescedUtterance], dict | None]:
        """
        Ingest a batch of STT tokens for a channel.
        Returns (flushed_utterances, current_draft_snapshot_or_none).
        """
        now = now_mono if now_mono is not None else time.monotonic()
        slot = self._slot(channel)
        flushed: list[CoalescedUtterance] = []
        interim_parts: list[str] = []

        for tk in tokens:
            spk = "mic_local" if channel == "mic" and tk.speaker in ("", "1", "mic_local") else (tk.speaker or "1")
            if tk.is_final:
                # Ignore spurious speaker-ID flip on pure punctuation / whitespace tokens
                if slot.final_text and slot.speaker_label and spk != slot.speaker_label:
                    if _is_punct_or_space(tk.text):
                        spk = slot.speaker_label
                    else:
                        # Rule 1: Genuine speaker switch -> flush prior speaker immediately
                        flushed.append(self._pop_slot(channel, slot))

                if not slot.final_text:
                    slot.speaker_label = spk
                    slot.language_hint = tk.language or "en"
                    slot.start_ms = tk.start_ms
                slot.final_text = _join_tokens(slot.final_text, tk.text)
                slot.end_ms = max(slot.end_ms, tk.end_ms)
                slot.last_activity_mono = now
                slot.endpoint_seen = False

                # Rule 3: Hard length / duration ceiling
                en_w, zh_c = _count_words_and_chars(slot.final_text)
                dur_sec = max(0.0, (slot.end_ms - slot.start_ms) / 1000.0)
                if en_w >= self.max_words or zh_c >= self.max_chars or dur_sec >= self.max_duration_sec:
                    flushed.append(self._pop_slot(channel, slot))
            else:
                interim_parts.append(tk.text)
                if not slot.speaker_label:
                    slot.speaker_label = spk
                    slot.start_ms = tk.start_ms
                slot.last_activity_mono = now

        slot.draft_text = "".join(interim_parts).strip()
        combined_draft = _join_tokens(slot.final_text, slot.draft_text)
        draft_snapshot = None
        if combined_draft:
            draft_snapshot = {
                "channel": channel,
                "speaker_label": slot.speaker_label or ("mic_local" if channel == "mic" else "1"),
                "raw_text": combined_draft,
                "start_ms": slot.start_ms,
                "language": _detect_dominant_language(combined_draft, slot.language_hint),
            }
        return flushed, draft_snapshot

    def mark_endpoint(self, channel: str, now_mono: float | None = None) -> list[CoalescedUtterance]:
        """Handle STT endpoint marker. Flush immediately if sentence looks complete & substantial."""
        now = now_mono if now_mono is not None else time.monotonic()
        slot = self._slot(channel)
        slot.endpoint_seen = True
        slot.draft_text = ""
        if not slot.final_text:
            return []
        en_w, zh_c = _count_words_and_chars(slot.final_text)
        # If it ends with strong punctuation and has enough substance (>= 8 words or >= 12 Chinese chars), flush quickly
        if not _looks_incomplete(slot.final_text) and (en_w >= 8 or zh_c >= 12):
            return [self._pop_slot(channel, slot)]
        slot.last_activity_mono = now
        return []

    def poll_timeouts(self, now_mono: float | None = None) -> list[CoalescedUtterance]:
        """Check all channels for silence-window timeout flushes (call periodically every ~300ms)."""
        now = now_mono if now_mono is not None else time.monotonic()
        flushed: list[CoalescedUtterance] = []
        for ch, slot in self._slots.items():
            if not slot.final_text:
                continue
            idle = now - slot.last_activity_mono
            threshold = (
                self.incomplete_pause_sec
                if _looks_incomplete(slot.final_text)
                else self.sentence_pause_sec
            )
            if slot.endpoint_seen:
                threshold = min(threshold, self.sentence_pause_sec)
            if idle >= threshold:
                flushed.append(self._pop_slot(ch, slot))
        return flushed

    def flush_all(self) -> list[CoalescedUtterance]:
        """Force-flush all buffered channels (on pause/stop/manual button)."""
        flushed: list[CoalescedUtterance] = []
        for ch, slot in self._slots.items():
            # Include any remaining draft text if stopping
            if not slot.final_text and slot.draft_text:
                slot.final_text = slot.draft_text
                slot.draft_text = ""
            if slot.final_text:
                flushed.append(self._pop_slot(ch, slot))
        return flushed

    def _pop_slot(self, channel: str, slot: _ChannelSlot) -> CoalescedUtterance:
        text = slot.final_text.strip()
        lang = _detect_dominant_language(text, slot.language_hint)
        out = CoalescedUtterance(
            channel=channel,
            speaker_label=slot.speaker_label or ("mic_local" if channel == "mic" else "1"),
            language=lang,
            text=text,
            start_ms=slot.start_ms,
            end_ms=max(slot.end_ms, slot.start_ms + 500),
        )
        slot.final_text = ""
        slot.draft_text = ""
        slot.speaker_label = ""
        slot.start_ms = 0
        slot.end_ms = 0
        slot.endpoint_seen = False
        return out
