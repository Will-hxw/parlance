"""Priority-ordered concurrent Stage-2 contextual correction & semantic translation worker queue."""

from __future__ import annotations

import asyncio
import itertools
import logging
from typing import Awaitable, Callable

from app.context.memory import ROLE_LABELS, ContextAssembler
from app.db.repository import MeetingRepository
from app.llm.router import LLMRouter
from app.pipeline.coalescer import _count_words_and_chars
from app.pipeline.prompts import RefineOutputSchema, build_refine_messages

logger = logging.getLogger("meeting_ai.pipeline.refiner")

BroadcastFn = Callable[[str, dict], Awaitable[None]]


def _is_same_language_echo(orig: str, trans: str) -> tuple[bool, str]:
    """
    Detect accidental same-language translation (English -> English or Chinese -> Chinese).
    Returns (is_echo, required_target_hint).
    """
    orig_en, orig_zh = _count_words_and_chars(orig)
    trans_en, trans_zh = _count_words_and_chars(trans)
    if (orig_en + orig_zh) < 4 or (trans_en + trans_zh) < 3:
        return False, ""
    orig_is_zh = orig_zh > orig_en
    trans_is_zh = trans_zh > trans_en
    if orig_is_zh and trans_is_zh and trans_en <= max(2, trans_zh // 3):
        return True, "原话以中文为主，semantic_translation 必须翻译成地道流畅的【日常口语英文】，严禁输出中文！"
    if (not orig_is_zh) and (not trans_is_zh) and trans_zh <= max(1, trans_en // 4):
        return True, "原话以英文为主，semantic_translation 必须翻译成自然口语的【简体中文】，严禁输出英文！"
    return False, ""


class RefinementQueue:
    """
    Priority-bounded async worker pool that upgrades utterances in-place by utterance_id:
    - Live recordings run at priority=0; offline batch imports run at priority=10 so imports never starve live speech.
    - Per-utterance asyncio.Lock prevents race conditions with manual retry & audio relisten.
    - Strict causal L3 history (before_seq_no) guarantees imports/retries never see future sentences.
    - Protects both user_edited AND audio_verified records from being overwritten by delayed Stage-2 calls.
    """

    def __init__(
        self,
        repo: MeetingRepository,
        llm_router: LLMRouter,
        assembler: ContextAssembler,
        broadcast: BroadcastFn,
        concurrency: int = 3,
        utterance_locks: dict[str, asyncio.Lock] | None = None,
    ) -> None:
        self.repo = repo
        self.llm_router = llm_router
        self.assembler = assembler
        self.broadcast = broadcast
        self.concurrency = max(1, concurrency)
        self._queue: asyncio.PriorityQueue[tuple[int, int, str, str, dict | None]] = asyncio.PriorityQueue()
        self._seq_counter = itertools.count()
        self._workers: list[asyncio.Task] = []
        self._running = False
        self._cache_stats: dict[str, tuple[int, int]] = {}  # meeting_id -> (prompt_total, cached_total)
        self._cancelled_meetings: set[str] = set()
        self._utterance_locks: dict[str, asyncio.Lock] = utterance_locks if utterance_locks is not None else {}

    def _get_utt_lock(self, utterance_id: str) -> asyncio.Lock:
        lock = self._utterance_locks.get(utterance_id)
        if lock is None:
            lock = asyncio.Lock()
            self._utterance_locks[utterance_id] = lock
        return lock

    def cancel_meeting(self, meeting_id: str) -> None:
        self._cancelled_meetings.add(meeting_id)
        self._cache_stats.pop(meeting_id, None)

    def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._workers = [
            asyncio.create_task(self._worker_loop(i), name=f"refiner-{i}")
            for i in range(self.concurrency)
        ]

    async def stop(self) -> None:
        self._running = False
        for w in self._workers:
            w.cancel()
        for w in self._workers:
            try:
                await w
            except (asyncio.CancelledError, Exception):
                pass
        self._workers.clear()

    async def enqueue(
        self,
        meeting_id: str,
        utterance_id: str,
        offline_fallback: dict | None = None,
        *,
        priority: int = 0,
    ) -> None:
        self._cancelled_meetings.discard(meeting_id)
        if not self._running:
            self.start()
        await self._queue.put(
            (int(priority), next(self._seq_counter), meeting_id, utterance_id, offline_fallback)
        )

    async def resume_pending_from_db(self, limit: int = 120) -> int:
        """Re-enqueue utterances left in 'queued' after an abrupt crash/restart (low priority)."""
        slot_cfg = self.llm_router.get_slot("llm_refine")
        pending = self.repo.list_queued_utterances(limit=limit)
        if not pending:
            return 0
        if not slot_cfg.api_key.strip():
            for u in pending:
                self.repo.update_utterance(
                    u["id"],
                    status="failed",
                    error_message="上次服务退出时尚未精译，配置槽位 1 Key 后可点击重试",
                )
            return 0
        count = 0
        for u in pending:
            await self.enqueue(u["meeting_id"], u["id"], priority=12)
            count += 1
        return count

    async def refine_now(
        self,
        meeting_id: str,
        utterance_id: str,
        offline_fallback: dict | None = None,
        *,
        force_overwrite_verified: bool = False,
    ) -> dict | None:
        """Execute Stage-2 refinement immediately for one utterance with per-utterance mutual exclusion."""
        if meeting_id in self._cancelled_meetings:
            return None
        async with self._get_utt_lock(utterance_id):
            return await self._refine_locked(
                meeting_id,
                utterance_id,
                offline_fallback=offline_fallback,
                force_overwrite_verified=force_overwrite_verified,
            )

    async def _refine_locked(
        self,
        meeting_id: str,
        utterance_id: str,
        offline_fallback: dict | None = None,
        *,
        force_overwrite_verified: bool = False,
    ) -> dict | None:
        utt = self.repo.get_utterance(utterance_id)
        if not utt:
            return None
        if not force_overwrite_verified and (utt.get("user_edited") or utt.get("audio_verified")):
            if utt.get("status") != "refined":
                updated = self.repo.update_utterance(utterance_id, status="refined", error_message="")
                if updated:
                    await self.broadcast(meeting_id, {"type": "utterance_updated", "utterance": updated})
                return updated
            return utt

        sp = self.repo.get_speaker(utt["speaker_id"]) or {}
        speaker_name = sp.get("display_name", "Speaker")
        speaker_role = ROLE_LABELS.get(sp.get("role", "other"), "参会人")

        updated = self.repo.update_utterance(utterance_id, status="refining", error_message="")
        if updated:
            await self.broadcast(meeting_id, {"type": "utterance_updated", "utterance": updated})

        # Offline rehearsal fallback when user hasn't entered an LLM key yet
        slot_cfg = self.llm_router.get_slot("llm_refine")
        if not slot_cfg.api_key.strip() and offline_fallback:
            await asyncio.sleep(0.45)
            updated = self.repo.update_utterance(
                utterance_id,
                corrected_text=offline_fallback["corrected_original"],
                has_correction=offline_fallback["has_correction"],
                correction_reason=offline_fallback["correction_reason"],
                semantic_translation=offline_fallback["semantic_translation"],
                status="refined",
                error_message="",
            )
            if updated:
                await self.broadcast(meeting_id, {"type": "utterance_updated", "utterance": updated})
            return updated

        try:
            ctx = self.assembler.assemble(
                meeting_id,
                recent_limit=18,
                exclude_utterance_id=utterance_id,
                before_seq_no=int(utt.get("seq_no") or 0) or None,
            )
            messages = build_refine_messages(
                l1_static_anchor=ctx.l1_static_anchor,
                l2_rolling_digest=ctx.l2_rolling_digest,
                l3_recent_window=ctx.l3_recent_window,
                speaker_name=speaker_name,
                speaker_role=speaker_role,
                raw_asr_text=utt["raw_asr_text"],
                detected_lang=utt.get("language", "en"),
            )
            parsed, resp = await self.llm_router.complete_structured(
                "llm_refine", messages, RefineOutputSchema
            )

            # Guardrail: auto-correct accidental same-language echo (EN->EN or ZH->ZH) once
            is_echo, force_note = _is_same_language_echo(
                parsed.corrected_original, parsed.semantic_translation
            )
            if is_echo:
                logger.warning(
                    "Same-language echo detected for utterance %s; retrying once with forced target language",
                    utterance_id,
                )
                retry_msgs = build_refine_messages(
                    l1_static_anchor=ctx.l1_static_anchor,
                    l2_rolling_digest=ctx.l2_rolling_digest,
                    l3_recent_window=ctx.l3_recent_window,
                    speaker_name=speaker_name,
                    speaker_role=speaker_role,
                    raw_asr_text=utt["raw_asr_text"],
                    detected_lang=utt.get("language", "en"),
                    forced_target_note=force_note,
                )
                parsed2, resp2 = await self.llm_router.complete_structured(
                    "llm_refine", retry_msgs, RefineOutputSchema
                )
                resp.usage.prompt_tokens += resp2.usage.prompt_tokens
                resp.usage.completion_tokens += resp2.usage.completion_tokens
                resp.usage.cached_tokens += resp2.usage.cached_tokens
                resp.usage.estimated_cost_usd += resp2.usage.estimated_cost_usd
                parsed = parsed2

            prev_p, prev_c = self._cache_stats.get(meeting_id, (0, 0))
            p_tot = prev_p + resp.usage.prompt_tokens
            c_tot = prev_c + resp.usage.cached_tokens
            self._cache_stats[meeting_id] = (p_tot, c_tot)

            total_cost = self.repo.add_meeting_cost(meeting_id, resp.usage.estimated_cost_usd)

            # Never overwrite manual edits OR higher-accuracy audio_verified results
            latest_utt = self.repo.get_utterance(utterance_id)
            if not latest_utt:
                return None
            if (not force_overwrite_verified) and (
                latest_utt.get("user_edited") or latest_utt.get("audio_verified")
            ):
                updated = self.repo.update_utterance(utterance_id, status="refined", error_message="")
            else:
                updated = self.repo.update_utterance(
                    utterance_id,
                    language=parsed.language,
                    corrected_text=parsed.corrected_original.strip(),
                    has_correction=parsed.has_correction,
                    correction_reason=parsed.correction_reason.strip() if parsed.has_correction else "",
                    semantic_translation=parsed.semantic_translation.strip(),
                    status="refined",
                    error_message="",
                )
            if updated:
                await self.broadcast(meeting_id, {"type": "utterance_updated", "utterance": updated})
            cache_rate = round(100.0 * c_tot / p_tot, 1) if p_tot > 0 else 0.0
            await self.broadcast(
                meeting_id,
                {
                    "type": "cost_updated",
                    "estimated_cost_usd": round(total_cost, 5),
                    "cache_hit_rate": cache_rate,
                },
            )
            return updated
        except Exception as exc:
            logger.error("Stage-2 refinement failed for utterance %s: %s", utterance_id, exc)
            failed = self.repo.update_utterance(
                utterance_id,
                status="failed",
                error_message=str(exc)[:300],
            )
            if failed:
                await self.broadcast(meeting_id, {"type": "utterance_updated", "utterance": failed})
            return failed

    async def _worker_loop(self, worker_id: int) -> None:
        while self._running:
            _prio, _order, meeting_id, utterance_id, fallback = await self._queue.get()
            try:
                if meeting_id in self._cancelled_meetings:
                    continue
                await self.refine_now(meeting_id, utterance_id, offline_fallback=fallback)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unexpected error in refinement worker %d", worker_id)
            finally:
                self._queue.task_done()
