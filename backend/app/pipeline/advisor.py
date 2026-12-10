"""Real-time AI Meeting Advisor Cards, Live Digest rolling cognition, and Always-On Copilot Chat."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable

from app.config import UPLOADS_DIR
from app.context.memory import ContextAssembler, format_timestamp_ms
from app.db.repository import MeetingRepository
from app.llm.router import LLMRouter
from app.pipeline.prompts import (
    AdvisorCardSchema,
    LiveDigestSchema,
    build_advisor_card_messages,
    build_copilot_chat_messages,
    build_live_digest_messages,
)

logger = logging.getLogger("meeting_ai.pipeline.advisor")

BroadcastFn = Callable[[str, dict], Awaitable[None]]


def _resolve_safe_upload_image(image_path: str) -> Path | None:
    """Ensure any user-supplied image_path resolves strictly inside UPLOADS_DIR."""
    if not image_path or not image_path.strip():
        return None
    try:
        base = UPLOADS_DIR.resolve()
        candidate = Path(image_path).resolve()
        if candidate.is_relative_to(base) and candidate.is_file():
            return candidate
    except Exception:
        return None
    return None


class MeetingAdvisorEngine:
    def __init__(
        self,
        repo: MeetingRepository,
        llm_router: LLMRouter,
        assembler: ContextAssembler,
        broadcast: BroadcastFn,
    ) -> None:
        self.repo = repo
        self.llm_router = llm_router
        self.assembler = assembler
        self.broadcast = broadcast
        self._digest_locks: dict[str, asyncio.Lock] = {}

    def _get_digest_lock(self, meeting_id: str) -> asyncio.Lock:
        lock = self._digest_locks.get(meeting_id)
        if lock is None:
            lock = asyncio.Lock()
            self._digest_locks[meeting_id] = lock
        return lock

    def _format_range_label(self, utts: list[dict[str, Any]]) -> str:
        if not utts:
            return ""
        s_ms = min(int(u.get("start_ms", 0)) for u in utts)
        e_ms = max(int(u.get("end_ms") or u.get("start_ms", 0)) for u in utts)
        s_str = format_timestamp_ms(s_ms)
        e_str = format_timestamp_ms(e_ms)
        if s_str == e_str or len(utts) == 1:
            return f"{s_str}（共 {len(utts)} 条）"
        return f"{s_str} – {e_str}（共 {len(utts)} 条）"

    def _format_utterances_block(
        self, utts: list[dict[str, Any]], speakers: dict[str, dict[str, Any]]
    ) -> str:
        lines: list[str] = []
        for u in utts:
            sp = speakers.get(u["speaker_id"], {})
            ts = format_timestamp_ms(int(u.get("start_ms", 0)))
            orig = u.get("corrected_text") or u.get("raw_asr_text") or ""
            trans = u.get("semantic_translation") or u.get("draft_translation") or ""
            if trans:
                lines.append(f"[{ts}] {sp.get('display_name', 'Speaker')}: {orig}\n  意译: {trans}")
            else:
                lines.append(f"[{ts}] {sp.get('display_name', 'Speaker')}: {orig}")
        return "\n".join(lines)

    def _summarize_recent_advisor_cards(self, meeting_id: str, limit: int = 3) -> str:
        cards = self.repo.list_advisor_cards(meeting_id, limit=limit)
        if not cards:
            return ""
        blocks: list[str] = []
        for idx, c in enumerate(cards, start=1):
            r_start = c.get("range_start_ms")
            r_end = c.get("range_end_ms")
            span = ""
            if r_start is not None:
                s_s = format_timestamp_ms(int(r_start))
                e_s = format_timestamp_ms(int(r_end if r_end is not None else r_start))
                span = f"({s_s}–{e_s}) " if s_s != e_s else f"({s_s}) "
            lines = [f"{idx}. {span}[{c.get('topic_tag', '洞察')}] {c.get('insight_zh', '')}"]
            for qi, q in enumerate(c.get("questions") or [], start=1):
                angle = q.get("angle_zh", "") if isinstance(q, dict) else ""
                en = q.get("speakable_en", "") if isinstance(q, dict) else ""
                lines.append(f"   - 建议追问{qi}：{angle} | 英文：\"{en}\"")
            blocks.append("\n".join(lines))
        return "\n".join(blocks)[:2000]

    async def generate_advisor_card(
        self,
        meeting_id: str,
        *,
        trigger_type: str = "manual",
        utterance_ids: list[str] | None = None,
        action_hint: str = "",
    ) -> dict[str, Any]:
        """Generate an incremental Advisor Card with strict old-vs-new boundary & recording range."""
        speakers = {s["id"]: s for s in self.repo.list_speakers(meeting_id)}
        all_utts = self.repo.list_utterances(meeting_id)
        existing_cards = self.repo.list_advisor_cards(meeting_id)

        # Compute incremental watermark from previous timeline-wide cards (auto/manual)
        last_advisor_seq = max(
            (
                int(c.get("last_utterance_seq") or 0)
                for c in existing_cards
                if c.get("trigger_type") in ("auto", "manual")
            ),
            default=0,
        )

        target_utts: list[dict] = []
        effective_hint = action_hint
        if utterance_ids:
            id_set = set(utterance_ids)
            target_utts = [u for u in all_utts if u["id"] in id_set]
        else:
            unseen = [u for u in all_utts if int(u["seq_no"]) > last_advisor_seq]
            if unseen:
                target_utts = unseen[-12:]
            else:
                target_utts = all_utts[-6:]
                if target_utts and existing_cards and not effective_hint:
                    effective_hint = (
                        "以上发言此前已出过参谋卡，用户主动再次点击分析：请换一个完全不同或更深一层的切入角度剖析，切勿重复旧卡观点。"
                    )

        if not target_utts:
            raise ValueError("当前还没有发言记录，请先开始录音或导入音频后再分析。")

        # Split bridge context (up to 5 already-analyzed utterances immediately before target_utts)
        first_target_seq = min(int(u["seq_no"]) for u in target_utts)
        bridge_utts = [u for u in all_utts if int(u["seq_no"]) < first_target_seq][-5:]

        focus_text = self._format_utterances_block(target_utts, speakers)
        bridge_text = self._format_utterances_block(bridge_utts, speakers)
        target_range_label = self._format_range_label(target_utts)

        latest_digest = self.repo.get_latest_digest(meeting_id)
        digest_range_label = ""
        if latest_digest and latest_digest.get("covered_end_ms") is not None:
            digest_range_label = (
                f"已覆盖 00:00 – {format_timestamp_ms(int(latest_digest['covered_end_ms']))}"
                f" · 截至第 {latest_digest.get('last_utterance_seq', 0)} 句"
            )

        # Offline rehearsal demo fallback if user hasn't entered an LLM key yet
        advisor_slot = self.llm_router.get_slot("llm_advisor")
        if not advisor_slot.api_key.strip():
            card = self.repo.create_advisor_card(
                meeting_id=meeting_id,
                trigger_type=trigger_type,
                source_utterance_ids=[u["id"] for u in target_utts],
                topic_tag="128K 量化与微调边界",
                insight_zh=(
                    "专家指出超过 64K 后单靠 LoRA 与激进 4-bit KV Cache 量化会导致检索困惑度飙升，核心原因在于未保留开头 Sink Tokens 为 FP16；"
                    "这正好解释了你们背景文档第 3 页在 32K 稳定但担心 128K 坍塌的隐患。"
                ),
                questions=[
                    {
                        "angle_zh": "追问 FP16 Sink Token 只需保留多少个，以及是否需要搭配特定滑窗策略",
                        "speakable_en": "That's super helpful—roughly how many initial sink tokens do you usually keep in FP16 to stabilize 128K retrieval?",
                    },
                    {
                        "angle_zh": "确认大 Batch 下将 Gradient Clipping 收紧至 0.5 时，学习率预热步数应如何配比",
                        "speakable_en": "When you tighten gradient clipping down to 0.5 at batch size 128, how much longer would you extend the warmup schedule?",
                    },
                ],
                perspective_zh="你们可顺势提出：下周先在 128K 基准上对比「FP16 Sink Tokens + INT4 KV」与「全量 FP16」的显存/召回帕累托前沿。",
            )
            await self.broadcast(meeting_id, {"type": "advisor_card_created", "card": card})
            return card

        ctx = self.assembler.assemble(
            meeting_id,
            recent_limit=6,
            recall_query=focus_text[:400] or effective_hint,
        )
        recent_cards_summary = self._summarize_recent_advisor_cards(meeting_id, limit=3)
        messages = build_advisor_card_messages(
            l1_static_anchor=ctx.l1_static_anchor,
            l2_rolling_digest=ctx.l2_rolling_digest,
            l4_recalled=ctx.l4_recalled_evidence,
            focus_utterances_text=focus_text,
            recent_cards_summary=recent_cards_summary,
            bridge_context_text=bridge_text,
            digest_range_label=digest_range_label,
            target_range_label=target_range_label,
            action_hint=effective_hint,
        )
        parsed, resp = await self.llm_router.complete_structured(
            "llm_advisor", messages, AdvisorCardSchema
        )
        total_cost = self.repo.add_meeting_cost(meeting_id, resp.usage.estimated_cost_usd)
        card = self.repo.create_advisor_card(
            meeting_id=meeting_id,
            trigger_type=trigger_type,
            source_utterance_ids=[u["id"] for u in target_utts],
            topic_tag=parsed.topic_tag.strip() or "实时洞察",
            insight_zh=parsed.insight_zh.strip(),
            questions=[q.model_dump() for q in parsed.questions],
            perspective_zh=parsed.perspective_zh.strip(),
        )
        await self.broadcast(meeting_id, {"type": "advisor_card_created", "card": card})
        await self.broadcast(
            meeting_id, {"type": "cost_updated", "estimated_cost_usd": round(total_cost, 5)}
        )
        return card

    async def refresh_live_digest(self, meeting_id: str) -> dict[str, Any]:
        """Incrementally update the structured rolling Live Digest with per-meeting concurrency lock."""
        async with self._get_digest_lock(meeting_id):
            return await self._refresh_live_digest_locked(meeting_id)

    async def _refresh_live_digest_locked(self, meeting_id: str) -> dict[str, Any]:
        latest = self.repo.get_latest_digest(meeting_id)
        last_seq = int(latest["last_utterance_seq"]) if latest else 0
        all_utts = self.repo.list_utterances(meeting_id)
        if not all_utts:
            raise ValueError("当前还没有发言记录，请先录音或导入音频。")
        new_utts = [u for u in all_utts if int(u["seq_no"]) > last_seq]
        if not new_utts and latest:
            return latest

        target_utts = new_utts if new_utts else all_utts[-25:]
        max_seq = max((int(u["seq_no"]) for u in all_utts), default=0)
        speakers = {s["id"]: s for s in self.repo.list_speakers(meeting_id)}
        new_text = self._format_utterances_block(target_utts, speakers)

        previous_range_label = ""
        if latest and latest.get("covered_end_ms") is not None:
            previous_range_label = (
                f"00:00 – {format_timestamp_ms(int(latest['covered_end_ms']))}"
                f"（第 1~{last_seq} 句）"
            )
        new_range_label = self._format_range_label(target_utts)

        advisor_slot = self.llm_router.get_slot("llm_advisor")
        if not advisor_slot.api_key.strip():
            digest = self.repo.create_live_digest(
                meeting_id=meeting_id,
                last_utterance_seq=max_seq,
                current_topic="128K 长上下文 KV Cache 量化与大 Batch LoRA 微调稳定性",
                key_points=[
                    {
                        "stage": "00:00–00:24",
                        "title": "64K 以上长上下文量化容易掉点",
                        "summary": "讨论长度从 32K 拉到 128K 时，单纯用 LoRA 加 INT4 KV 缓存量化会导致检索困惑度明显上升。",
                        "points": [
                            "32K 内 INT4 量化表现稳定，但不能直接外推到 128K",
                            "开头几个 Sink Tokens 必须保留 FP16 精度，才能稳住整体分布",
                        ],
                    },
                    {
                        "stage": "00:25–00:45",
                        "title": "大 Batch 微调稳定性与下周验证计划",
                        "summary": "针对 Batch Size 128 在 300 步出现 Loss 毛刺的问题，明确了收敛参数和下周对照实验方向。",
                        "points": [
                            "将 Gradient Clipping 收紧至 0.5 并适当拉长 Warmup",
                            "下周跑通 FP16 Sink Tokens + 0.5 梯度裁剪的 128K 对照实验",
                        ],
                    },
                ],
                consensus=["128K 量化需采用 FP16 Sink Tokens 混合精度策略", "大 Batch 训练采用 0.5 梯度裁剪阈值"],
                open_questions=["FP16 Sink Tokens 的最优保留数量是多少？", "128K 场景下是否需要同步提高 LoRA Rank？"],
                action_items=[{"owner": "我方团队", "task": "下周完成 FP16 Sink Tokens + Gradient Clipping 0.5 的 128K 对照实验并回同步", "deadline": "下周"}],
            )
            await self.broadcast(meeting_id, {"type": "digest_updated", "digest": digest})
            return digest

        ctx = self.assembler.assemble(meeting_id, recent_limit=5)
        prev_json = (
            json.dumps(
                {
                    "current_topic": latest.get("current_topic", ""),
                    "key_points": latest.get("key_points", []),
                    "consensus": latest.get("consensus", []),
                    "open_questions": latest.get("open_questions", []),
                    "action_items": latest.get("action_items", []),
                },
                ensure_ascii=False,
            )
            if latest
            else ""
        )
        messages = build_live_digest_messages(
            l1_static_anchor=ctx.l1_static_anchor,
            previous_digest_json=prev_json,
            new_utterances_text=new_text,
            previous_range_label=previous_range_label,
            new_range_label=new_range_label,
        )
        parsed, resp = await self.llm_router.complete_structured(
            "llm_advisor", messages, LiveDigestSchema
        )
        total_cost = self.repo.add_meeting_cost(meeting_id, resp.usage.estimated_cost_usd)
        digest = self.repo.create_live_digest(
            meeting_id=meeting_id,
            last_utterance_seq=max_seq,
            current_topic=parsed.current_topic.strip(),
            key_points=[kp.model_dump() for kp in parsed.key_points],
            consensus=parsed.consensus,
            open_questions=parsed.open_questions,
            action_items=[ai.model_dump() for ai in parsed.action_items],
        )
        await self.broadcast(meeting_id, {"type": "digest_updated", "digest": digest})
        await self.broadcast(
            meeting_id, {"type": "cost_updated", "estimated_cost_usd": round(total_cost, 5)}
        )
        return digest

    async def stream_copilot_chat(
        self,
        meeting_id: str,
        user_question: str,
        *,
        image_path: str = "",
        quoted_utterance_id: str = "",
    ) -> AsyncIterator[dict[str, Any]]:
        """Persist user message, stream assistant reply with full L1+L2+L3+L4 context (+ optional image)."""
        safe_img = _resolve_safe_upload_image(image_path)
        clean_image_path = str(safe_img) if safe_img else ""
        user_msg = self.repo.create_chat_message(
            meeting_id=meeting_id,
            role="user",
            content=user_question,
            image_path=clean_image_path,
            quoted_utterance_id=quoted_utterance_id,
        )
        yield {"type": "user_message", "message": user_msg}

        quoted_text = ""
        if quoted_utterance_id:
            qu = self.repo.get_utterance(quoted_utterance_id)
            if qu:
                sp = self.repo.get_speaker(qu["speaker_id"]) or {}
                quoted_text = (
                    f"{sp.get('display_name', 'Speaker')}: {qu.get('corrected_text', '')}\n"
                    f"意译: {qu.get('semantic_translation', '')}"
                )

        image_data_uri = ""
        if safe_img:
            raw = await asyncio.to_thread(safe_img.read_bytes)
            b64 = base64.b64encode(raw).decode("ascii")
            image_data_uri = f"data:image/jpeg;base64,{b64}"

        # Column-3 Copilot Chat unified on Slot 3 (llm_vision: text + multimodal vision in one brain),
        # gracefully falling back to Slot 2 (llm_advisor) only if Slot 3 key is unset.
        slot3 = self.llm_router.get_slot("llm_vision")
        slot2 = self.llm_router.get_slot("llm_advisor")
        slot_name = "llm_vision" if slot3.api_key.strip() else "llm_advisor"
        slot_cfg = slot3 if slot_name == "llm_vision" else slot2

        if not slot_cfg.api_key.strip():
            # Helpful rehearsal demo answer referencing actual SQLite FTS5 recalled evidence!
            ctx = self.assembler.assemble(
                meeting_id, recent_limit=12, recall_query=f"{user_question} {quoted_text}"
            )
            demo_reply = (
                "（当前处于**未填写大模型 API Key 的本地彩排模式**，以下展示系统已自动装配好的上下文召回验证）\n\n"
                f"**已检索到与你问题相关的背景/历史依据：**\n{ctx.l4_recalled_evidence or ctx.l3_recent_window[:500]}\n\n"
                "**参考地道英文表达（示例）：**\n"
                "> *\"Could you clarify how that interacts with our earlier 32K benchmark results?\"*\n\n"
                "在右上角「设置中心」填入你的 API Key 后，这里将实时调用旗舰模型流式回复。"
            )
            yield {"type": "delta", "text": demo_reply}
            assistant_msg = self.repo.create_chat_message(
                meeting_id=meeting_id, role="assistant", content=demo_reply
            )
            yield {"type": "done", "message": assistant_msg}
            return

        ctx = self.assembler.assemble(
            meeting_id, recent_limit=22, recall_query=f"{user_question} {quoted_text}"
        )
        raw_history = self.repo.list_chat_messages(meeting_id)[:-1]
        # Preserve recent images (last 2) in chat history so follow-up text questions can still see the slide!
        history_enriched: list[dict[str, Any]] = []
        img_budget = 2
        for h in reversed(raw_history[-8:]):
            item = dict(h)
            hp = _resolve_safe_upload_image(h.get("image_path") or "")
            if slot_name == "llm_vision" and hp and img_budget > 0:
                raw_h = await asyncio.to_thread(hp.read_bytes)
                b64_h = base64.b64encode(raw_h).decode("ascii")
                item["image_data_uri"] = f"data:image/jpeg;base64,{b64_h}"
                img_budget -= 1
            history_enriched.append(item)
        history_enriched.reverse()

        recent_advisor_summary = self._summarize_recent_advisor_cards(meeting_id, limit=3)
        messages = build_copilot_chat_messages(
            l1_static_anchor=ctx.l1_static_anchor,
            l2_rolling_digest=ctx.l2_rolling_digest,
            l3_recent_window=ctx.l3_recent_window,
            l4_recalled=ctx.l4_recalled_evidence,
            chat_history=history_enriched,
            user_question=user_question,
            recent_advisor_summary=recent_advisor_summary,
            quoted_utterance_text=quoted_text,
            image_data_uri=image_data_uri,
        )

        chunks: list[str] = []
        async for kind, delta in self.llm_router.stream_chat_events(slot_name, messages):
            if kind == "thinking":
                yield {"type": "thinking", "text": delta}
            else:
                chunks.append(delta)
                yield {"type": "delta", "text": delta}

        full_reply = "".join(chunks).strip() or "（模型未返回内容）"
        assistant_msg = self.repo.create_chat_message(
            meeting_id=meeting_id, role="assistant", content=full_reply
        )
        yield {"type": "done", "message": assistant_msg}
