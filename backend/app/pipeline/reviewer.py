"""Post-meeting comprehensive summary generator, polished Markdown docs, and full ZIP archive exporter."""

from __future__ import annotations

import asyncio
import io
import json
import re
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator

from app.audio.exporter import export_meeting_audio
from app.context.memory import ROLE_LABELS, ContextAssembler, format_timestamp_ms
from app.db.repository import MeetingRepository
from app.llm.router import LLMRouter
from app.pipeline.prompts import build_post_meeting_review_messages


def _safe_filename(name: str, fallback: str = "meeting") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (name or "").strip()).strip(" ._")
    return (cleaned or fallback)[:48]


def _format_local_datetime(iso_str: str | None) -> str:
    if not iso_str:
        return "未记录"
    try:
        dt = datetime.fromisoformat(iso_str.replace("Z", "+00:00"))
        return dt.astimezone().strftime("%Y-%m-%d %H:%M")
    except Exception:
        return iso_str[:19].replace("T", " ")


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

    def _collect_review_inputs(self, meeting_id: str) -> dict[str, Any]:
        meeting = self.repo.get_meeting(meeting_id)
        if not meeting:
            raise ValueError("会议不存在")

        ctx = self.assembler.assemble(meeting_id, recent_limit=20)
        speakers = {s["id"]: s for s in self.repo.list_speakers(meeting_id)}
        utts = self.repo.list_utterances(meeting_id)
        cards = self.repo.list_advisor_cards(meeting_id)
        chats = self.repo.list_chat_messages(meeting_id)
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

        advisor_lines: list[str] = []
        for c in reversed(cards[:20]):
            r_s = c.get("range_start_ms")
            r_e = c.get("range_end_ms")
            span = ""
            if r_s is not None:
                s_str = format_timestamp_ms(int(r_s))
                e_str = format_timestamp_ms(int(r_e if r_e is not None else r_s))
                span = f"({s_str}–{e_str}) " if s_str != e_str else f"({s_str}) "
            block = f"- {span}[{c.get('topic_tag', '')}] {c.get('insight_zh', '')}"
            if c.get("perspective_zh"):
                block += f"\n  补充：{c['perspective_zh']}"
            advisor_lines.append(block)

        chat_lines: list[str] = []
        for msg in chats[-30:]:
            role_lbl = "用户提问" if msg["role"] == "user" else "AI 解答"
            img_tag = " [附截屏]" if msg.get("image_path") else ""
            chat_lines.append(f"- **{role_lbl}**{img_tag}：{(msg.get('content') or '').strip()[:900]}")

        glossary_lines = [
            f"- {g['source_term']} => {g.get('target_term', '')} ({g.get('note', '')})"
            for g in glossary
        ]

        return {
            "meeting": meeting,
            "ctx": ctx,
            "speakers": speakers,
            "utts": utts,
            "cards": cards,
            "chats": chats,
            "glossary": glossary,
            "starred_text": "\n".join(starred_lines),
            "advisor_highlights": "\n".join(advisor_lines),
            "chat_highlights": "\n".join(chat_lines),
            "transcript_excerpt": "\n".join(transcript_lines),
            "glossary_text": "\n".join(glossary_lines),
        }

    async def generate_review(self, meeting_id: str) -> str:
        data = self._collect_review_inputs(meeting_id)
        slot = self.llm_router.get_slot("llm_advisor")
        if not slot.api_key.strip():
            md = self._build_offline_review_markdown(
                data["meeting"], data["utts"], data["speakers"], data["cards"], data["glossary"]
            )
            self.repo.update_meeting(meeting_id, review_markdown=md)
            return md

        messages = build_post_meeting_review_messages(
            l1_static_anchor=data["ctx"].l1_static_anchor,
            latest_digest_text=data["ctx"].l2_rolling_digest,
            starred_text=data["starred_text"],
            advisor_highlights=data["advisor_highlights"],
            chat_highlights=data["chat_highlights"],
            transcript_excerpt=data["transcript_excerpt"],
            glossary_text=data["glossary_text"],
        )
        resp = await self.llm_router.complete("llm_advisor", messages, max_tokens=8192)
        self.repo.add_meeting_cost(meeting_id, resp.usage.estimated_cost_usd)
        md = resp.content.strip()
        self.repo.update_meeting(meeting_id, review_markdown=md)
        return md

    async def stream_review(self, meeting_id: str) -> AsyncIterator[dict[str, Any]]:
        """Stream full-context summary report Markdown incrementally via SSE and persist on completion."""
        data = self._collect_review_inputs(meeting_id)
        slot = self.llm_router.get_slot("llm_advisor")
        if not slot.api_key.strip():
            md = self._build_offline_review_markdown(
                data["meeting"], data["utts"], data["speakers"], data["cards"], data["glossary"]
            )
            self.repo.update_meeting(meeting_id, review_markdown=md)
            yield {"type": "delta", "text": md}
            yield {"type": "done", "review_markdown": md}
            return

        messages = build_post_meeting_review_messages(
            l1_static_anchor=data["ctx"].l1_static_anchor,
            latest_digest_text=data["ctx"].l2_rolling_digest,
            starred_text=data["starred_text"],
            advisor_highlights=data["advisor_highlights"],
            chat_highlights=data["chat_highlights"],
            transcript_excerpt=data["transcript_excerpt"],
            glossary_text=data["glossary_text"],
        )
        chunks: list[str] = []
        async for kind, delta in self.llm_router.stream_chat_events("llm_advisor", messages, max_tokens=8192):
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

    # ───────────────────────── Polished Markdown Documents ─────────────────────────

    def build_summary_report_md(self, meeting_id: str) -> str:
        """01_完整会议总结报告.md: Ultimate AI summary + Digest timeline + Advisor + Chat highlights."""
        snap = self.repo.get_meeting_snapshot(meeting_id)
        if not snap:
            raise ValueError("会议不存在")
        m = snap["meeting"]
        digest = snap.get("latest_digest")
        cards = snap.get("advisor_cards") or []
        chats = snap.get("chat_messages") or []

        parts: list[str] = [
            f"# {m['title']} · 会议总结报告",
            "",
            f"> **时间**：{_format_local_datetime(m.get('created_at'))} &nbsp;|&nbsp; "
            f"**时长**：{format_timestamp_ms(int(m.get('duration_sec', 0)) * 1000)} &nbsp;|&nbsp; "
            f"**领域**：{m.get('domain') or '未填写'}",
            "",
        ]

        if m.get("review_markdown"):
            parts.extend([m["review_markdown"].strip(), ""])
        else:
            parts.extend(["*（尚未生成 AI 综合复盘正文，以下整理自本场实时脉络、参谋与对话记录。）*", ""])

        # Appendix A: Chronological Logic Digest
        if digest:
            parts.extend(["---", "", "## 附录 A · 会议逻辑脉络", ""])
            parts.append(f"**主线**：{digest.get('current_topic') or '讨论进行中'}")
            parts.append("")
            for kp in digest.get("key_points") or []:
                if isinstance(kp, dict) and kp.get("title"):
                    st = f"`{kp['stage']}` " if kp.get("stage") else ""
                    parts.append(f"### {st}{kp['title']}")
                    if kp.get("summary"):
                        parts.append(kp["summary"])
                    for sub in kp.get("points") or []:
                        parts.append(f"- {sub}")
                    parts.append("")
                elif isinstance(kp, dict) and kp.get("point"):
                    parts.append(f"- {kp['point']}")
            if digest.get("consensus"):
                parts.append("**已达成共识**")
                for c in digest["consensus"]:
                    parts.append(f"- {c}")
                parts.append("")
            if digest.get("open_questions"):
                parts.append("**待确认问题**")
                for q in digest["open_questions"]:
                    parts.append(f"- {q}")
                parts.append("")
            if digest.get("action_items"):
                parts.append("**下一步待办**")
                for a in digest["action_items"]:
                    owner = a.get("owner") or "待定"
                    dl = a.get("deadline") or "待定"
                    parts.append(f"- [ ] **{owner}**：{a.get('task', '')}（{dl}）")
                parts.append("")

        # Appendix B: Advisor Insights & Speakable Questions
        if cards:
            parts.extend(["---", "", "## 附录 B · 会中参谋洞察与追问参考", ""])
            for idx, c in enumerate(reversed(cards), start=1):
                r_s = c.get("range_start_ms")
                r_e = c.get("range_end_ms")
                span = ""
                if r_s is not None:
                    s_str = format_timestamp_ms(int(r_s))
                    e_str = format_timestamp_ms(int(r_e if r_e is not None else r_s))
                    span = f" `{s_str}–{e_str}`" if s_str != e_str else f" `{s_str}`"
                parts.append(f"### {idx}. {c.get('topic_tag', '洞察')}{span}")
                parts.append(c.get("insight_zh", ""))
                parts.append("")
                for qi, q in enumerate(c.get("questions") or [], start=1):
                    parts.append(f"{qi}. {q.get('angle_zh', '')}")
                    parts.append(f"   > \"{q.get('speakable_en', '')}\"")
                if c.get("perspective_zh"):
                    parts.append("")
                    parts.append(f"**补充**：{c['perspective_zh']}")
                parts.append("")

        # Appendix C: Copilot Chat & Screenshot Q&A
        if chats:
            parts.extend(["---", "", "## 附录 C · 会中自由对话与图表追问记录", ""])
            for msg in chats:
                ts = _format_local_datetime(msg.get("created_at"))
                if msg["role"] == "user":
                    img_note = ""
                    if msg.get("image_path"):
                        img_name = Path(msg["image_path"]).name
                        img_note = f" *(附截图：`05_背景文档与截图/{img_name}`)*"
                    parts.append(f"#### 问（{ts}）{img_note}")
                    parts.append(f"> {msg.get('content', '').strip()}")
                    parts.append("")
                else:
                    parts.append(msg.get("content", "").strip())
                    parts.append("")

        return "\n".join(parts).strip() + "\n"

    def build_bilingual_transcript_md(self, meeting_id: str) -> str:
        """02_完整双语实录.md: Clean editorial bilingual transcript with timestamps, roles & stars."""
        snap = self.repo.get_meeting_snapshot(meeting_id)
        if not snap:
            raise ValueError("会议不存在")
        m = snap["meeting"]
        speakers = {s["id"]: s for s in snap["speakers"]}
        utts = snap["utterances"]

        parts: list[str] = [
            f"# {m['title']} · 完整双语实录",
            "",
            f"> **时间**：{_format_local_datetime(m.get('created_at'))} &nbsp;|&nbsp; "
            f"**时长**：{format_timestamp_ms(int(m.get('duration_sec', 0)) * 1000)} &nbsp;|&nbsp; "
            f"**共 {len(utts)} 条发言**",
            "",
            "---",
            "",
        ]

        if not utts:
            parts.append("（本场会议暂无语音转写记录）")
            return "\n".join(parts) + "\n"

        for u in utts:
            sp = speakers.get(u["speaker_id"], {})
            name = sp.get("display_name", "Speaker")
            role_zh = ROLE_LABELS.get(sp.get("role", "other"), "")
            ts = format_timestamp_ms(int(u.get("start_ms", 0)))
            star = " ★" if u.get("is_starred") else ""
            role_str = f" · {role_zh}" if role_zh else ""

            parts.append(f"### `{ts}` **{name}**{role_str}{star}")
            parts.append("")

            orig = (u.get("corrected_text") or u.get("raw_asr_text") or "").strip()
            trans = (u.get("semantic_translation") or u.get("draft_translation") or "").strip()

            if orig:
                parts.append(f"> {orig}")
                parts.append("")
            if trans:
                parts.append(trans)
                parts.append("")

            notes: list[str] = []
            if u.get("has_correction") and u.get("correction_reason"):
                notes.append(f"已纠偏：{u['correction_reason']}")
            if u.get("audio_verified"):
                note_txt = u.get("audio_note") or "已通过原声模型复核"
                notes.append(f"原声核验：{note_txt}")
            if notes:
                parts.append(f"<sub>{'；'.join(notes)}</sub>")
                parts.append("")

        return "\n".join(parts).strip() + "\n"

    def build_meeting_info_and_glossary_md(self, meeting_id: str) -> str:
        """03_会议信息与术语表.md: Metadata, background summary, speakers, glossary table & docs index."""
        snap = self.repo.get_meeting_snapshot(meeting_id)
        if not snap:
            raise ValueError("会议不存在")
        m = snap["meeting"]
        speakers = snap["speakers"]
        utts = snap["utterances"]
        glossary = snap["glossary"]
        docs = snap["docs"]

        # Count utterances per speaker
        spk_counts: dict[str, int] = {}
        for u in utts:
            sid = u["speaker_id"]
            spk_counts[sid] = spk_counts.get(sid, 0) + 1

        parts: list[str] = [
            f"# {m['title']} · 会议信息与术语表",
            "",
            "## 1. 会议基本信息",
            "",
            "| 项目 | 内容 |",
            "| :--- | :--- |",
            f"| 会议标题 | {m['title']} |",
            f"| 创建时间 | {_format_local_datetime(m.get('created_at'))} |",
            f"| 录制时长 | {format_timestamp_ms(int(m.get('duration_sec', 0)) * 1000)} |",
            f"| 会议主题 | {m.get('topic') or '未填写'} |",
            f"| 专业领域 | {m.get('domain') or '未填写'} |",
            f"| 会议目标 | {m.get('goal') or '未填写'} |",
            f"| 我方立场 | {m.get('user_stance') or '未填写'} |",
            "",
        ]

        if (m.get("background_summary") or "").strip():
            parts.extend(["## 2. 会议背景摘要", "", m["background_summary"].strip(), ""])

        parts.extend(["## 3. 参会人名录", ""])
        if speakers:
            parts.extend(["| 名称 | 角色 | 发言条数 |", "| :--- | :--- | :---: |"])
            for s in speakers:
                role_zh = ROLE_LABELS.get(s.get("role", "other"), "参会人")
                parts.append(f"| {s['display_name']} | {role_zh} | {spk_counts.get(s['id'], 0)} |")
            parts.append("")
        else:
            parts.extend(["（暂无参会人记录）", ""])

        parts.extend(["## 4. 本场专有名词与术语表", ""])
        if glossary:
            parts.extend(["| 原词 | 译法 | 备注 |", "| :--- | :--- | :--- |"])
            for g in glossary:
                src = (g.get("source_term") or "").replace("|", "\\|")
                tgt = (g.get("target_term") or "").replace("|", "\\|")
                note = (g.get("note") or "").replace("|", "\\|")
                parts.append(f"| {src} | {tgt} | {note} |")
            parts.append("")
        else:
            parts.extend(["（本场未配置术语表）", ""])

        parts.extend(["## 5. 关联背景文档清单", ""])
        if docs:
            for d in docs:
                size_kb = max(1, int(d.get("file_size_bytes") or 0) // 1024)
                parts.append(f"- **{d['filename']}**（{size_kb} KB，已打包至 `05_背景文档与截图/`）")
            parts.append("")
        else:
            parts.extend(["（本场未上传背景文档）", ""])

        return "\n".join(parts).strip() + "\n"

    async def export_archive_zip(
        self, meeting_id: str, *, ensure_ai_summary: bool = True
    ) -> tuple[bytes, str]:
        """
        Build a complete, self-contained meeting ZIP archive:
          - 01_完整会议总结报告.md (AI synthesis across ALL contexts: docs, digest, advisor, chat, transcript)
          - 02_完整双语实录.md
          - 03_会议信息与术语表.md
          - 04_完整会议录音.mp3 (or .wav fallback if ffmpeg missing)
          - 05_背景文档与截图/ (original uploaded docs + pasted screenshots)
          - 06_原始数据备份.json
        """
        m = self.repo.get_meeting(meeting_id)
        if not m:
            raise ValueError("会议不存在")

        # Generate ultimate AI summary automatically if not generated yet and LLM key is ready
        if ensure_ai_summary and not (m.get("review_markdown") or "").strip():
            has_content = bool(self.repo.list_utterances(meeting_id) or self.repo.list_chat_messages(meeting_id))
            slot = self.llm_router.get_slot("llm_advisor")
            if has_content and slot.api_key.strip():
                await self.generate_review(meeting_id)

        # Mix and encode full audio in worker thread so event loop stays responsive
        audio_result = await asyncio.to_thread(export_meeting_audio, self.repo, meeting_id, prefer_mp3=True)

        # Fetch full snapshot once instead of 5 redundant full-table DB reads
        snap = self.repo.get_meeting_snapshot(meeting_id)
        if not snap:
            raise ValueError("会议不存在")

        zip_path, zip_name = await asyncio.to_thread(
            self._build_archive_zip_file_sync, snap, audio_result
        )
        try:
            return zip_path.read_bytes(), zip_name
        finally:
            zip_path.unlink(missing_ok=True)

    async def export_archive_zip_file(
        self, meeting_id: str, *, ensure_ai_summary: bool = True
    ) -> tuple[Path, str]:
        """Stream-friendly ZIP archive builder writing to a temporary file off the event loop."""
        m = self.repo.get_meeting(meeting_id)
        if not m:
            raise ValueError("会议不存在")

        if ensure_ai_summary and not (m.get("review_markdown") or "").strip():
            has_content = bool(self.repo.list_utterances(meeting_id) or self.repo.list_chat_messages(meeting_id))
            slot = self.llm_router.get_slot("llm_advisor")
            if has_content and slot.api_key.strip():
                await self.generate_review(meeting_id)

        audio_result = await asyncio.to_thread(export_meeting_audio, self.repo, meeting_id, prefer_mp3=True)
        snap = self.repo.get_meeting_snapshot(meeting_id)
        if not snap:
            raise ValueError("会议不存在")

        return await asyncio.to_thread(self._build_archive_zip_file_sync, snap, audio_result)

    def _build_archive_zip_file_sync(
        self, snap: dict[str, Any], audio_result: tuple[bytes, str, str] | None
    ) -> tuple[Path, str]:
        import tempfile
        from app.config import UPLOADS_DIR

        m = snap["meeting"]
        meeting_id = m["id"]
        summary_md = self.build_summary_report_md(meeting_id)
        transcript_md = self.build_bilingual_transcript_md(meeting_id)
        info_md = self.build_meeting_info_and_glossary_md(meeting_id)
        backup_json = json.dumps(snap, ensure_ascii=False, indent=2)

        safe_title = _safe_filename(m.get("title") or "meeting")
        root_folder = f"{safe_title}_会议档案"
        uploads_root = UPLOADS_DIR.resolve()

        tf = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
        tmp_zip_path = Path(tf.name)
        tf.close()

        with zipfile.ZipFile(tmp_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr(f"{root_folder}/01_完整会议总结报告.md", summary_md.encode("utf-8"))
            zf.writestr(f"{root_folder}/02_完整双语实录.md", transcript_md.encode("utf-8"))
            zf.writestr(f"{root_folder}/03_会议信息与术语表.md", info_md.encode("utf-8"))

            if audio_result:
                audio_bytes, ext, _mime = audio_result
                zf.writestr(
                    f"{root_folder}/04_完整会议录音.{ext}",
                    audio_bytes,
                    compress_type=zipfile.ZIP_STORED if ext == "mp3" else zipfile.ZIP_DEFLATED,
                )

            used_names: set[str] = set()

            def _unique_asset_name(raw_name: str) -> str:
                base = Path(raw_name).name or "file"
                if base not in used_names:
                    used_names.add(base)
                    return base
                stem = Path(base).stem
                suf = Path(base).suffix
                i = 2
                while f"{stem}_{i}{suf}" in used_names:
                    i += 1
                final = f"{stem}_{i}{suf}"
                used_names.add(final)
                return final

            def _safe_pack_file(raw_path: str, display_name: str) -> None:
                if not raw_path:
                    return
                try:
                    fp = Path(raw_path).resolve()
                    if fp.is_relative_to(uploads_root) and fp.is_file():
                        arc = f"{root_folder}/05_背景文档与截图/{_unique_asset_name(display_name or fp.name)}"
                        zf.write(fp, arcname=arc)
                except Exception:
                    pass

            for doc in snap.get("docs") or []:
                _safe_pack_file(doc.get("file_path") or "", doc.get("filename") or "")

            for msg in snap.get("chat_messages") or []:
                ip = msg.get("image_path") or ""
                _safe_pack_file(ip, Path(ip).name if ip else "")

            zf.writestr(f"{root_folder}/06_原始数据备份.json", backup_json.encode("utf-8"))

        return tmp_zip_path, f"{safe_title}_会议档案.zip"

    def export_markdown(self, meeting_id: str) -> str:
        """Combined single-file Markdown export (Summary + Info/Glossary + Full Bilingual Transcript)."""
        return (
            self.build_summary_report_md(meeting_id)
            + "\n---\n\n"
            + self.build_meeting_info_and_glossary_md(meeting_id)
            + "\n---\n\n"
            + self.build_bilingual_transcript_md(meeting_id)
        )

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
            "## 1. 一句话总结与核心结论",
            f"- 主题：{meeting.get('topic') or meeting.get('title')}",
            f"- 背景摘要：{meeting.get('background_summary') or '无'}",
            f"- 共沉淀 {len(utts)} 条双语发言、{len(cards)} 张 AI 参谋记录（*离线汇总版，配置 LLM Key 后自动生成深度总结*）。",
            "",
            "## 2. 会议逻辑脉络与核心内容",
        ]
        for c in cards[:6]:
            lines.append(f"- **{c.get('topic_tag', '议题')}**：{c.get('insight_zh', '')}")
        lines.extend(["", "## 3. 关键判断与原话摘录"])
        for u in (starred or utts[:5]):
            sp = speakers.get(u["speaker_id"], {}).get("display_name", "Speaker")
            lines.append(f"- **{sp}**：{u.get('semantic_translation', '')}  \n  *Original: {u.get('corrected_text', '')}*")
        lines.extend(["", "## 4. 关键问答、延伸分析与图表要点", "- 详见下方附录与双语实录。", ""])
        lines.extend(["## 5. 共识、待确认与下一步待办"])
        digest = self.repo.get_latest_digest(meeting["id"])
        if digest and digest.get("action_items"):
            for item in digest.get("action_items") or []:
                lines.append(f"- [ ] **{item.get('owner', '待定')}**：{item.get('task', '')}（{item.get('deadline', '待定')}）")
        else:
            lines.append("- 待整理。")
        lines.extend(["", "## 6. 本场核心术语", "| 术语原文 | 中文译法 | 备注 |", "| :--- | :--- | :--- |"])
        for g in glossary:
            lines.append(f"| {g['source_term']} | {g.get('target_term', '')} | {g.get('note', '')} |")
        return "\n".join(lines)
