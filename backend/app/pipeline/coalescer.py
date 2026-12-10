"""Same-speaker utterance coalescing state machine for slow/hesitant non-native speech."""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field

from app.stt.base import STTToken

_STRONG_END_PUNCT = set(".?!。？！")
_CLOSING_WRAP = set("\"'”’」』)）]】")
_CLAUSE_PUNCT = set(".?!。？！,;，；、")
_FILLER_ONLY_RE = re.compile(
    r"^[\s.,?!。，？！、…—\-~]+$|"
    r"^(?:(?:uh+|um+|er+|ah+|oh+|hm+|mm+[\-\s]?hm+|呃+|嗯+|啊+|哦+|哎+|唉+|那个|就是|然后)(?:[\s.,?!。，？！、…—\-~]+)?)+$",
    re.IGNORECASE,
)
_INCOMPLETE_TAILS_EN = {
    "and", "but", "or", "so", "because", "that", "which", "who", "where",
    "when", "if", "although", "though", "while", "with", "for", "to", "of",
    "in", "on", "at", "about", "like", "um", "uh", "actually", "basically",
}
_INCOMPLETE_TAILS_ZH = ("的", "了", "但是", "因为", "所以", "而且", "然后", "就是", "那个", "如果")


def _count_words_and_chars(text: str) -> tuple[int, int]:
    # Exclude standalone numbers so "第 1、2、3 步 OK" is not misclassified as English
    en_words = len(re.findall(r"[A-Za-z]+(?:['\-][A-Za-z]+)*", text))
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
    trimmed = s
    while trimmed and trimmed[-1] in _CLOSING_WRAP:
        trimmed = trimmed[:-1].rstrip()
    if trimmed and trimmed[-1] in _STRONG_END_PUNCT:
        return False
    # Check English trailing conjunction/preposition
    words = re.findall(r"[A-Za-z']+", trimmed.lower())
    if words and words[-1] in _INCOMPLETE_TAILS_EN:
        return True
    for tail in _INCOMPLETE_TAILS_ZH:
        if trimmed.endswith(tail):
            return True
    # Substantially complete unpunctuated clause -> treat as complete enough for normal pause flush
    en_w, zh_c = _count_words_and_chars(trimmed)
    if en_w >= 6 or zh_c >= 10:
        return False
    return True


def _is_pure_filler_noise(text: str) -> bool:
    s = text.strip()
    if not s:
        return True
    if _FILLER_ONLY_RE.match(s):
        return True
    en_w, zh_c = _count_words_and_chars(s)
    return (en_w + zh_c) <= 1 and s.lower() in {"uh", "um", "er", "ah", "mm", "嗯", "呃", "啊", "哦", "哎"}


def _ends_at_clean_boundary(text: str) -> bool:
    s = text.rstrip()
    return bool(s) and s[-1] in _CLAUSE_PUNCT


def _is_punct_or_space(text: str) -> bool:
    return not any(ch.isalnum() or "\u4e00" <= ch <= "\u9fff" for ch in text)


def _join_tokens(existing: str, addition: str, *, is_subword: bool = False) -> str:
    if not addition:
        return existing
    if is_subword:
        # Subword BPE tokens (e.g. Soniox) already carry exact leading spaces between words;
        # preserve verbatim so words like "Ok"+"ay" or "transl"+"ate" are NEVER split with spaces!
        if not existing:
            return addition.lstrip()
        return f"{existing}{addition}"
    if not existing:
        return addition.strip()
    # Phrase-level STT: add a space only between two ASCII words when no space is already present
    need_space = (
        existing[-1].isascii()
        and existing[-1].isalnum()
        and addition[0].isascii()
        and addition[0].isalnum()
    )
    if need_space:
        return f"{existing} {addition}"
    return f"{existing}{addition}"


@dataclass
class CoalescedUtterance:
    channel: str
    speaker_label: str
    language: str
    text: str
    start_ms: int
    end_ms: int
    draft_translation: str = ""


@dataclass
class _ChannelSlot:
    speaker_label: str = ""
    language_hint: str = "en"
    final_text: str = ""
    draft_text: str = ""
    draft_is_subword: bool = False
    final_translation: str = ""
    draft_translation: str = ""
    draft_trans_is_subword: bool = False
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
        sentence_pause_sec: float = 1.1,
        incomplete_pause_sec: float = 2.0,
        max_words: int = 120,
        max_chars: int = 240,
        max_duration_sec: float = 15.0,
        map_mic_single_speaker: bool = True,
    ) -> None:
        self.sentence_pause_sec = sentence_pause_sec
        self.incomplete_pause_sec = incomplete_pause_sec
        self.max_words = max_words
        self.max_chars = max_chars
        self.max_duration_sec = max_duration_sec
        self.map_mic_single_speaker = map_mic_single_speaker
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
        interim_trans_parts: list[str] = []
        saw_original = False
        saw_translation = False
        interim_is_subword = False
        interim_trans_is_subword = False

        for tk in tokens:
            raw_spk = (tk.speaker or "").strip()
            if channel == "mic" and self.map_mic_single_speaker and raw_spk in ("", "1", "mic_local"):
                spk = "mic_local"
            else:
                spk = raw_spk or "1"

            if tk.is_translation:
                # Hard gate: drop late-arriving orphan translation tokens when no original text is active in slot
                # so prior sentence's trailing translation NEVER leaks into the start of the next utterance!
                if not slot.final_text and not slot.draft_text:
                    continue
                # Only reject speaker mismatch when the translation token explicitly carries a speaker ID
                if raw_spk and slot.speaker_label and spk != slot.speaker_label:
                    continue
                saw_translation = True
                if tk.is_final:
                    slot.final_translation = _join_tokens(
                        slot.final_translation, tk.text, is_subword=tk.is_subword
                    )
                else:
                    interim_trans_parts.append(tk.text)
                    if tk.is_subword:
                        interim_trans_is_subword = True
                continue

            saw_original = True
            if tk.is_final:
                # Ignore spurious speaker-ID flip on pure punctuation / whitespace tokens
                if slot.final_text and slot.speaker_label and spk != slot.speaker_label:
                    if _is_punct_or_space(tk.text):
                        spk = slot.speaker_label
                    else:
                        # Rule 1: Genuine speaker switch -> flush prior speaker immediately
                        popped = self._pop_slot(channel, slot)
                        if popped:
                            flushed.append(popped)

                if not slot.final_text:
                    slot.speaker_label = spk
                    slot.language_hint = tk.language or "en"
                    slot.start_ms = tk.start_ms
                    slot.final_translation = ""
                    slot.draft_translation = ""
                elif slot.start_ms < 0 and tk.start_ms >= 0:
                    slot.start_ms = tk.start_ms
                slot.final_text = _join_tokens(slot.final_text, tk.text, is_subword=tk.is_subword)
                if tk.end_ms >= 0:
                    slot.end_ms = max(slot.end_ms, tk.end_ms)
                slot.last_activity_mono = now
                slot.endpoint_seen = False

                # Rule 3: Soft ceiling -> flush cleanly at next punctuation boundary so sentences
                # are never sliced mid-word; hard ceiling (max_duration + 6s) as absolute safety net.
                en_w, zh_c = _count_words_and_chars(slot.final_text)
                dur_sec = max(0.0, (slot.end_ms - max(0, slot.start_ms)) / 1000.0)
                soft_hit = (
                    en_w >= max(45, int(self.max_words * 0.65))
                    or zh_c >= max(85, int(self.max_chars * 0.60))
                    or dur_sec >= max(9.0, self.max_duration_sec * 0.72)
                )
                hard_hit = (
                    en_w >= int(self.max_words * 1.25)
                    or zh_c >= int(self.max_chars * 1.25)
                    or dur_sec >= (self.max_duration_sec + 6.0)
                )
                if hard_hit or (soft_hit and _ends_at_clean_boundary(slot.final_text)):
                    popped = self._pop_slot(channel, slot)
                    if popped:
                        flushed.append(popped)
            else:
                # Do not mix a different speaker's interim draft into the previous speaker's finalized bubble
                if slot.final_text and slot.speaker_label and spk != slot.speaker_label and not _is_punct_or_space(tk.text):
                    continue
                interim_parts.append(tk.text)
                if tk.is_subword:
                    interim_is_subword = True
                if not slot.speaker_label:
                    slot.speaker_label = spk
                    slot.start_ms = tk.start_ms
                slot.last_activity_mono = now

        if saw_original:
            slot.draft_text = "".join(interim_parts)
            slot.draft_is_subword = interim_is_subword
        if saw_translation:
            slot.draft_translation = "".join(interim_trans_parts)
            slot.draft_trans_is_subword = interim_trans_is_subword

        combined_draft = _join_tokens(
            slot.final_text, slot.draft_text, is_subword=slot.draft_is_subword
        ).strip()
        combined_trans = _join_tokens(
            slot.final_translation, slot.draft_translation, is_subword=slot.draft_trans_is_subword
        ).strip()
        default_spk = "mic_local" if (channel == "mic" and self.map_mic_single_speaker) else "1"
        draft_snapshot = None
        if combined_draft:
            draft_snapshot = {
                "channel": channel,
                "speaker_label": slot.speaker_label or default_spk,
                "raw_text": combined_draft,
                "draft_translation": combined_trans,
                "start_ms": slot.start_ms,
                "language": _detect_dominant_language(combined_draft, slot.language_hint),
            }
        return flushed, draft_snapshot

    def mark_endpoint(self, channel: str, now_mono: float | None = None) -> list[CoalescedUtterance]:
        """Handle STT endpoint marker. Flush immediately when utterance is a complete thought."""
        now = now_mono if now_mono is not None else time.monotonic()
        slot = self._slot(channel)
        slot.endpoint_seen = True
        slot.draft_text = ""
        if not slot.final_text:
            return []
        en_w, zh_c = _count_words_and_chars(slot.final_text)
        # Flush eagerly on substantial complete thoughts (>= 16 English words or >= 24 Chinese chars);
        # shorter fragments wait briefly for the pause window to coalesce cleanly.
        if not _looks_incomplete(slot.final_text) and (en_w >= 16 or zh_c >= 24):
            popped = self._pop_slot(channel, slot)
            return [popped] if popped else []
        slot.last_activity_mono = now
        return []

    def poll_timeouts(self, now_mono: float | None = None) -> list[CoalescedUtterance]:
        """Check all channels for silence-window timeout flushes (call periodically every ~300ms)."""
        now = now_mono if now_mono is not None else time.monotonic()
        flushed: list[CoalescedUtterance] = []
        for ch, slot in self._slots.items():
            idle = now - slot.last_activity_mono
            if not slot.final_text:
                # Clear stale interim-only ghosts that never finalized after 4.5s of silence
                if slot.draft_text and idle >= 4.5:
                    slot.draft_text = ""
                    slot.draft_translation = ""
                    slot.speaker_label = ""
                    slot.start_ms = 0
                continue
            threshold = (
                self.incomplete_pause_sec
                if _looks_incomplete(slot.final_text)
                else self.sentence_pause_sec
            )
            if slot.endpoint_seen:
                threshold = min(threshold, self.sentence_pause_sec)
            if idle >= threshold:
                popped = self._pop_slot(ch, slot)
                if popped:
                    flushed.append(popped)
        return flushed

    def flush_all(self) -> list[CoalescedUtterance]:
        """Force-flush all buffered channels (on pause/stop/manual button), preserving trailing draft."""
        flushed: list[CoalescedUtterance] = []
        for ch, slot in self._slots.items():
            if slot.draft_text:
                slot.final_text = _join_tokens(
                    slot.final_text, slot.draft_text, is_subword=slot.draft_is_subword
                )
                slot.draft_text = ""
            if slot.final_text:
                popped = self._pop_slot(ch, slot)
                if popped:
                    flushed.append(popped)
        return flushed

    def _pop_slot(self, channel: str, slot: _ChannelSlot) -> CoalescedUtterance | None:
        text = slot.final_text.strip()
        draft_trans = _join_tokens(
            slot.final_translation, slot.draft_translation, is_subword=slot.draft_trans_is_subword
        ).strip()
        lang = _detect_dominant_language(text, slot.language_hint)
        default_spk = "mic_local" if (channel == "mic" and self.map_mic_single_speaker) else "1"
        speaker_label = slot.speaker_label or default_spk
        start_ms = max(0, slot.start_ms)
        end_ms = max(slot.end_ms, start_ms + 500)

        slot.final_text = ""
        slot.draft_text = ""
        slot.draft_is_subword = False
        slot.final_translation = ""
        slot.draft_translation = ""
        slot.draft_trans_is_subword = False
        slot.speaker_label = ""
        slot.start_ms = 0
        slot.end_ms = 0
        slot.endpoint_seen = False

        if not text or _is_pure_filler_noise(text):
            return None

        return CoalescedUtterance(
            channel=channel,
            speaker_label=speaker_label,
            language=lang,
            text=text,
            start_ms=start_ms,
            end_ms=end_ms,
            draft_translation=draft_trans,
        )
