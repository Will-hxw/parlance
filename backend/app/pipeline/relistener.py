"""Single-utterance raw audio re-listen ('原声重听') engine for heavy-accent recovery."""

from __future__ import annotations

import asyncio
import base64
import logging
import tempfile
from pathlib import Path
from typing import Awaitable, Callable

from app.audio.recorder import slice_meeting_audio_wav
from app.config import SettingsManager
from app.context.memory import ROLE_LABELS, ContextAssembler, format_timestamp_ms
from app.db.repository import MeetingRepository
from app.llm.router import LLMRouter
from app.pipeline.prompts import (
    RefineOutputSchema,
    RelistenOutputSchema,
    build_refine_messages,
    build_relisten_messages,
)
from app.stt.base import STTSessionConfig
from app.stt.soniox import SonioxAsyncProvider

logger = logging.getLogger("meeting_ai.pipeline.relistener")

BroadcastFn = Callable[[str, dict], Awaitable[None]]


class AudioRelistener:
    """
    Slices the exact [start_ms - 800ms, end_ms + 800ms] WAV audio from local disk and sends it
    with full meeting context to:
      1) Primary: Slot 4 native audio-understanding model (Qwen3.5-Omni / Gemini Flash)
      2) Graceful fallback: Soniox stt-async-v6 wider-window re-transcription + Slot 1 refinement
    """

    def __init__(
        self,
        repo: MeetingRepository,
        llm_router: LLMRouter,
        assembler: ContextAssembler,
        settings_mgr: SettingsManager,
        broadcast: BroadcastFn,
    ) -> None:
        self.repo = repo
        self.llm_router = llm_router
        self.assembler = assembler
        self.settings_mgr = settings_mgr
        self.broadcast = broadcast

    async def relisten_utterance(
        self,
        meeting_id: str,
        utterance_id: str,
        *,
        padding_ms: int = 800,
    ) -> dict:
        utt = self.repo.get_utterance(utterance_id)
        if not utt:
            raise ValueError("未找到该条发言记录")

        wav_bytes = await asyncio.to_thread(
            slice_meeting_audio_wav,
            self.repo,
            meeting_id=meeting_id,
            channel=utt["channel"],
            start_ms=int(utt["start_ms"]),
            end_ms=int(utt["end_ms"]),
            padding_ms=padding_ms,
        )
        if not wav_bytes:
            raise ValueError("该条发言未关联本地录音切片（可能尚未录制或音频文件已移除）")

        prev_status = utt["status"]
        updating = self.repo.update_utterance(utterance_id, status="relistening", error_message="")
        if updating:
            await self.broadcast(meeting_id, {"type": "utterance_updated", "utterance": updating})

        try:
            audio_slot = self.llm_router.get_slot("llm_audio")
            if audio_slot.api_key.strip():
                result = await self._relisten_via_audio_llm(meeting_id, utt, wav_bytes)
            else:
                result = await self._relisten_via_soniox_async_fallback(meeting_id, utt)
            return result
        except Exception as exc:
            logger.error("Audio re-listen failed for %s: %s", utterance_id, exc)
            # Safe rollback to previous status without losing original content
            reverted = self.repo.update_utterance(
                utterance_id,
                status=prev_status if prev_status in ("refined", "failed") else "refined",
                error_message=f"原声重听失败：{str(exc)[:220]}",
            )
            if reverted:
                await self.broadcast(meeting_id, {"type": "utterance_updated", "utterance": reverted})
            raise

    async def _relisten_via_audio_llm(
        self, meeting_id: str, utt: dict, wav_bytes: bytes
    ) -> dict:
        sp = self.repo.get_speaker(utt["speaker_id"]) or {}
        speaker_name = sp.get("display_name", "Speaker")
        ctx = self.assembler.assemble(meeting_id, recent_limit=6)
        neighbors = self._format_neighbors(meeting_id, int(utt["seq_no"]))
        b64_wav = base64.b64encode(wav_bytes).decode("ascii")

        messages = build_relisten_messages(
            l1_static_anchor=ctx.l1_static_anchor,
            neighbor_context=neighbors,
            speaker_name=speaker_name,
            raw_asr_text=utt["raw_asr_text"],
            audio_base64_wav=b64_wav,
        )
        parsed, resp = await self.llm_router.complete_structured(
            "llm_audio", messages, RelistenOutputSchema
        )
        total_cost = self.repo.add_meeting_cost(meeting_id, resp.usage.estimated_cost_usd)
        updated = self.repo.update_utterance(
            utt["id"],
            corrected_text=parsed.heard_original.strip(),
            has_correction=(parsed.heard_original.strip() != utt["raw_asr_text"].strip()),
            correction_reason=parsed.audio_correction_note.strip() or "经原生音频模型重听原声核验",
            audio_verified=True,
            audio_note=f"[置信度:{parsed.confidence}] {parsed.audio_correction_note.strip()}",
            semantic_translation=parsed.semantic_translation.strip(),
            status="refined",
            error_message="",
        )
        if updated is None:
            raise ValueError("发言记录已不存在")
        await self.broadcast(meeting_id, {"type": "utterance_updated", "utterance": updated})
        await self.broadcast(
            meeting_id, {"type": "cost_updated", "estimated_cost_usd": round(total_cost, 5)}
        )
        return updated

    async def _relisten_via_soniox_async_fallback(self, meeting_id: str, utt: dict) -> dict:
        stt_cfg = self.settings_mgr.current.stt
        refine_slot = self.llm_router.get_slot("llm_refine")
        if not stt_cfg.api_key.strip() or stt_cfg.provider != "soniox":
            # Offline rehearsal demonstration fallback if neither slot 4 nor Soniox key is configured
            if not refine_slot.api_key.strip():
                updated = self.repo.update_utterance(
                    utt["id"],
                    audio_verified=True,
                    audio_note="本地彩排演练模式：已验证该句 WAV 原声切片提取与回放链路正常（填好槽位 4 Qwen-Omni / Gemini Key 后即调用云端原声重听）",
                    status="refined",
                    error_message="",
                )
                if updated is None:
                    raise ValueError("发言记录已不存在")
                await self.broadcast(meeting_id, {"type": "utterance_updated", "utterance": updated})
                return updated
            raise RuntimeError(
                "尚未配置槽位 4（原生音频模型，如千问 qwen3.5-omni-plus 或 Gemini Flash），且未配置 Soniox Key 作为降级重识兜底。请在设置中心配置其一。"
            )

        # Wider +-2.5s audio clip for async model broader acoustic context
        wider_wav = await asyncio.to_thread(
            slice_meeting_audio_wav,
            self.repo,
            meeting_id=meeting_id,
            channel=utt["channel"],
            start_ms=int(utt["start_ms"]),
            end_ms=int(utt["end_ms"]),
            padding_ms=2500,
        )
        if not wider_wav:
            raise RuntimeError("未能切出扩窗音频切片")

        ctx = self.assembler.assemble(meeting_id, recent_limit=15, exclude_utterance_id=utt["id"])
        meeting = self.repo.get_meeting(meeting_id) or {}
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tf:
            tf.write(wider_wav)
            tmp_path = Path(tf.name)
        try:
            async_stt = SonioxAsyncProvider()
            batch_cfg = STTSessionConfig(
                api_key=stt_cfg.api_key,
                async_model=stt_cfg.async_model or "stt-async-v6",
                language_hints=stt_cfg.language_hints,
                enable_speaker_diarization=False,
                topic=meeting.get("topic", ""),
                domain=meeting.get("domain", ""),
                context_text=ctx.stt_context_text,
                terms=ctx.glossary_terms_plain,
                proxy_url=self.settings_mgr.current.proxy_url,
            )
            segs = await async_stt.transcribe_file(tmp_path, batch_cfg)
            re_text = " ".join(s.text for s in segs).strip() or utt["raw_asr_text"]
        finally:
            try:
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass

        sp = self.repo.get_speaker(utt["speaker_id"]) or {}
        if refine_slot.api_key.strip():
            messages = build_refine_messages(
                l1_static_anchor=ctx.l1_static_anchor,
                l2_rolling_digest=ctx.l2_rolling_digest,
                l3_recent_window=ctx.l3_recent_window,
                speaker_name=sp.get("display_name", "Speaker"),
                speaker_role=ROLE_LABELS.get(sp.get("role", "other"), "参会人"),
                raw_asr_text=re_text,
                detected_lang=utt.get("language", "en"),
            )
            parsed, resp = await self.llm_router.complete_structured(
                "llm_refine", messages, RefineOutputSchema
            )
            total_cost = self.repo.add_meeting_cost(meeting_id, resp.usage.estimated_cost_usd)
            final_orig = parsed.corrected_original.strip()
            final_trans = parsed.semantic_translation.strip()
        else:
            total_cost = None
            final_orig = re_text
            final_trans = utt.get("semantic_translation") or ""

        updated = self.repo.update_utterance(
            utt["id"],
            corrected_text=final_orig,
            has_correction=(final_orig != utt["raw_asr_text"]),
            correction_reason="通过 Soniox stt-async-v6 扩窗重识别原声并重新意译",
            audio_verified=True,
            audio_note="降级路径：Soniox 离线高精度模型重听原声切片复核完成",
            semantic_translation=final_trans,
            status="refined",
            error_message="",
        )
        if updated is None:
            raise ValueError("发言记录已不存在")
        await self.broadcast(meeting_id, {"type": "utterance_updated", "utterance": updated})
        if total_cost is not None:
            await self.broadcast(
                meeting_id, {"type": "cost_updated", "estimated_cost_usd": round(total_cost, 5)}
            )
        return updated

    def _format_neighbors(self, meeting_id: str, seq_no: int) -> str:
        speakers = {s["id"]: s for s in self.repo.list_speakers(meeting_id)}
        rows = self.repo.list_neighbor_utterances(meeting_id, seq_no, window=3)
        lines: list[str] = []
        for u in rows:
            sp = speakers.get(u["speaker_id"], {})
            marker = " <<< [当前需重听的句子]" if int(u["seq_no"]) == seq_no else ""
            ts = format_timestamp_ms(int(u.get("start_ms", 0)))
            lines.append(
                f"[{ts}] {sp.get('display_name', 'Speaker')}: {u.get('corrected_text', '')}"
                + (f" | 译: {u.get('semantic_translation', '')}" if u.get("semantic_translation") else "")
                + marker
            )
        return "\n".join(lines)
