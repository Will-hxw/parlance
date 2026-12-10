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

    def build_l1_static_anchor(self, meeting_id: str, max_chars: int = 24000) -> tuple[str, list[str], str]:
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
            parts.append(f"\n【用户填写的会议背景摘要】\n{bg_summary[:2800]}")

        # ALWAYS include detailed AI-organized transcriptions of all uploaded background docs in L1
        # Fixed budget allocation: never drop an entire document because of header overhead!
        if docs:
            valid_docs = [d for d in docs if (d.get("ai_summary") or d.get("raw_text") or "").strip()]
            if valid_docs:
                parts.append("\n【已上传背景文档详细整理（内部上下文，完整保留细节与指标）】")
                header_len = sum(len(p) + 1 for p in parts)
                doc_budget = max(4000, min(16000, max_chars - header_len - 100))
                docs_slice = valid_docs[:12]
                remaining = doc_budget
                for idx, d in enumerate(docs_slice):
                    left_count = len(docs_slice) - idx
                    hdr = f"--- 文档：《{d['filename']}》 ---\n"
                    avail_for_this = max(300, (remaining // left_count) - len(hdr) - 24)
                    full_txt = (d.get("ai_summary") or d.get("raw_text") or "").strip()
                    snippet = full_txt[:avail_for_this]
                    if len(full_txt) > len(snippet):
                        snippet += "\n…（文档较长，已节选前段，可用工具翻阅其余章节）"
                    entry = hdr + snippet
                    if remaining < len(hdr) + 120:
                        break
                    if len(entry) > remaining:
                        entry = entry[: max(len(hdr) + 80, remaining)]
                    parts.append(entry)
                    remaining -= len(entry) + 1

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
        max_chars: int = 75000,
        tail_chars: int = 55000,
        epoch_step_chars: int = 20000,
    ) -> tuple[str, bool, int]:
        """
        Format the complete refined bilingual transcript in chronological order.
        Returns (formatted_text, was_truncated, total_utterance_count).

        KV-Cache stability design:
        - Omits volatile '★' star markers from the frozen prefix (starred items are passed as dynamic overlay).
        - For ultra-long meetings (> max_chars), uses coarse Epoch Drop (stepping by ~epoch_step_chars)
          instead of per-utterance sliding head truncation, keeping the prefix byte-identical for ~20-30 min!
        """
        speakers = {s["id"]: s for s in self.repo.list_speakers(meeting_id)}
        utts = self.repo.list_utterances(meeting_id)
        if not utts:
            return "（暂无发言记录）", False, 0

        entries: list[str] = []
        cum_lens: list[int] = []
        total_len = 0
        for u in utts:
            sp = speakers.get(u["speaker_id"], {})
            name = sp.get("display_name", "Speaker")
            ts = format_timestamp_ms(int(u.get("start_ms", 0)))
            orig = (u.get("corrected_text") or u.get("raw_asr_text") or "").strip()
            trans = (u.get("semantic_translation") or u.get("draft_translation") or "").strip()
            if trans:
                block = f"[{ts}] {name}: {orig}\n  译: {trans}"
            else:
                block = f"[{ts}] {name}: {orig}"
            entries.append(block)
            total_len += len(block) + 1
            cum_lens.append(total_len)

        if total_len <= max_chars:
            return "\n".join(entries), False, len(utts)

        # Coarse Epoch Drop: drop in multiples of epoch_step_chars so the dropped cutoff stays stable
        # across dozens of new utterances instead of shifting every single turn.
        excess = max(0, total_len - tail_chars)
        step = max(8000, epoch_step_chars)
        drop_target_chars = ((excess + step - 1) // step) * step
        drop_idx = 0
        for i, clen in enumerate(cum_lens):
            if clen >= drop_target_chars:
                drop_idx = i + 1
                break
        if drop_idx >= len(entries):
            drop_idx = max(0, len(entries) - 20)

        kept = entries[drop_idx:]
        cutoff_ts = format_timestamp_ms(int(utts[drop_idx].get("start_ms", 0))) if drop_idx < len(utts) else "00:00"
        header = (
            f"（超长会议分代窗口：本段实录自 [{cutoff_ts}] 起展示完整双语原文；"
            f"[{cutoff_ts}] 之前的早期议题已沉淀在脉络 Memory 中，如需核实早期原话请调用 read_transcript_range 或 search_meeting_evidence 工具）\n"
        )
        return header + "\n".join(kept), True, len(utts)

    def build_kv_transcript_split(
        self,
        meeting_id: str,
        *,
        max_chars: int = 75000,
        tail_chars: int = 55000,
    ) -> tuple[str, str, str, bool, int]:
        """
        Split transcript into:
        - frozen_transcript: settled utterances (refined/failed) safe for append-only KV Cache prefix;
        - pending_tail: unrefined tail utterances (queued/refining) kept out of prefix so in-place refinement never busts cache;
        - starred_overlay: lightweight list of starred timestamps/snippets for dynamic user turn.
        """
        speakers = {s["id"]: s for s in self.repo.list_speakers(meeting_id)}
        utts = self.repo.list_utterances(meeting_id)
        if not utts:
            return "（暂无发言记录）", "", "", False, 0

        # Find contiguous unrefined tail so prefix stays strictly append-only
        split_idx = len(utts)
        while split_idx > 0 and utts[split_idx - 1].get("status") in ("queued", "refining"):
            split_idx -= 1

        frozen_utts = utts[:split_idx]
        pending_utts = utts[split_idx:]

        def _fmt(u: dict[str, Any]) -> str:
            sp = speakers.get(u["speaker_id"], {})
            name = sp.get("display_name", "Speaker")
            ts = format_timestamp_ms(int(u.get("start_ms", 0)))
            orig = (u.get("corrected_text") or u.get("raw_asr_text") or "").strip()
            trans = (u.get("semantic_translation") or u.get("draft_translation") or "").strip()
            return f"[{ts}] {name}: {orig}\n  译: {trans}" if trans else f"[{ts}] {name}: {orig}"

        frozen_entries: list[str] = []
        cum_lens: list[int] = []
        total_len = 0
        for u in frozen_utts:
            blk = _fmt(u)
            frozen_entries.append(blk)
            total_len += len(blk) + 1
            cum_lens.append(total_len)

        was_truncated = False
        if not frozen_entries:
            frozen_text = "（开场发言正在精译中，见下方最新动态片段）"
        elif total_len <= max_chars:
            frozen_text = "\n".join(frozen_entries)
        else:
            was_truncated = True
            excess = max(0, total_len - tail_chars)
            step = 20000
            drop_target = ((excess + step - 1) // step) * step
            drop_idx = 0
            for i, clen in enumerate(cum_lens):
                if clen >= drop_target:
                    drop_idx = i + 1
                    break
            if drop_idx >= len(frozen_entries):
                drop_idx = max(0, len(frozen_entries) - 20)
            kept = frozen_entries[drop_idx:]
            cutoff_ts = format_timestamp_ms(int(frozen_utts[drop_idx].get("start_ms", 0)))
            header = (
                f"（超长会议分代窗口：本段实录自 [{cutoff_ts}] 起展示完整双语原文；"
                f"[{cutoff_ts}] 之前的早期议题已沉淀在脉络 Memory 中，如需核实早期原话请调用 read_transcript_range 或 search_meeting_evidence 工具）\n"
            )
            frozen_text = header + "\n".join(kept)

        pending_text = "\n".join(_fmt(u) for u in pending_utts) if pending_utts else ""

        starred_lines: list[str] = []
        for u in utts:
            if u.get("is_starred"):
                ts = format_timestamp_ms(int(u.get("start_ms", 0)))
                sp = speakers.get(u["speaker_id"], {}).get("display_name", "Speaker")
                orig = (u.get("corrected_text") or u.get("raw_asr_text") or "").strip()[:120]
                starred_lines.append(f"- ★ [{ts}] {sp}: {orig}")
        starred_overlay = "\n".join(starred_lines[-15:]) if starred_lines else ""

        return frozen_text, pending_text, starred_overlay, was_truncated, len(utts)

    def has_long_documents(self, meeting_id: str, threshold_chars: int = 8000) -> bool:
        """True if meeting has uploaded docs whose verbatim raw text exceeds L1 snippet budget."""
        docs = self.repo.list_docs(meeting_id)
        if not docs:
            return False
        total_raw = sum(len((d.get("raw_text") or "").strip()) for d in docs)
        return total_raw > threshold_chars

    def build_docs_corpus(self, meeting_id: str, max_chars: int = 16000) -> str:
        """Assemble supplementary raw text ONLY for docs whose raw text is significantly richer than L1 summary."""
        docs = self.repo.list_docs(meeting_id)
        if not docs:
            return ""
        extra_docs = []
        for d in docs:
            raw_t = (d.get("raw_text") or "").strip()
            org_t = (d.get("ai_summary") or "").strip()
            # Skip short docs already 100% covered in L1 detailed notes to avoid wasting context tokens
            if raw_t and (len(raw_t) > max(len(org_t) + 800, 3000) or not org_t):
                extra_docs.append((d, raw_t))
        if not extra_docs:
            return ""
        parts: list[str] = []
        remaining = max_chars
        for idx, (d, raw_t) in enumerate(extra_docs[:8]):
            left = len(extra_docs[:8]) - idx
            hdr = f"=== 背景文档原文：《{d['filename']}》 ===\n"
            avail = max(400, (remaining // left) - len(hdr) - 40)
            snippet = raw_t[:avail]
            if len(raw_t) > len(snippet):
                snippet += "\n…（文档原文较长已节选，可调用 read_document_section 或 search_meeting_evidence 翻阅具体页码）"
            entry = hdr + snippet
            if remaining < len(hdr) + 150:
                break
            parts.append(entry[:remaining])
            remaining -= len(entry) + 2
        return "\n\n".join(parts)

    def build_l3_recent_window(
        self,
        meeting_id: str,
        limit: int = 20,
        exclude_utterance_id: str | None = None,
        before_seq_no: int | None = None,
    ) -> str:
        speakers = {s["id"]: s for s in self.repo.list_speakers(meeting_id)}
        if before_seq_no is not None and before_seq_no > 0:
            recent = self.repo.list_utterances_before_seq(meeting_id, before_seq_no, limit=limit + 1)
        else:
            recent = self.repo.list_recent_utterances(meeting_id, limit=limit + 1)
        lines: list[str] = []
        for u in recent:
            if exclude_utterance_id and u["id"] == exclude_utterance_id:
                continue
            sp = speakers.get(u["speaker_id"], {})
            name = sp.get("display_name", "Speaker")
            role_zh = ROLE_LABELS.get(sp.get("role", "other"), "")
            ts = format_timestamp_ms(u.get("start_ms", 0))
            is_settled = u.get("status") == "refined"
            orig = u.get("corrected_text") or u.get("raw_asr_text") or ""
            # Only feed verified semantic translations from settled prior turns; avoid propagating noisy draft_translation
            trans = u.get("semantic_translation") or "" if is_settled else ""
            header = f"[{ts}] {name}" + (f"({role_zh})" if role_zh else "")
            if trans:
                lines.append(f"{header}:\n  原文: {orig}\n  意译: {trans}")
            else:
                tag = " [初稿]" if not is_settled else ""
                lines.append(f"{header}{tag}: {orig}")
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
        before_seq_no: int | None = None,
    ) -> AssembledContext:
        l1, terms, stt_text = self.build_l1_static_anchor(meeting_id)
        l2 = self.build_l2_rolling_digest(meeting_id)
        l3 = self.build_l3_recent_window(
            meeting_id,
            limit=recent_limit,
            exclude_utterance_id=exclude_utterance_id,
            before_seq_no=before_seq_no,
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
