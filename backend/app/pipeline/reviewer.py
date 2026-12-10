"""Post-meeting comprehensive summary generator, polished Markdown docs, and full ZIP archive exporter."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, AsyncIterator, Awaitable, Callable

from app.audio.exporter import export_meeting_audio_to_file
from app.context.memory import ROLE_LABELS, ContextAssembler, format_timestamp_ms
from app.db.repository import MeetingRepository
from app.llm.router import LLMRouter, LLMUsage
from app.pipeline.prompts import build_post_meeting_review_messages

logger = logging.getLogger("meeting_ai.pipeline.reviewer")

BroadcastFn = Callable[[str, dict], Awaitable[None]]


def _safe_filename(name: str, fallback: str = "meeting") -> str:
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "_", (name or "").strip()).strip(" ._")
    return (cleaned or fallback)[:48]


def _md_cell(val: Any) -> str:
    return str(val or "").replace("|", "\\|").replace("\r", " ").replace("\n", " ").strip()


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
        broadcast: BroadcastFn | None = None,
    ) -> None:
        self.repo = repo
        self.llm_router = llm_router
        self.assembler = assembler
        self.broadcast = broadcast
        self._review_locks: dict[str, asyncio.Lock] = {}

    def _get_review_lock(self, meeting_id: str) -> asyncio.Lock:
        lock = self._review_locks.get(meeting_id)
        if lock is None:
            lock = asyncio.Lock()
            self._review_locks[meeting_id] = lock
        return lock

    def release_meeting_resources(self, meeting_id: str) -> None:
        self._review_locks.pop(meeting_id, None)

    async def _broadcast_meeting_update(self, meeting_id: str, cost_usd: float | None = None) -> None:
        if not self.broadcast:
            return
        m = self.repo.get_meeting(meeting_id)
        if m:
            await self.broadcast(meeting_id, {"type": "meeting_updated", "meeting": m})
        if cost_usd is not None:
            await self.broadcast(
                meeting_id, {"type": "cost_updated", "estimated_cost_usd": round(cost_usd, 5)}
            )

    def _collect_review_inputs(self, meeting_id: str) -> dict[str, Any]:
        meeting = self.repo.get_meeting(meeting_id)
        if not meeting:
            raise ValueError("会议不存在")

        ctx = self.assembler.assemble(meeting_id, recent_limit=20)
        docs_corpus = self.assembler.build_docs_corpus(meeting_id, max_chars=14000)
        full_transcript, _, _ = self.assembler.build_full_transcript(
            meeting_id, max_chars=80000, tail_chars=70000
        )
        speakers = {s["id"]: s for s in self.repo.list_speakers(meeting_id)}
        utts = self.repo.list_utterances(meeting_id)
        cards = self.repo.list_advisor_cards(meeting_id)
        chats = self.repo.list_chat_messages(meeting_id)
        glossary = self.repo.list_glossary(meeting_id, enabled_only=True)

        starred_lines: list[str] = []
        for u in utts:
            if not u.get("is_starred"):
                continue
            sp = speakers.get(u["speaker_id"], {})
            ts = format_timestamp_ms(int(u.get("start_ms", 0)))
            orig = u.get("corrected_text") or u.get("raw_asr_text") or ""
            trans = u.get("semantic_translation") or u.get("draft_translation") or ""
            starred_lines.append(f"[{ts}] {sp.get('display_name', 'Speaker')}: {orig}\n  译: {trans}")

        advisor_lines: list[str] = []
        for c in reversed(cards[:50]):
            r_s = c.get("range_start_ms")
            r_e = c.get("range_end_ms")
            span = ""
            if r_s is not None:
                s_str = format_timestamp_ms(int(r_s))
                e_str = format_timestamp_ms(int(r_e if r_e is not None else r_s))
                span = f"({s_str}–{e_str}) " if s_str != e_str else f"({s_str}) "
            block_parts = [f"- {span}[{c.get('topic_tag', '')}] {c.get('insight_zh', '')}"]
            for sec in c.get("sections") or []:
                if isinstance(sec, dict) and sec.get("title"):
                    block_parts.append(f"  · 事件「{sec['title']}」({sec.get('time_range', '')})：{sec.get('tldr', '')}")
                    for lp in sec.get("logic_points") or []:
                        block_parts.append(f"    - {lp}")
                    for rk in sec.get("subtext_and_risks") or []:
                        block_parts.append(f"    ! 潜台词/风险：{rk}")
                    for q in sec.get("questions") or []:
                        if isinstance(q, dict) and q.get("angle_zh"):
                            block_parts.append(f"    ? 追问：{q['angle_zh']}")
            for gap in c.get("gaps_and_advice") or []:
                block_parts.append(f"  · 把关建议：{gap}")
            for q in c.get("questions") or []:
                if isinstance(q, dict) and q.get("angle_zh"):
                    block_parts.append(f"  · 追问角度：{q['angle_zh']}")
            if c.get("perspective_zh"):
                block_parts.append(f"  · 补充：{c['perspective_zh']}")
            advisor_lines.append("\n".join(block_parts))

        chat_lines: list[str] = []
        for msg in chats[-60:]:
            role_lbl = "用户提问" if msg["role"] == "user" else "AI 解答"
            img_tag = " [附截屏]" if msg.get("image_path") else ""
            chat_lines.append(f"- **{role_lbl}**{img_tag}：{(msg.get('content') or '').strip()[:1200]}")

        return {
            "meeting": meeting,
            "ctx": ctx,
            "docs_corpus": docs_corpus,
            "speakers": speakers,
            "utts": utts,
            "cards": cards,
            "chats": chats,
            "glossary": glossary,
            "starred_text": "\n".join(starred_lines),
            "advisor_highlights": "\n".join(advisor_lines),
            "chat_highlights": "\n".join(chat_lines),
            "transcript_excerpt": full_transcript,
        }

    async def generate_review(self, meeting_id: str) -> str:
        async with self._get_review_lock(meeting_id):
            return await self._generate_review_locked(meeting_id)

    async def _generate_review_locked(self, meeting_id: str) -> str:
        data = self._collect_review_inputs(meeting_id)
        slot = self.llm_router.get_slot("llm_advisor")
        if not slot.api_key.strip():
            md = self._build_offline_review_markdown(
                data["meeting"], data["utts"], data["speakers"], data["cards"], data["glossary"]
            )
            self.repo.update_meeting(meeting_id, review_markdown=md)
            await self._broadcast_meeting_update(meeting_id)
            return md

        messages = build_post_meeting_review_messages(
            l1_static_anchor=data["ctx"].l1_static_anchor,
            docs_corpus=data["docs_corpus"],
            latest_digest_text=data["ctx"].l2_rolling_digest,
            starred_text=data["starred_text"],
            advisor_highlights=data["advisor_highlights"],
            chat_highlights=data["chat_highlights"],
            transcript_excerpt=data["transcript_excerpt"],
        )
        resp = await self.llm_router.complete(
            "llm_advisor", messages, max_tokens=40960, reasoning_effort="max"
        )
        total_cost = self.repo.add_meeting_cost(meeting_id, resp.usage.estimated_cost_usd)
        md = resp.content.strip()
        if not md:
            raise ValueError("模型未返回复盘内容，请检查槽位 2 配置")
        self.repo.update_meeting(meeting_id, review_markdown=md)
        await self._broadcast_meeting_update(meeting_id, cost_usd=total_cost)
        return md

    async def stream_review(self, meeting_id: str) -> AsyncIterator[dict[str, Any]]:
        """Stream full-context ultimate Report Markdown incrementally via SSE and persist on completion."""
        async with self._get_review_lock(meeting_id):
            data = self._collect_review_inputs(meeting_id)
            slot = self.llm_router.get_slot("llm_advisor")
            if not slot.api_key.strip():
                md = self._build_offline_review_markdown(
                    data["meeting"], data["utts"], data["speakers"], data["cards"], data["glossary"]
                )
                self.repo.update_meeting(meeting_id, review_markdown=md)
                await self._broadcast_meeting_update(meeting_id)
                yield {"type": "delta", "text": md}
                yield {"type": "done", "review_markdown": md}
                return

            messages = build_post_meeting_review_messages(
                l1_static_anchor=data["ctx"].l1_static_anchor,
                docs_corpus=data["docs_corpus"],
                latest_digest_text=data["ctx"].l2_rolling_digest,
                starred_text=data["starred_text"],
                advisor_highlights=data["advisor_highlights"],
                chat_highlights=data["chat_highlights"],
                transcript_excerpt=data["transcript_excerpt"],
            )
            chunks: list[str] = []
            stream_usage: LLMUsage | None = None
            async for kind, delta in self.llm_router.stream_chat_events(
                "llm_advisor", messages, max_tokens=40960, reasoning_effort="max"
            ):
                if kind == "thinking":
                    yield {"type": "thinking", "text": str(delta)}
                elif kind == "usage" and isinstance(delta, LLMUsage):
                    stream_usage = delta
                elif kind == "content":
                    txt = str(delta)
                    chunks.append(txt)
                    yield {"type": "delta", "text": txt}

            md = "".join(chunks).strip()
            if not md:
                raise ValueError("模型未返回复盘内容，请检查槽位 2 配置")
            total_cost: float | None = None
            if stream_usage and stream_usage.estimated_cost_usd > 0:
                total_cost = self.repo.add_meeting_cost(meeting_id, stream_usage.estimated_cost_usd)
            self.repo.update_meeting(meeting_id, review_markdown=md)
            await self._broadcast_meeting_update(meeting_id, cost_usd=total_cost)
            yield {"type": "done", "review_markdown": md}

    # ───────────────────────── Polished Markdown Documents ─────────────────────────

    def build_summary_report_md(
        self, meeting_id: str, *, snap: dict[str, Any] | None = None
    ) -> str:
        """01_完整会议总结报告.md: Directly uses the ultimate post-meeting Report (unified with 复盘)."""
        snap = snap or self.repo.get_meeting_snapshot(meeting_id)
        if not snap:
            raise ValueError("会议不存在")
        m = snap["meeting"]
        utts = snap.get("utterances") or []

        parts: list[str] = [
            f"# {m['title']} · 会议总结报告",
            "",
            f"> **时间**：{_format_local_datetime(m.get('created_at'))} &nbsp;|&nbsp; "
            f"**时长**：{format_timestamp_ms(int(m.get('duration_sec', 0)) * 1000)} &nbsp;|&nbsp; "
            f"**领域**：{m.get('domain') or '未填写'} &nbsp;|&nbsp; "
            f"**发言**：{len(utts)} 条",
            "",
        ]

        review_md = (m.get("review_markdown") or "").strip()
        if review_md:
            parts.append(review_md)
            return "\n".join(parts).strip() + "\n"

        speakers = {s["id"]: s for s in (snap.get("speakers") or [])}
        offline = self._build_offline_review_markdown(
            m, utts, speakers, snap.get("advisor_cards") or [], snap.get("glossary") or []
        )
        parts.append(offline)
        return "\n".join(parts).strip() + "\n"

    def build_bilingual_transcript_md(
        self, meeting_id: str, *, snap: dict[str, Any] | None = None
    ) -> str:
        """02_完整双语实录.md: Clean editorial bilingual transcript with timestamps, roles & stars."""
        snap = snap or self.repo.get_meeting_snapshot(meeting_id)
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

    def build_meeting_info_and_glossary_md(
        self, meeting_id: str, *, snap: dict[str, Any] | None = None
    ) -> str:
        """03_会议信息与术语表.md: Metadata, background summary, speakers, glossary table & docs index."""
        snap = snap or self.repo.get_meeting_snapshot(meeting_id)
        if not snap:
            raise ValueError("会议不存在")
        m = snap["meeting"]
        speakers = snap["speakers"]
        utts = snap["utterances"]
        glossary = snap["glossary"]
        docs = snap["docs"]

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
            f"| 会议标题 | {_md_cell(m['title'])} |",
            f"| 创建时间 | {_format_local_datetime(m.get('created_at'))} |",
            f"| 录制时长 | {format_timestamp_ms(int(m.get('duration_sec', 0)) * 1000)} |",
            f"| 会议主题 | {_md_cell(m.get('topic') or '未填写')} |",
            f"| 专业领域 | {_md_cell(m.get('domain') or '未填写')} |",
            f"| 会议目标 | {_md_cell(m.get('goal') or '未填写')} |",
            f"| 我方立场 | {_md_cell(m.get('user_stance') or '未填写')} |",
            "",
        ]

        if (m.get("background_summary") or "").strip():
            parts.extend(["## 2. 会议背景摘要", "", m["background_summary"].strip(), ""])

        parts.extend(["## 3. 参会人名录", ""])
        if speakers:
            parts.extend(["| 名称 | 角色 | 发言条数 |", "| :--- | :--- | :---: |"])
            for s in speakers:
                role_zh = ROLE_LABELS.get(s.get("role", "other"), "参会人")
                parts.append(f"| {_md_cell(s['display_name'])} | {role_zh} | {spk_counts.get(s['id'], 0)} |")
            parts.append("")
        else:
            parts.extend(["（暂无参会人记录）", ""])

        parts.extend(["## 4. 本场专有名词与术语表", ""])
        if glossary:
            parts.extend(["| 原词 | 译法 | 备注 |", "| :--- | :--- | :--- |"])
            for g in glossary:
                parts.append(
                    f"| {_md_cell(g.get('source_term'))} | {_md_cell(g.get('target_term'))} | {_md_cell(g.get('note'))} |"
                )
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
        """Compatibility helper returning ZIP bytes."""
        zip_path, zip_name, _fallback = await self.export_archive_zip_file(
            meeting_id, ensure_ai_summary=ensure_ai_summary
        )
        try:
            return zip_path.read_bytes(), zip_name
        finally:
            zip_path.unlink(missing_ok=True)

    async def export_archive_zip_file(
        self, meeting_id: str, *, ensure_ai_summary: bool = True
    ) -> tuple[Path, str, bool]:
        """
        Stream-friendly, low-memory ZIP archive builder off the event loop.
        Returns (tmp_zip_path, zip_filename, review_used_fallback).
        If automatic AI review fails (e.g. network/quota), falls back cleanly to offline report
        so local audio MP3, bilingual transcript & JSON backup are NEVER blocked!
        """
        m = self.repo.get_meeting(meeting_id)
        if not m:
            raise ValueError("会议不存在")

        review_fallback = False
        if ensure_ai_summary:
            async with self._get_review_lock(meeting_id):
                fresh = self.repo.get_meeting(meeting_id) or m
                if not (fresh.get("review_markdown") or "").strip():
                    has_content = bool(
                        self.repo.list_utterances(meeting_id) or self.repo.list_chat_messages(meeting_id)
                    )
                    slot = self.llm_router.get_slot("llm_advisor")
                    if has_content and slot.api_key.strip():
                        try:
                            await self._generate_review_locked(meeting_id)
                        except Exception as exc:
                            logger.warning(
                                "Auto-review during ZIP export failed for %s (%s); falling back to offline summary",
                                meeting_id,
                                exc,
                            )
                            review_fallback = True

        audio_file_res = await asyncio.to_thread(
            export_meeting_audio_to_file, self.repo, meeting_id, prefer_mp3=True
        )
        try:
            snap = await asyncio.to_thread(self.repo.get_meeting_snapshot, meeting_id)
            if not snap:
                raise ValueError("会议不存在")
            zip_path, zip_name = await asyncio.to_thread(
                self._build_archive_zip_file_sync, snap, audio_file_res
            )
            return zip_path, zip_name, review_fallback
        finally:
            if audio_file_res:
                audio_file_res[0].unlink(missing_ok=True)

    def _build_archive_zip_file_sync(
        self, snap: dict[str, Any], audio_file_res: tuple[Path, str, str] | None
    ) -> tuple[Path, str]:
        from app.config import UPLOADS_DIR

        m = snap["meeting"]
        meeting_id = m["id"]
        # Reuse the single consistent snapshot across all 4 exported documents
        summary_md = self.build_summary_report_md(meeting_id, snap=snap)
        transcript_md = self.build_bilingual_transcript_md(meeting_id, snap=snap)
        info_md = self.build_meeting_info_and_glossary_md(meeting_id, snap=snap)
        backup_json = json.dumps(snap, ensure_ascii=False, indent=2)

        safe_title = _safe_filename(m.get("title") or "meeting")
        root_folder = f"{safe_title}_会议档案"
        uploads_root = UPLOADS_DIR.resolve()

        tf = tempfile.NamedTemporaryFile(suffix=".zip", delete=False)
        tmp_zip_path = Path(tf.name)
        tf.close()

        try:
            with zipfile.ZipFile(tmp_zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr(f"{root_folder}/01_完整会议总结报告.md", summary_md.encode("utf-8"))
                zf.writestr(f"{root_folder}/02_完整双语实录.md", transcript_md.encode("utf-8"))
                zf.writestr(f"{root_folder}/03_会议信息与术语表.md", info_md.encode("utf-8"))

                if audio_file_res:
                    audio_path, ext, _mime = audio_file_res
                    zf.write(
                        audio_path,
                        arcname=f"{root_folder}/04_完整会议录音.{ext}",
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
        except Exception:
            tmp_zip_path.unlink(missing_ok=True)
            raise

        return tmp_zip_path, f"{safe_title}_会议档案.zip"

    def export_markdown(self, meeting_id: str) -> str:
        """Combined single-file Markdown export using one consistent snapshot."""
        snap = self.repo.get_meeting_snapshot(meeting_id)
        if not snap:
            raise ValueError("会议不存在")
        return (
            self.build_summary_report_md(meeting_id, snap=snap)
            + "\n---\n\n"
            + self.build_meeting_info_and_glossary_md(meeting_id, snap=snap)
            + "\n---\n\n"
            + self.build_bilingual_transcript_md(meeting_id, snap=snap)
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
            lines.append(f"| {_md_cell(g['source_term'])} | {_md_cell(g.get('target_term', ''))} | {_md_cell(g.get('note', ''))} |")
        return "\n".join(lines)
