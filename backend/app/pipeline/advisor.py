"""On-demand AI Meeting Advisor (v2), Noise-Filtering Topic Memory Digest, and Omniscient Copilot Chat."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import re
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable

from app.config import UPLOADS_DIR
from app.context.memory import ContextAssembler, format_timestamp_ms
from app.db.repository import MeetingRepository
from app.llm.router import LLMRouter, LLMUsage
from app.pipeline.evidence_tools import (
    PROGRESSIVE_TOOLS_SPEC,
    make_progressive_tool_executor,
    parse_mmss_to_ms,
)
from app.pipeline.prompts import (
    AdvisorCardSchema,
    LiveDigestSchema,
    build_advisor_card_messages,
    build_copilot_chat_messages,
    build_live_digest_messages,
)

logger = logging.getLogger("meeting_ai.pipeline.advisor")

BroadcastFn = Callable[[str, dict], Awaitable[None]]

_FIRST_TS_RE = re.compile(r"(?:\d{1,2}:)?\d{1,2}:\d{2}")


def _extract_first_start_ms(range_str: str, fallback_ms: int = 0) -> int:
    if not range_str:
        return fallback_ms
    m = _FIRST_TS_RE.search(range_str)
    if m:
        return parse_mmss_to_ms(m.group(0))
    return fallback_ms


def _reconcile_start_ms(raw_ms: Any, range_str: str, fallback_ms: int = 0) -> int:
    """Prevent LLM seconds-vs-ms mistakes by reconciling start_ms with the explicit range string."""
    parsed_from_str = _extract_first_start_ms(range_str, -1) if range_str else -1
    try:
        val = int(raw_ms or 0)
    except Exception:
        val = 0
    if parsed_from_str >= 0:
        if val <= 0 or abs(val - parsed_from_str) > 30_000:
            return parsed_from_str
    return val if val > 0 else fallback_ms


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
        self._advisor_locks: dict[str, asyncio.Lock] = {}

    def _get_digest_lock(self, meeting_id: str) -> asyncio.Lock:
        lock = self._digest_locks.get(meeting_id)
        if lock is None:
            lock = asyncio.Lock()
            self._digest_locks[meeting_id] = lock
        return lock

    def _get_advisor_lock(self, meeting_id: str) -> asyncio.Lock:
        lock = self._advisor_locks.get(meeting_id)
        if lock is None:
            lock = asyncio.Lock()
            self._advisor_locks[meeting_id] = lock
        return lock

    def release_meeting_resources(self, meeting_id: str) -> None:
        self._digest_locks.pop(meeting_id, None)
        self._advisor_locks.pop(meeting_id, None)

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
        self,
        utts: list[dict[str, Any]],
        speakers: dict[str, dict[str, Any]],
        max_chars: int = 24000,
    ) -> tuple[str, bool]:
        lines: list[str] = []
        used = 0
        clipped = False
        for u in utts:
            sp = speakers.get(u["speaker_id"], {})
            ts = format_timestamp_ms(int(u.get("start_ms", 0)))
            orig = u.get("corrected_text") or u.get("raw_asr_text") or ""
            trans = u.get("semantic_translation") or u.get("draft_translation") or ""
            entry = (
                f"[{ts}] {sp.get('display_name', 'Speaker')}: {orig}\n  译: {trans}"
                if trans
                else f"[{ts}] {sp.get('display_name', 'Speaker')}: {orig}"
            )
            if used + len(entry) + 1 > max_chars and lines:
                clipped = True
                break
            lines.append(entry)
            used += len(entry) + 1
        return "\n".join(lines), clipped

    def _summarize_recent_advisor_cards(self, meeting_id: str, limit: int = 6) -> str:
        cards = self.repo.list_advisor_cards(meeting_id, limit=limit)
        if not cards:
            return ""
        blocks: list[str] = []
        for idx, c in enumerate(reversed(cards), start=1):
            r_start = c.get("range_start_ms")
            r_end = c.get("range_end_ms")
            span = ""
            if r_start is not None:
                s_s = format_timestamp_ms(int(r_start))
                e_s = format_timestamp_ms(int(r_end if r_end is not None else r_start))
                span = f"({s_s}–{e_s}) " if s_s != e_s else f"({s_s}) "
            lines = [f"{idx}. {span}[{c.get('topic_tag', '把关')}] {c.get('insight_zh', '')}"]
            for sec in (c.get("sections") or [])[:5]:
                if isinstance(sec, dict) and sec.get("title"):
                    tr = f" ({sec['time_range']})" if sec.get("time_range") else ""
                    lines.append(f"   - 事件「{sec['title']}」{tr}：{sec.get('tldr', '')}")
                    for lp in (sec.get("logic_points") or [])[:3]:
                        lines.append(f"     · {lp}")
                    for rk in (sec.get("subtext_and_risks") or [])[:2]:
                        lines.append(f"     ! 风险/潜台词：{rk}")
                    for qi, q in enumerate((sec.get("questions") or [])[:3], start=1):
                        if isinstance(q, dict):
                            angle = q.get("angle_zh", "")
                            en = q.get("speakable_en", "")
                            lines.append(f"     ? 追问{qi}：{angle}" + (f' | EN: "{en}"' if en else ""))
            for gap in (c.get("gaps_and_advice") or [])[:2]:
                lines.append(f"   - 把关提醒：{gap}")
            for qi, q in enumerate((c.get("questions") or [])[:3], start=1):
                if isinstance(q, dict):
                    angle = q.get("angle_zh", "")
                    en = q.get("speakable_en", "")
                    lines.append(f"   - 追问{qi}：{angle}" + (f' | EN: "{en}"' if en else ""))
            blocks.append("\n".join(lines))
        return "\n".join(blocks)[:4800]

    # ───────────────────────── On-Demand Advisor (v2, max reasoning, 2-block taste) ─────────────────────────

    async def generate_advisor_card(
        self,
        meeting_id: str,
        *,
        trigger_type: str = "manual",
        utterance_ids: list[str] | None = None,
        action_hint: str = "",
    ) -> dict[str, Any]:
        """Serialized per-meeting advisor invocation to prevent duplicate concurrent max-reasoning bills."""
        async with self._get_advisor_lock(meeting_id):
            return await self._generate_advisor_card_locked(
                meeting_id,
                trigger_type=trigger_type,
                utterance_ids=utterance_ids,
                action_hint=action_hint,
            )

    async def _generate_advisor_card_locked(
        self,
        meeting_id: str,
        *,
        trigger_type: str = "manual",
        utterance_ids: list[str] | None = None,
        action_hint: str = "",
    ) -> dict[str, Any]:
        speakers = {s["id"]: s for s in self.repo.list_speakers(meeting_id)}
        all_utts = self.repo.list_utterances(meeting_id)
        existing_cards = self.repo.list_advisor_cards(meeting_id)

        # Only global advisor sweeps advance the global watermark; single-utterance spot checks use trigger_type="targeted"
        last_advisor_seq = max(
            (
                int(c.get("last_utterance_seq") or 0)
                for c in existing_cards
                if c.get("trigger_type") in ("auto", "manual")
            ),
            default=0,
        )
        prev_watermark_label = "首次参谋"
        if last_advisor_seq > 0:
            prev_utts = [u for u in all_utts if int(u["seq_no"]) <= last_advisor_seq]
            if prev_utts:
                prev_end = format_timestamp_ms(int(prev_utts[-1].get("end_ms") or prev_utts[-1].get("start_ms", 0)))
                prev_watermark_label = f"上次参谋已覆盖至 {prev_end}（第 {last_advisor_seq} 句）"

        target_utts: list[dict] = []
        effective_hint = action_hint
        effective_trigger = trigger_type
        if utterance_ids:
            id_set = set(utterance_ids)
            target_utts = [u for u in all_utts if u["id"] in id_set]
            # Keep targeted spot checks from leaping the global watermark past unreviewed utterances
            if effective_trigger == "manual":
                effective_trigger = "targeted"
        else:
            unseen = [u for u in all_utts if int(u["seq_no"]) > last_advisor_seq]
            if unseen:
                # Never silently drop middle utterances with [-60:]! Cover ALL unseen utterances cleanly.
                target_utts = unseen
            else:
                target_utts = all_utts[-18:]
                if target_utts and existing_cards and not effective_hint:
                    effective_hint = (
                        "这段发言刚刚已把过关，用户主动再次点参谋：请换更深一层视角，重点复查整场到现在还有什么隐含前提、前后矛盾或容易漏掉的坑，切勿重复旧卡原话。"
                    )

        if not target_utts:
            raise ValueError("当前还没有发言记录，请先开始录音或导入音频后再分析。")

        target_range_label = self._format_range_label(target_utts)
        default_start_ms = int(target_utts[0].get("start_ms", 0))

        # Offline rehearsal demo fallback if user hasn't entered an LLM key yet
        advisor_slot = self.llm_router.get_slot("llm_advisor")
        if not advisor_slot.api_key.strip():
            card = self.repo.create_advisor_card(
                meeting_id=meeting_id,
                trigger_type=effective_trigger,
                source_utterance_ids=[u["id"] for u in target_utts],
                topic_tag="128K 量化与微调把关",
                insight_zh="这段推进了 **128K 混合精度量化** 和 **大 Batch 训练稳定性** 两件事，核心方向已收敛，但显存和延迟边界还没敲死。",
                sections=[
                    {
                        "title": "128K INT4 量化掉点解法",
                        "time_range": target_range_label.split("（")[0],
                        "start_ms": default_start_ms,
                        "tldr": "长度拉到 `128K` 不能全量上 INT4，必须把开头几个 **Sink Tokens 留成 FP16** 才能稳住精度。",
                        "logic_points": [
                            "`32K` 测出来的 INT4 稳定性拉到 `64K` 以上直接失效，根因在开头注意力汇点被量化失真",
                            "保留开头 Sink Tokens 为 `FP16`、其余走 `INT4`，能同时保住精度与显存压缩",
                            "**漏洞：**对方只谈了困惑度（质量），既没说要留多少个 Sink Tokens，也没验证在你们延迟红线下跑不跑得动",
                        ],
                        "questions": [
                            {
                                "kind": "unclear",
                                "angle_zh": "确认开头要留多少个 FP16 Token 以及对延迟的实际影响",
                                "ask_zh": "顺便确认下，开头大概留几个 Sink Token 为 FP16 就够稳住 128K 了？对延迟影响大吗？",
                                "speakable_en": "Quick check, how many sink tokens do we need to keep in FP16 for 128K, and does it hurt latency?",
                            }
                        ],
                    }
                ],
                gaps_and_advice=[],
                questions=[],
                perspective_zh="",
                is_v2=True,
            )
            await self.broadcast(meeting_id, {"type": "advisor_card_created", "card": card})
            return card

        l1, _, _ = self.assembler.build_l1_static_anchor(meeting_id)
        l2 = self.assembler.build_l2_rolling_digest(meeting_id)
        frozen_transcript, pending_tail, starred_overlay, was_truncated, _ = (
            self.assembler.build_kv_transcript_split(meeting_id, max_chars=75000, tail_chars=55000)
        )
        has_long_docs = self.assembler.has_long_documents(meeting_id)
        use_tools = was_truncated or has_long_docs
        recent_cards_summary = self._summarize_recent_advisor_cards(meeting_id, limit=6)

        # Avoid pasting 60K twice if first advisor call covers the exact entire transcript already in system
        is_full_overlap = (
            not utterance_ids
            and last_advisor_seq == 0
            and len(target_utts) == len(all_utts)
            and not was_truncated
            and len(frozen_transcript) > 12000
        )
        if is_full_overlap:
            focus_text = (
                f"（本次为首次全局参谋，范围 {target_range_label}，与上方已给出的完整双语实录完全一致，"
                "请直接通盘梳理各独立事件板块与潜台词/漏洞！）"
            )
        else:
            focus_text, clipped = self._format_utterances_block(target_utts, speakers, max_chars=24000)
            if clipped:
                tail_part, _ = self._format_utterances_block(target_utts[-25:], speakers, max_chars=10000)
                focus_text = (
                    focus_text
                    + "\n\n...（本轮间隔较长，中间部分请直接参阅上方完整实录，以下为最新末尾段）...\n\n"
                    + tail_part
                )

        messages = build_advisor_card_messages(
            l1_static_anchor=l1,
            full_transcript=frozen_transcript,
            pending_tail=pending_tail,
            starred_overlay=starred_overlay,
            has_tools=use_tools,
            was_truncated=was_truncated,
            l2_rolling_digest=l2,
            recent_cards_summary=recent_cards_summary,
            focus_utterances_text=focus_text,
            target_range_label=target_range_label,
            prev_watermark_label=prev_watermark_label,
            action_hint=effective_hint,
        )

        if use_tools:
            executor = make_progressive_tool_executor(self.repo, self.assembler, meeting_id)
            parsed, resp = await self.llm_router.complete_structured_with_tools(
                "llm_advisor",
                messages,
                AdvisorCardSchema,
                tools=PROGRESSIVE_TOOLS_SPEC,
                tool_executor=executor,
                max_tool_rounds=3,
                max_tokens=32768,
                reasoning_effort="max",
            )
        else:
            parsed, resp = await self.llm_router.complete_structured(
                "llm_advisor",
                messages,
                AdvisorCardSchema,
                max_tokens=32768,
                reasoning_effort="max",
            )

        sections_clean: list[dict[str, Any]] = []
        for sec in parsed.sections:
            d = sec.model_dump()
            d["start_ms"] = _reconcile_start_ms(d.get("start_ms"), d.get("time_range", ""), default_start_ms)
            # Fold any stray subtext_and_risks into logic_points cleanly if model still populated legacy key
            legacy_risks = [r.strip() for r in (d.pop("subtext_and_risks", None) or []) if r and r.strip()]
            if legacy_risks:
                lps = list(d.get("logic_points") or [])
                for rk in legacy_risks:
                    lps.append(rk if "**" in rk else f"**风险/潜台词：**{rk}")
                d["logic_points"] = lps
            sections_clean.append(d)

        # If model placed questions at card root while having 1 section, attach them directly to that section
        root_questions = [q.model_dump() for q in parsed.questions]
        if root_questions and len(sections_clean) == 1 and not sections_clean[0].get("questions"):
            sections_clean[0]["questions"] = root_questions
            root_questions = []

        total_cost = self.repo.add_meeting_cost(meeting_id, resp.usage.estimated_cost_usd)
        card = self.repo.create_advisor_card(
            meeting_id=meeting_id,
            trigger_type=effective_trigger,
            source_utterance_ids=[u["id"] for u in target_utts],
            topic_tag=parsed.topic_tag.strip() or "阶段把关",
            insight_zh=parsed.insight_zh.strip(),
            questions=root_questions,
            perspective_zh="",
            sections=sections_clean,
            gaps_and_advice=[],
            is_v2=True,
        )
        await self.broadcast(meeting_id, {"type": "advisor_card_created", "card": card})
        await self.broadcast(
            meeting_id, {"type": "cost_updated", "estimated_cost_usd": round(total_cost, 5)}
        )
        return card

    # ───────────────────────── Noise-Filtering Topic Memory Digest (max reasoning) ─────────────────────────

    async def refresh_live_digest(self, meeting_id: str) -> dict[str, Any]:
        """Incrementally evolve the topic-clustered Meeting Memory with per-meeting concurrency lock."""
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
            result = dict(latest)
            result["refresh_status"] = "unchanged"
            return result

        target_utts = new_utts if new_utts else all_utts[-25:]
        max_seq = max((int(u["seq_no"]) for u in all_utts), default=0)
        speakers = {s["id"]: s for s in self.repo.list_speakers(meeting_id)}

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
                current_topic="已确定 **128K KV 量化混合方案**，正在收口大 Batch 微调排期",
                key_points=[
                    {
                        "id": "topic_1",
                        "topic_index": 1,
                        "status": "concluded",
                        "stage": "00:00–00:24",
                        "start_ms": 0,
                        "title": "128K 长上下文 KV 量化掉点定位",
                        "summary": "明确 `64K` 以上直接 INT4 掉点根因，确定 **Sink Tokens 留 FP16** 的混合方案。",
                        "nodes": [
                            {
                                "tag": "risk",
                                "point": "`32K` 稳定的 INT4 量化无法外推到 `128K`",
                                "details": ["超过 64K 后检索困惑度明显恶化"],
                            },
                            {
                                "tag": "decision",
                                "point": "保留开头 **Sink Tokens 为 FP16**，其余走 `INT4`",
                                "details": ["兼顾精度恢复与显存压缩"],
                            },
                        ],
                    },
                    {
                        "id": "topic_2",
                        "topic_index": 2,
                        "status": "active",
                        "stage": "00:25–00:45",
                        "start_ms": 25000,
                        "title": "大 Batch 微调收敛与下周验证",
                        "summary": "针对 `Batch 128` 300 步 Loss 毛刺敲定梯度裁剪阈值与对照实验。",
                        "nodes": [
                            {
                                "tag": "metric",
                                "point": "将 **Gradient Clipping 收紧至 `0.5`** 并拉长 Warmup",
                                "details": ["抑制大 Batch 早期梯度尖峰"],
                            },
                        ],
                    },
                ],
                consensus=["`128K` 量化：开头 **Sink Tokens 留 FP16** + 其余 INT4", "`Batch 128`：**Gradient Clipping = 0.5**"],
                open_questions=[],
                action_items=[],
            )
            digest["refresh_status"] = "updated"
            await self.broadcast(meeting_id, {"type": "digest_updated", "digest": digest})
            return digest

        l1, _, _ = self.assembler.build_l1_static_anchor(meeting_id)
        frozen_transcript, pending_tail, _, was_truncated, _ = self.assembler.build_kv_transcript_split(
            meeting_id, max_chars=70000, tail_chars=55000
        )
        # Avoid duplicating the entire transcript in user turn on initial pass (e.g. after audio import)
        is_initial_full_pass = (last_seq == 0 and not latest and not was_truncated)
        if is_initial_full_pass:
            new_text = ""
        else:
            new_text, clipped = self._format_utterances_block(target_utts, speakers, max_chars=24000)
            if clipped:
                new_text += "\n…（本次新增跨度较大，其余完整上下文已包含在系统实录中）"

        prev_json = (
            json.dumps(
                {
                    "current_topic": latest.get("current_topic", ""),
                    "key_points": latest.get("key_points", []),
                    "anchors": latest.get("anchors") or latest.get("consensus") or [],
                },
                ensure_ascii=False,
            )
            if latest
            else ""
        )
        messages = build_live_digest_messages(
            l1_static_anchor=l1,
            full_transcript=frozen_transcript,
            pending_tail=pending_tail,
            previous_digest_json=prev_json,
            new_utterances_text=new_text,
            previous_range_label=previous_range_label,
            new_range_label=new_range_label,
            is_initial_full_pass=is_initial_full_pass,
        )
        parsed, resp = await self.llm_router.complete_structured(
            "llm_advisor",
            messages,
            LiveDigestSchema,
            max_tokens=24576,
            reasoning_effort="max",
        )
        total_cost = self.repo.add_meeting_cost(meeting_id, resp.usage.estimated_cost_usd)

        # If the entire increment was pure garbage/small-talk, silently advance watermark without bloating version!
        if latest and not parsed.has_substantive_update:
            self.repo.db.execute(
                "UPDATE live_digests SET last_utterance_seq = ? WHERE id = ?",
                (max_seq, latest["id"]),
            )
            updated_latest = self.repo.get_latest_digest(meeting_id) or dict(latest)
            updated_latest["refresh_status"] = "noise_filtered"
            updated_latest["filtered_noise_note"] = (parsed.filtered_noise_note or "").strip()
            await self.broadcast(meeting_id, {"type": "digest_updated", "digest": updated_latest})
            await self.broadcast(
                meeting_id, {"type": "cost_updated", "estimated_cost_usd": round(total_cost, 5)}
            )
            return updated_latest

        cleaned_kps: list[dict[str, Any]] = []
        for idx, kp in enumerate(parsed.key_points, start=1):
            d = kp.model_dump(exclude={"speaker", "point"})
            if not d.get("title"):
                if kp.point:
                    d["title"] = kp.point[:18]
                    d["summary"] = kp.point
                else:
                    continue
            if not d.get("id"):
                d["id"] = f"topic_{idx}"
            if not d.get("topic_index"):
                d["topic_index"] = idx
            d["start_ms"] = _reconcile_start_ms(d.get("start_ms"), d.get("stage", ""), 0)
            cleaned_kps.append(d)

        anchors_to_store = parsed.anchors if parsed.anchors else parsed.consensus
        digest = self.repo.create_live_digest(
            meeting_id=meeting_id,
            last_utterance_seq=max_seq,
            current_topic=parsed.current_topic.strip() or "开场热身中（暂未进入实质议题）",
            key_points=cleaned_kps,
            consensus=anchors_to_store,
            open_questions=[],
            action_items=[],
        )
        digest["refresh_status"] = "noise_filtered" if not parsed.has_substantive_update else "updated"
        digest["filtered_noise_note"] = (parsed.filtered_noise_note or "").strip()
        await self.broadcast(meeting_id, {"type": "digest_updated", "digest": digest})
        await self.broadcast(
            meeting_id, {"type": "cost_updated", "estimated_cost_usd": round(total_cost, 5)}
        )
        return digest

    # ───────────────────────── Omniscient Copilot Chat (max reasoning + KV Cache + Progressive Disclosure) ─────────────────────────

    async def stream_copilot_chat(
        self,
        meeting_id: str,
        user_question: str,
        *,
        image_path: str = "",
        quoted_utterance_id: str = "",
    ) -> AsyncIterator[dict[str, Any]]:
        """
        Persist user message and stream omniscient assistant reply:
        - Normal meetings (<=75K chars, ~3.5h): 100% settled transcript in append-only prefix for max KV Cache hit.
        - Ultra-long meetings (>75K chars) OR large background docs: progressive disclosure via native tool calling.
        - Cleans up orphan user_msg on failure/cancel with 0 assistant output so alternating history never corrupts.
        """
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
                ts = format_timestamp_ms(int(qu.get("start_ms", 0)))
                quoted_text = (
                    f"[{ts}] {sp.get('display_name', 'Speaker')}: {qu.get('corrected_text', '')}\n"
                    f"意译: {qu.get('semantic_translation', '')}"
                )

        image_data_uri = ""
        if safe_img:
            raw = await asyncio.to_thread(safe_img.read_bytes)
            b64 = base64.b64encode(raw).decode("ascii")
            image_data_uri = f"data:image/jpeg;base64,{b64}"

        slot3 = self.llm_router.get_slot("llm_vision")
        slot2 = self.llm_router.get_slot("llm_advisor")

        # Smart slot routing:
        # - If user attached an image (or Slot 3 shares same model as Slot 2): use llm_vision when configured.
        # - For pure-text chat when Slot 3 is a different dedicated vision model: prefer flagship llm_advisor!
        has_slot3 = bool(slot3.api_key.strip())
        has_slot2 = bool(slot2.api_key.strip())
        if image_data_uri:
            slot_name = "llm_vision" if has_slot3 else "llm_advisor"
        elif has_slot2 and (not has_slot3 or slot3.model.strip().lower() != slot2.model.strip().lower()):
            slot_name = "llm_advisor"
        else:
            slot_name = "llm_vision" if has_slot3 else "llm_advisor"
        slot_cfg = slot3 if slot_name == "llm_vision" else slot2

        if not slot_cfg.api_key.strip():
            ctx = self.assembler.assemble(
                meeting_id, recent_limit=12, recall_query=f"{user_question} {quoted_text}"
            )
            demo_reply = (
                "（当前处于**未填写大模型 API Key 的本地彩排模式**，以下展示系统已自动装配好的上下文召回验证）\n\n"
                f"**已检索到与你问题相关的背景/历史依据：**\n{ctx.l4_recalled_evidence or ctx.l3_recent_window[:500]}\n\n"
                "在右上角「设置中心」填入你的 API Key 后，这里将实时调用旗舰模型流式回复。"
            )
            yield {"type": "delta", "text": demo_reply}
            assistant_msg = self.repo.create_chat_message(
                meeting_id=meeting_id, role="assistant", content=demo_reply
            )
            yield {"type": "done", "message": assistant_msg}
            return

        l1, _, _ = self.assembler.build_l1_static_anchor(meeting_id)
        l2 = self.assembler.build_l2_rolling_digest(meeting_id)
        docs_corpus = self.assembler.build_docs_corpus(meeting_id, max_chars=12000)
        frozen_transcript, pending_tail, starred_overlay, was_truncated, _ = (
            self.assembler.build_kv_transcript_split(meeting_id, max_chars=75000, tail_chars=55000)
        )
        has_long_docs = self.assembler.has_long_documents(meeting_id)
        use_tools = (was_truncated or has_long_docs) and slot_cfg.protocol == "openai"

        # Exclude current user_msg explicitly by ID (safe under concurrent requests)
        all_chat = self.repo.list_chat_messages(meeting_id)
        raw_history = [m for m in all_chat if m["id"] != user_msg["id"]]
        history_enriched: list[dict[str, Any]] = []
        img_budget = 2
        for h in reversed(raw_history[-10:]):
            item = dict(h)
            hp = _resolve_safe_upload_image(h.get("image_path") or "")
            if slot_name == "llm_vision" and hp and img_budget > 0:
                raw_h = await asyncio.to_thread(hp.read_bytes)
                b64_h = base64.b64encode(raw_h).decode("ascii")
                item["image_data_uri"] = f"data:image/jpeg;base64,{b64_h}"
                img_budget -= 1
            history_enriched.append(item)
        history_enriched.reverse()

        recent_advisor_summary = self._summarize_recent_advisor_cards(meeting_id, limit=5)
        messages = build_copilot_chat_messages(
            l1_static_anchor=l1,
            full_transcript=frozen_transcript,
            pending_tail=pending_tail,
            starred_overlay=starred_overlay,
            has_tools=use_tools,
            was_truncated=was_truncated,
            docs_corpus=docs_corpus,
            l2_rolling_digest=l2,
            recent_advisor_summary=recent_advisor_summary,
            chat_history=history_enriched,
            user_question=user_question,
            quoted_utterance_text=quoted_text,
            image_data_uri=image_data_uri,
        )

        tools = PROGRESSIVE_TOOLS_SPEC if use_tools else None
        tool_executor = (
            make_progressive_tool_executor(self.repo, self.assembler, meeting_id)
            if use_tools
            else None
        )

        chunks: list[str] = []
        stream_usage: LLMUsage | None = None
        completed = False
        try:
            async for kind, delta in self.llm_router.stream_chat_events(
                slot_name,
                messages,
                max_tokens=24576,
                reasoning_effort="max",
                tools=tools,
                tool_executor=tool_executor,
            ):
                if kind == "thinking":
                    yield {"type": "thinking", "text": str(delta)}
                elif kind == "status":
                    yield {"type": "status", "text": str(delta)}
                elif kind == "usage" and isinstance(delta, LLMUsage):
                    stream_usage = delta
                else:
                    text_chunk = str(delta)
                    chunks.append(text_chunk)
                    yield {"type": "delta", "text": text_chunk}

            if stream_usage and stream_usage.estimated_cost_usd > 0:
                total_cost = self.repo.add_meeting_cost(meeting_id, stream_usage.estimated_cost_usd)
                await self.broadcast(
                    meeting_id, {"type": "cost_updated", "estimated_cost_usd": round(total_cost, 5)}
                )

            full_reply = "".join(chunks).strip() or "（模型未返回内容）"
            assistant_msg = self.repo.create_chat_message(
                meeting_id=meeting_id, role="assistant", content=full_reply
            )
            completed = True
            yield {"type": "done", "message": assistant_msg}
        finally:
            if not completed:
                partial = "".join(chunks).strip()
                if partial:
                    # Preserve partial reply on user cancellation so history remains alternating and useful
                    self.repo.create_chat_message(
                        meeting_id=meeting_id,
                        role="assistant",
                        content=partial + "\n\n*（已中止生成）*",
                    )
                else:
                    # Clean up orphan user turn so next question doesn't hit consecutive-user 400 error
                    try:
                        self.repo.delete_chat_message(user_msg["id"])
                    except Exception:
                        pass
