"""Four-tier pyramid long-meeting memory assembler (L1 static + L2 digest + L3 window + L4 FTS5 recall)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.db.repository import MeetingRepository

ROLE_LABELS = {
    "expert": "外部专家",
    "self": "我方",
    "team": "我方团队",
    "other": "参会人",
}


def format_timestamp_ms(ms: int) -> str:
    sec = max(0, int(ms // 1000))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h > 0:
        return f"{h:02d}:{m:02d}:{s:02d}"
    return f"{m:02d}:{s:02d}"


@dataclass
class AssembledContext:
    l1_static_anchor: str
    l2_rolling_digest: str
    l3_recent_window: str
    l4_recalled_evidence: str
    glossary_terms_plain: list[str]
    stt_context_text: str


class ContextAssembler:
    """Assembles bounded, prefix-cache-friendly context for refinement, advisor, and chat."""

    def __init__(self, repo: MeetingRepository) -> None:
        self.repo = repo

    def build_l1_static_anchor(self, meeting_id: str, max_chars: int = 4500) -> tuple[str, list[str], str]:
        """Build deterministic static prefix (frozen bytes for high DeepSeek disk cache hit rate)."""
        meeting = self.repo.get_meeting(meeting_id) or {}
        speakers = self.repo.list_speakers(meeting_id)
        glossary = self.repo.list_glossary(meeting_id, enabled_only=True)
        docs = self.repo.list_docs(meeting_id)

        parts: list[str] = ["【会议元信息】"]
        if meeting.get("title"):
            parts.append(f"- 会议标题：{meeting['title']}")
        if meeting.get("topic"):
            parts.append(f"- 会议主题：{meeting['topic']}")
        if meeting.get("domain"):
            parts.append(f"- 专业领域：{meeting['domain']}")
        if meeting.get("goal"):
            parts.append(f"- 会议目标：{meeting['goal']}")
        if meeting.get("user_stance"):
            parts.append(f"- 我方立场与关注点：{meeting['user_stance']}")

        if speakers:
            parts.append("\n【参会人名录】")
            for s in speakers:
                role_zh = ROLE_LABELS.get(s.get("role", "other"), "参会人")
                parts.append(f"- {s['display_name']}（角色：{role_zh}）")

        terms_plain: list[str] = []
        if glossary:
            parts.append("\n【专有名词与术语词表（必须严格对齐）】")
            for g in glossary[:120]:
                src = g["source_term"]
                tgt = g.get("target_term", "")
                note = g.get("note", "")
                terms_plain.append(src)
                if tgt and tgt != src:
                    terms_plain.append(tgt)
                line = f"- {src}"
                if tgt:
                    line += f" => {tgt}"
                if note:
                    line += f"（{note}）"
                parts.append(line)

        bg_summary = (meeting.get("background_summary") or "").strip()
        if bg_summary:
            parts.append(f"\n【会议背景资料核心摘要】\n{bg_summary[:2200]}")
        elif docs:
            parts.append("\n【已上传会议资料概览】")
            budget = 1600
            for d in docs:
                snippet = (d.get("ai_summary") or d.get("raw_text") or "").strip()[:450]
                if not snippet:
                    continue
                entry = f"- 《{d['filename']}》：{snippet}"
                if budget - len(entry) < 0:
                    break
                parts.append(entry)
                budget -= len(entry)
        if docs and bg_summary:
            doc_names = "、".join(d["filename"] for d in docs[:12])
            parts.append(f"\n【已归档背景文件清单】{doc_names}")

        l1_text = "\n".join(parts)[:max_chars]

        # Compact narrative text for Soniox STT context.text (<= 1500 chars)
        stt_bits: list[str] = []
        if meeting.get("topic"):
            stt_bits.append(f"Topic: {meeting['topic']}")
        if bg_summary:
            stt_bits.append(bg_summary[:1200])
        stt_text = "\n".join(stt_bits)[:1500]

        # Deduplicate terms list preserving order
        seen: set[str] = set()
        uniq_terms: list[str] = []
        for t in terms_plain:
            k = t.lower()
            if k not in seen and len(t) <= 64:
                seen.add(k)
                uniq_terms.append(t)

        return l1_text, uniq_terms[:200], stt_text

    def build_l2_rolling_digest(self, meeting_id: str) -> str:
        digest = self.repo.get_latest_digest(meeting_id)
        if not digest:
            return "（会议刚开始，尚无滚动阶段脉络）"
        lines: list[str] = [f"当前子议题：{digest.get('current_topic') or '讨论中'}"]
        kps = digest.get("key_points") or []
        if kps:
            lines.append("按时间顺序的讨论脉络：")
            for kp in kps[:8]:
                if isinstance(kp, dict):
                    if kp.get("title"):
                        st = f"[{kp['stage']}] " if kp.get("stage") else ""
                        summary = kp.get("summary") or ""
                        pts = kp.get("points") or []
                        lines.append(f"- {st}{kp['title']}：{summary}")
                        for sub in pts[:3]:
                            lines.append(f"  · {sub}")
                    else:
                        spk = f"[{kp.get('speaker', '')}] " if kp.get("speaker") else ""
                        lines.append(f"- {spk}{kp.get('point', '')}")
                else:
                    lines.append(f"- {kp}")
        cons = digest.get("consensus") or []
        if cons:
            lines.append("已达共识：" + "；".join(str(c) for c in cons[:6]))
        oq = digest.get("open_questions") or []
        if oq:
            lines.append("未解分歧/疑问：" + "；".join(str(q) for q in oq[:6]))
        actions = digest.get("action_items") or []
        if actions:
            act_strs = []
            for a in actions[:6]:
                if isinstance(a, dict):
                    act_strs.append(f"{a.get('owner', '待定')}:{a.get('task', '')}")
                else:
                    act_strs.append(str(a))
            lines.append("隐含待办：" + "；".join(act_strs))
        return "\n".join(lines)[:2400]

    def build_l3_recent_window(
        self,
        meeting_id: str,
        limit: int = 20,
        exclude_utterance_id: str | None = None,
    ) -> str:
        speakers = {s["id"]: s for s in self.repo.list_speakers(meeting_id)}
        recent = self.repo.list_recent_utterances(meeting_id, limit=limit + 1)
        lines: list[str] = []
        for u in recent:
            if exclude_utterance_id and u["id"] == exclude_utterance_id:
                continue
            sp = speakers.get(u["speaker_id"], {})
            name = sp.get("display_name", "Speaker")
            role_zh = ROLE_LABELS.get(sp.get("role", "other"), "")
            ts = format_timestamp_ms(u.get("start_ms", 0))
            orig = u.get("corrected_text") or u.get("raw_asr_text") or ""
            trans = u.get("semantic_translation") or u.get("draft_translation") or ""
            header = f"[{ts}] {name}" + (f"({role_zh})" if role_zh else "")
            if trans:
                lines.append(f"{header}:\n  原文: {orig}\n  意译: {trans}")
            else:
                lines.append(f"{header}: {orig}")
        return "\n".join(lines[-limit:]) if lines else "（暂无历史发言）"

    def build_l4_recalled_evidence(
        self,
        meeting_id: str,
        query: str,
        utterance_limit: int = 6,
        chunk_limit: int = 4,
    ) -> str:
        if not query or not query.strip():
            return ""
        speakers = {s["id"]: s for s in self.repo.list_speakers(meeting_id)}
        parts: list[str] = []

        chunks = self.repo.search_chunks_fts(meeting_id, query, limit=chunk_limit)
        if chunks:
            parts.append("【背景资料原文精准召回】")
            for c in chunks:
                ref = f"《{c['filename']}》 {c.get('page_label', '')}".strip()
                parts.append(f"- [{ref}] {c['content'][:550]}")

        utts = self.repo.search_utterances_fts(meeting_id, query, limit=utterance_limit)
        if utts:
            parts.append("\n【历史发言精准召回】")
            for u in utts:
                sp = speakers.get(u["speaker_id"], {})
                ts = format_timestamp_ms(u.get("start_ms", 0))
                parts.append(
                    f"- [{ts}] {sp.get('display_name', 'Speaker')}: "
                    f"{u.get('corrected_text', '')} | 译: {u.get('semantic_translation', '')}"
                )

        return "\n".join(parts)[:4200]

    def assemble(
        self,
        meeting_id: str,
        *,
        recent_limit: int = 20,
        recall_query: str = "",
        exclude_utterance_id: str | None = None,
    ) -> AssembledContext:
        l1, terms, stt_text = self.build_l1_static_anchor(meeting_id)
        l2 = self.build_l2_rolling_digest(meeting_id)
        l3 = self.build_l3_recent_window(
            meeting_id, limit=recent_limit, exclude_utterance_id=exclude_utterance_id
        )
        l4 = self.build_l4_recalled_evidence(meeting_id, recall_query) if recall_query else ""
        return AssembledContext(
            l1_static_anchor=l1,
            l2_rolling_digest=l2,
            l3_recent_window=l3,
            l4_recalled_evidence=l4,
            glossary_terms_plain=terms,
            stt_context_text=stt_text,
        )
