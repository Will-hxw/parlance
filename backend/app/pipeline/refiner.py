"""Ordered concurrent Stage-2 contextual correction & semantic translation worker queue."""

from __future__ import annotations

import asyncio
import logging
from typing import Awaitable, Callable

from app.context.memory import ROLE_LABELS, ContextAssembler
from app.db.repository import MeetingRepository
from app.llm.router import LLMRouter
from app.pipeline.prompts import RefineOutputSchema, build_refine_messages

logger = logging.getLogger("meeting_ai.pipeline.refiner")

BroadcastFn = Callable[[str, dict], Awaitable[None]]


class RefinementQueue:
    """
    Bounded async worker pool that upgrades utterances in-place by utterance_id
    without ever reordering the timeline or blocking subsequent utterances on error.
    """

    def __init__(
        self,
        repo: MeetingRepository,
        llm_router: LLMRouter,
        assembler: ContextAssembler,
        broadcast: BroadcastFn,
        concurrency: int = 3,
    ) -> None:
        self.repo = repo
        self.llm_router = llm_router
        self.assembler = assembler
        self.broadcast = broadcast
        self.concurrency = max(1, concurrency)
        self._queue: asyncio.Queue[tuple[str, str, dict | None]] = asyncio.Queue()
        self._workers: list[asyncio.Task] = []
        self._running = False
        self._cache_stats: dict[str, tuple[int, int]] = {}  # meeting_id -> (prompt_total, cached_total)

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
    ) -> None:
        if not self._running:
            self.start()
        await self._queue.put((meeting_id, utterance_id, offline_fallback))

    async def refine_now(
        self,
        meeting_id: str,
        utterance_id: str,
        offline_fallback: dict | None = None,
    ) -> dict | None:
        """Execute Stage-2 refinement immediately for one utterance (used by manual retry)."""
        utt = self.repo.get_utterance(utterance_id)
        if not utt:
            return None
        sp = self.repo.get_speaker(utt["speaker_id"]) or {}
        speaker_name = sp.get("display_name", "Speaker")
        speaker_role = ROLE_LABELS.get(sp.get("role", "other"), "参会人")

        updated = self.repo.update_utterance(utterance_id, status="refining", error_message="")
        if updated:
            await self.broadcast(meeting_id, {"type": "utterance_updated", "utterance": updated})

        # If user hasn't configured an LLM key yet and rehearsal provided offline fallback, apply it cleanly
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
                meeting_id, recent_limit=18, exclude_utterance_id=utterance_id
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
            prev_p, prev_c = self._cache_stats.get(meeting_id, (0, 0))
            p_tot = prev_p + resp.usage.prompt_tokens
            c_tot = prev_c + resp.usage.cached_tokens
            self._cache_stats[meeting_id] = (p_tot, c_tot)

            total_cost = self.repo.add_meeting_cost(meeting_id, resp.usage.estimated_cost_usd)

            # Never overwrite manual edits made by the user while Stage-2 was in flight
            latest_utt = self.repo.get_utterance(utterance_id)
            if not latest_utt:
                return None
            if latest_utt.get("user_edited"):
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
            meeting_id, utterance_id, fallback = await self._queue.get()
            try:
                await self.refine_now(meeting_id, utterance_id, offline_fallback=fallback)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Unexpected error in refinement worker %d", worker_id)
            finally:
                self._queue.task_done()
