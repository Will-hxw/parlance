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

    def build_l1_static_anchor(self, meeting_id: str, max_chars: int = 18000) -> tuple[str, list[str], str]:
        """Build deterministic static prefix (L1 = meeting info + glossary + detailed hidden doc transcripts)."""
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
            parts.append(f"\n【用户填写的会议背景摘要】\n{bg_summary[:2200]}")

        # ALWAYS include detailed AI-organized transcriptions of all uploaded background docs in L1
        if docs:
            valid_docs = [d for d in docs if (d.get("ai_summary") or d.get("raw_text") or "").strip()]
            if valid_docs:
                parts.append("\n【已上传背景文档详细整理（内部上下文，完整保留细节与指标）】")
                doc_budget = 12000
                per_doc = max(1800, doc_budget // len(valid_docs))
                for d in valid_docs[:12]:
                    snippet = (d.get("ai_summary") or d.get("raw_text") or "").strip()[:per_doc]
                    entry = f"--- 文档：《{d['filename']}》 ---\n{snippet}"
                    if doc_budget - len(entry) < 0 and len(parts) > 1:
                        break
                    parts.append(entry)
                    doc_budget -= len(entry)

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
        lines: list[str] = [f"全局态势：{digest.get('current_topic') or '讨论中'}"]
        kps = digest.get("key_points") or []
        status_map = {"active": "讨论中", "concluded": "已收敛", "revisited": "回绕补充"}
        tag_map = {"core": "核心", "decision": "拍板", "risk": "风险", "tension": "分歧", "metric": "指标"}
        if kps:
            lines.append("按议题板块组织的会议 Memory 框架（已过滤闲聊垃圾时间）：")
            for idx, kp in enumerate(kps[:12], start=1):
                if isinstance(kp, dict):
                    if kp.get("title"):
                        st = f"[{kp['stage']}] " if kp.get("stage") else ""
                        status_lbl = status_map.get(str(kp.get("status") or ""), "")
                        status_str = f"（{status_lbl}）" if status_lbl else ""
                        summary = kp.get("summary") or ""
                        lines.append(
                            f"议题 {idx} {st}{kp['title']}{status_str}"
                            + (f"：{summary}" if summary else "")
                        )
                        nodes = kp.get("nodes") or []
                        if nodes:
                            for nd in nodes[:6]:
                                if isinstance(nd, dict) and nd.get("point"):
                                    tg = tag_map.get(str(nd.get("tag") or ""), "")
                                    tg_str = f"[{tg}] " if tg else ""
                                    lines.append(f"  · {tg_str}{nd['point']}")
                                    for det in (nd.get("details") or [])[:3]:
                                        lines.append(f"    - {det}")
                                elif isinstance(nd, str) and nd.strip():
                                    lines.append(f"  · {nd.strip()}")
                        else:
                            for sub in (kp.get("points") or [])[:4]:
                                lines.append(f"  · {sub}")
                    else:
                        spk = f"[{kp.get('speaker', '')}] " if kp.get("speaker") else ""
                        lines.append(f"- {spk}{kp.get('point', '')}")
                else:
                    lines.append(f"- {kp}")

        if digest.get("is_memory_tree"):
            anchors = digest.get("anchors") or digest.get("consensus") or []
            if anchors:
                lines.append("硬指标与关键锚点：" + "；".join(str(a) for a in anchors[:8]))
        else:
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
        return "\n".join(lines)[:6000]

    def build_full_transcript(
        self,
        meeting_id: str,
        *,
        max_chars: int = 70000,
        tail_chars: int = 55000,
    ) -> tuple[str, bool, int]:
        """
        Format the complete refined bilingual transcript in chronological order.
        Returns (formatted_text, was_truncated, total_utterance_count).
        Prefix-stable (append-only) to maximize LLM prompt disk cache hits.
        """
        speakers = {s["id"]: s for s in self.repo.list_speakers(meeting_id)}
        utts = self.repo.list_utterances(meeting_id)
        if not utts:
            return "（暂无发言记录）", False, 0

        entries: list[str] = []
        total_len = 0
        for u in utts:
            sp = speakers.get(u["speaker_id"], {})
            name = sp.get("display_name", "Speaker")
            ts = format_timestamp_ms(int(u.get("start_ms", 0)))
            star = " ★" if u.get("is_starred") else ""
            orig = (u.get("corrected_text") or u.get("raw_asr_text") or "").strip()
            trans = (u.get("semantic_translation") or u.get("draft_translation") or "").strip()
            if trans:
                block = f"[{ts}] {name}{star}: {orig}\n  译: {trans}"
            else:
                block = f"[{ts}] {name}{star}: {orig}"
            entries.append(block)
            total_len += len(block) + 1

        if total_len <= max_chars:
            return "\n".join(entries), False, len(utts)

        # Ultra-long meeting (> ~3.5 hours): keep the latest tail_chars cleanly at line boundaries
        kept: list[str] = []
        acc = 0
        for block in reversed(entries):
            if acc + len(block) + 1 > tail_chars and kept:
                break
            kept.append(block)
            acc += len(block) + 1
        kept.reverse()
        skipped = len(entries) - len(kept)
        header = f"（会议总计 {len(utts)} 条，前 {skipped} 条已浓缩在上方层次脉络 Memory 中，以下为最近 {len(kept)} 条完整实录）\n"
        return header + "\n".join(kept), True, len(utts)

    def build_docs_corpus(self, meeting_id: str, max_chars: int = 20000) -> str:
        """Assemble detailed raw/organized text of uploaded background documents evenly within budget."""
        docs = self.repo.list_docs(meeting_id)
        if not docs:
            return ""
        valid_docs = [d for d in docs if (d.get("ai_summary") or d.get("raw_text") or "").strip()]
        if not valid_docs:
            return ""
        per_doc = max(2000, max_chars // len(valid_docs))
        parts: list[str] = []
        used = 0
        for d in valid_docs:
            # Prefer full raw_text if richer than ai_summary (for verbatim page/quote lookup); else ai_summary
            raw_t = (d.get("raw_text") or "").strip()
            org_t = (d.get("ai_summary") or "").strip()
            text = raw_t if len(raw_t) > len(org_t) else (org_t or raw_t)
            snippet = text[:per_doc]
            if len(text) > per_doc:
                snippet += "\n...（文档较长已节选，可用工具检索具体页码）"
            entry = f"=== 背景文档原文：《{d['filename']}》 ===\n{snippet}"
            if used + len(entry) > max_chars + 1000 and parts:
                break
            parts.append(entry)
            used += len(entry)
        return "\n\n".join(parts)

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

        chunks = self.repo.search_chunks_fts(meeting_id, query, limit=chunk_limit) if chunk_limit > 0 else []
        if chunks:
            parts.append("【背景资料原文精准召回】")
            for c in chunks:
                ref = f"《{c['filename']}》 {c.get('page_label', '')}".strip()
                parts.append(f"- [{ref}] {c['content'][:550]}")

        utts = self.repo.search_utterances_fts(meeting_id, query, limit=utterance_limit) if utterance_limit > 0 else []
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
