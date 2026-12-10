"""Post-meeting deep review generator and clean Markdown / JSON exporter."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any, AsyncIterator

from app.context.memory import ROLE_LABELS, ContextAssembler, format_timestamp_ms
from app.db.repository import MeetingRepository
from app.llm.router import LLMRouter
from app.pipeline.prompts import build_post_meeting_review_messages


class MeetingReviewer:
    def __init__(
        self,
        repo: MeetingRepository,
        llm_router: LLMRouter,
        assembler: ContextAssembler,
    ) -> None:
        self.repo = repo
        self.llm_router = llm_router
        self.assembler = assembler

    async def generate_review(self, meeting_id: str) -> str:
        meeting = self.repo.get_meeting(meeting_id)
        if not meeting:
            raise ValueError("会议不存在")

        ctx = self.assembler.assemble(meeting_id, recent_limit=20)
        speakers = {s["id"]: s for s in self.repo.list_speakers(meeting_id)}
        utts = self.repo.list_utterances(meeting_id)
        cards = self.repo.list_advisor_cards(meeting_id)
        glossary = self.repo.list_glossary(meeting_id, enabled_only=True)

        starred_lines: list[str] = []
        transcript_lines: list[str] = []
        for u in utts:
            sp = speakers.get(u["speaker_id"], {})
            ts = format_timestamp_ms(int(u.get("start_ms", 0)))
            line = (
                f"[{ts}] {sp.get('display_name', 'Speaker')}: {u.get('corrected_text', '')}\n"
                f"  译: {u.get('semantic_translation', '')}"
            )
            transcript_lines.append(line)
            if u.get("is_starred"):
                starred_lines.append(line)

        advisor_lines = [
            f"- [{c.get('topic_tag', '')}] {c.get('insight_zh', '')}"
            for c in cards[:15]
        ]
        glossary_lines = [
            f"- {g['source_term']} => {g.get('target_term', '')} ({g.get('note', '')})"
            for g in glossary
        ]

        slot = self.llm_router.get_slot("llm_advisor")
        if not slot.api_key.strip():
            # Clean local structured fallback when running offline rehearsal
            md = self._build_offline_review_markdown(meeting, utts, speakers, cards, glossary)
            self.repo.update_meeting(meeting_id, review_markdown=md)
            return md

        messages = build_post_meeting_review_messages(
            l1_static_anchor=ctx.l1_static_anchor,
            latest_digest_text=ctx.l2_rolling_digest,
            starred_text="\n".join(starred_lines),
            advisor_highlights="\n".join(advisor_lines),
            transcript_excerpt="\n".join(transcript_lines),
            glossary_text="\n".join(glossary_lines),
        )
        resp = await self.llm_router.complete("llm_advisor", messages, max_tokens=4096)
        self.repo.add_meeting_cost(meeting_id, resp.usage.estimated_cost_usd)
        md = resp.content.strip()
        self.repo.update_meeting(meeting_id, review_markdown=md)
        return md

    async def stream_review(self, meeting_id: str) -> AsyncIterator[dict[str, Any]]:
        """Stream post-meeting review Markdown incrementally via SSE and persist on completion."""
        meeting = self.repo.get_meeting(meeting_id)
        if not meeting:
            raise ValueError("会议不存在")

        ctx = self.assembler.assemble(meeting_id, recent_limit=20)
        speakers = {s["id"]: s for s in self.repo.list_speakers(meeting_id)}
        utts = self.repo.list_utterances(meeting_id)
        cards = self.repo.list_advisor_cards(meeting_id)
        glossary = self.repo.list_glossary(meeting_id, enabled_only=True)

        starred_lines: list[str] = []
        transcript_lines: list[str] = []
        for u in utts:
            sp = speakers.get(u["speaker_id"], {})
            ts = format_timestamp_ms(int(u.get("start_ms", 0)))
            line = (
                f"[{ts}] {sp.get('display_name', 'Speaker')}: {u.get('corrected_text', '')}\n"
                f"  译: {u.get('semantic_translation', '')}"
            )
            transcript_lines.append(line)
            if u.get("is_starred"):
                starred_lines.append(line)

        advisor_lines = [
            f"- [{c.get('topic_tag', '')}] {c.get('insight_zh', '')}"
            for c in cards[:15]
        ]
        glossary_lines = [
            f"- {g['source_term']} => {g.get('target_term', '')} ({g.get('note', '')})"
            for g in glossary
        ]

        slot = self.llm_router.get_slot("llm_advisor")
        if not slot.api_key.strip():
            md = self._build_offline_review_markdown(meeting, utts, speakers, cards, glossary)
            self.repo.update_meeting(meeting_id, review_markdown=md)
            yield {"type": "delta", "text": md}
            yield {"type": "done", "review_markdown": md}
            return

        messages = build_post_meeting_review_messages(
            l1_static_anchor=ctx.l1_static_anchor,
            latest_digest_text=ctx.l2_rolling_digest,
            starred_text="\n".join(starred_lines),
            advisor_highlights="\n".join(advisor_lines),
            transcript_excerpt="\n".join(transcript_lines),
            glossary_text="\n".join(glossary_lines),
        )
        chunks: list[str] = []
        async for kind, delta in self.llm_router.stream_chat_events("llm_advisor", messages, max_tokens=6144):
            if kind == "thinking":
                yield {"type": "thinking", "text": delta}
            else:
                chunks.append(delta)
                yield {"type": "delta", "text": delta}

        md = "".join(chunks).strip()
        if not md:
            raise ValueError("模型未返回复盘内容，请检查槽位 2 配置")
        self.repo.update_meeting(meeting_id, review_markdown=md)
        yield {"type": "done", "review_markdown": md}

    def export_markdown(self, meeting_id: str) -> str:
        snap = self.repo.get_meeting_snapshot(meeting_id)
        if not snap:
            raise ValueError("会议不存在")
        m = snap["meeting"]
        speakers = {s["id"]: s for s in snap["speakers"]}

        parts: list[str] = [
            f"# {m['title']}",
            "",
            f"- **时间**：{m.get('created_at', '')[:19].replace('T', ' ')}",
            f"- **主题**：{m.get('topic') or '未填写'}",
            f"- **领域**：{m.get('domain') or '未填写'}",
            f"- **目标**：{m.get('goal') or '未填写'}",
            f"- **录音时长**：{format_timestamp_ms(int(m.get('duration_sec', 0)) * 1000)}",
            "",
        ]

        if m.get("review_markdown"):
            parts.extend(["---", "", m["review_markdown"], ""])

        if snap["glossary"]:
            parts.extend(["---", "", "## 本场专有名词与术语表", "", "| 术语原文 | 中文译法 | 说明 |", "| :--- | :--- | :--- |"])
            for g in snap["glossary"]:
                parts.append(f"| {g['source_term']} | {g.get('target_term', '')} | {g.get('note', '')} |")
            parts.append("")

        if snap["advisor_cards"]:
            parts.extend(["---", "", "## 会中 AI 参谋洞察记录", ""])
            for idx, c in enumerate(reversed(snap["advisor_cards"]), start=1):
                parts.append(f"### 洞察 {idx}：{c.get('topic_tag', '')}")
                parts.append(f"- **核心解读**：{c.get('insight_zh', '')}")
                for q in c.get("questions") or []:
                    parts.append(f"- **建议追问**：{q.get('angle_zh', '')}")
                    parts.append(f"  > `{q.get('speakable_en', '')}`")
                if c.get("perspective_zh"):
                    parts.append(f"- **视角补充**：{c['perspective_zh']}")
                parts.append("")

        parts.extend(["---", "", "## 完整永久双语时间线", ""])
        for u in snap["utterances"]:
            sp = speakers.get(u["speaker_id"], {})
            role_zh = ROLE_LABELS.get(sp.get("role", "other"), "")
            ts = format_timestamp_ms(int(u.get("start_ms", 0)))
            star = " ★" if u.get("is_starred") else ""
            badges = []
            if u.get("has_correction"):
                badges.append(f"已纠偏: {u.get('correction_reason', '')}")
            if u.get("audio_verified"):
                badges.append("原声已复核")
            badge_str = f" _({'; '.join(badges)})_" if badges else ""
            parts.append(f"**[{ts}] {sp.get('display_name', 'Speaker')}** ({role_zh}){star}{badge_str}")
            parts.append(f"- 原文：{u.get('corrected_text', '')}")
            if u.get("semantic_translation"):
                parts.append(f"- 意译：{u.get('semantic_translation', '')}")
            parts.append("")

        return "\n".join(parts)

    def export_json(self, meeting_id: str) -> str:
        snap = self.repo.get_meeting_snapshot(meeting_id)
        if not snap:
            raise ValueError("会议不存在")
        snap["exported_at"] = datetime.now().isoformat()
        return json.dumps(snap, ensure_ascii=False, indent=2)

    def _build_offline_review_markdown(
        self,
        meeting: dict[str, Any],
        utts: list[dict],
        speakers: dict[str, dict],
        cards: list[dict],
        glossary: list[dict],
    ) -> str:
        starred = [u for u in utts if u.get("is_starred")]
        lines = [
            "## 1. 会议概览与核心结论",
            f"- 主题：{meeting.get('topic') or meeting.get('title')}",
            f"- 背景摘要：{meeting.get('background_summary') or '无'}",
            f"- 共沉淀 {len(utts)} 条双语发言、{len(cards)} 张 AI 参谋卡片（*离线彩排汇总版，配置 LLM Key 后可生成深度推理复盘*）。",
            "",
            "## 2. 核心议题深度拆解",
        ]
        for c in cards[:6]:
            lines.append(f"- **{c.get('topic_tag', '议题')}**：{c.get('insight_zh', '')}")
        lines.extend(["", "## 3. 专家核心观点与关键金句"])
        for u in (starred or utts[:5]):
            sp = speakers.get(u["speaker_id"], {}).get("display_name", "Speaker")
            lines.append(f"- **{sp}**：{u.get('semantic_translation', '')}  \n  *Original: {u.get('corrected_text', '')}*")
        lines.extend(["", "## 4. 关键 Q&A 整理", "- 详见下方完整双语时间线与参谋追问记录。", ""])
        lines.extend(["## 5. 共识、分歧与 Action Items 清单"])
        digest = self.repo.get_latest_digest(meeting["id"])
        if digest:
            for item in digest.get("action_items") or []:
                lines.append(f"- [ ] **{item.get('owner', '待定')}**：{item.get('task', '')}（{item.get('deadline', '待定')}）")
        else:
            lines.append("- 待整理。")
        lines.extend(["", "## 6. 本场核心中英术语沉淀", "| 术语原文 | 中文译法 | 备注 |", "| :--- | :--- | :--- |"])
        for g in glossary:
            lines.append(f"| {g['source_term']} | {g.get('target_term', '')} | {g.get('note', '')} |")
        return "\n".join(lines)
