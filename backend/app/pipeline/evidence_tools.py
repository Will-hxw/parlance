"""Progressive-disclosure retrieval tools for ultra-long meetings & large background documents.

Shared by Omniscient Copilot Chat and On-Demand Advisor so that even in 4–8 hour
marathon meetings or 80-page PDF decks, the model can inspect the hierarchical Memory
directory first and then pull verbatim bilingual transcript segments or raw document pages.
"""

from __future__ import annotations

import re
from typing import Any

from app.context.memory import ContextAssembler, format_timestamp_ms
from app.db.repository import MeetingRepository

PROGRESSIVE_TOOLS_SPEC: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "read_transcript_range",
            "description": (
                "按录音时间区间调阅会议某一段的完整原始双语发言（含原文与意译）。"
                "当你需要核实脉络目录中某个早期议题的具体细节、原话、数字或前后矛盾时调用。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "start_mmss": {
                        "type": "string",
                        "description": "起始时间点，格式 MM:SS 或 HH:MM:SS，例如 '04:20' 或 '01:12:00'",
                    },
                    "end_mmss": {
                        "type": "string",
                        "description": "结束时间点，格式 MM:SS 或 HH:MM:SS，例如 '12:30'",
                    },
                },
                "required": ["start_mmss", "end_mmss"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "search_meeting_evidence",
            "description": (
                "在全场历史发言和已上传背景文档中按关键词精准检索相关片段（返回精确时间戳与文档页码）。"
                "当你不确定某个人名、数字、术语或观点出现在哪个时间段或哪一页文档时调用。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "检索关键词（中英文人名、专词、指标名等，用空格分隔）",
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "read_document_section",
            "description": (
                "按文件名（或部分文件名）与分块序号翻阅已上传背景文档的原始逐字正文与页码。"
                "适合核查长 PDF/Word 报告中未在 L1 展示的后续章节、表格或原文细节。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "doc_name": {
                        "type": "string",
                        "description": "文档名或关键词（留空则列出所有已上传文档及其分块总数）",
                    },
                    "start_chunk": {
                        "type": "integer",
                        "description": "起始分块索引（从 0 开始，每次返回连续 4 个分块）",
                    },
                },
                "required": [],
            },
        },
    },
]

_TS_SEARCH_RE = re.compile(r"(?:(\d+):)?(\d{1,3}):(\d{1,2})")


def parse_mmss_to_ms(ts: str) -> int:
    """Parse 'MM:SS' or 'HH:MM:SS' (including inside range strings like '04:20-12:30') cleanly into ms."""
    clean = (ts or "").strip()
    m = _TS_SEARCH_RE.search(clean)
    if m:
        h = int(m.group(1) or 0)
        mins = int(m.group(2))
        secs = int(m.group(3))
        return max(0, (h * 3600 + mins * 60 + secs) * 1000)
    num = re.search(r"\d+", clean)
    if num:
        return max(0, int(num.group(0)) * 1000)
    return 0


def make_progressive_tool_executor(
    repo: MeetingRepository,
    assembler: ContextAssembler,
    meeting_id: str,
):
    """Build an async tool_executor(fn_name, args) -> (result_text, ui_status_hint)."""

    async def _execute(fn_name: str, args: dict[str, Any]) -> tuple[str, str]:
        speakers = {s["id"]: s for s in repo.list_speakers(meeting_id)}

        if fn_name == "read_transcript_range":
            raw_start = str(args.get("start_mmss") or "00:00")
            raw_end = str(args.get("end_mmss") or raw_start)
            # If caller passed a range string like "04:20-12:30" into start_mmss, extract both ends cleanly
            if raw_end == raw_start:
                found_ts = list(_TS_SEARCH_RE.finditer(raw_start))
                if len(found_ts) >= 2:
                    raw_start = found_ts[0].group(0)
                    raw_end = found_ts[1].group(0)
            s_ms = max(0, parse_mmss_to_ms(raw_start) - 15_000)
            e_ms = parse_mmss_to_ms(raw_end) + 15_000
            if e_ms < s_ms:
                s_ms, e_ms = e_ms, s_ms
            utts = repo.list_utterances_in_range(meeting_id, s_ms, e_ms)
            if not utts:
                return f"（在 {raw_start}–{raw_end} 区间内未找到发言记录）", f"已核查 {raw_start}–{raw_end}"
            lines: list[str] = []
            acc = 0
            for u in utts:
                sp = speakers.get(u["speaker_id"], {})
                ts = format_timestamp_ms(int(u.get("start_ms", 0)))
                orig = (u.get("corrected_text") or u.get("raw_asr_text") or "").strip()
                trans = (u.get("semantic_translation") or u.get("draft_translation") or "").strip()
                entry = f"[{ts}] {sp.get('display_name', 'Speaker')}: {orig}" + (f"\n  译: {trans}" if trans else "")
                if acc + len(entry) > 16000 and lines:
                    lines.append("...（该区间过长已截断，可缩小起止时间再次调阅）")
                    break
                lines.append(entry)
                acc += len(entry) + 1
            return (
                f"=== 调阅录音原文 [{raw_start} – {raw_end}]（共 {len(utts)} 条） ===\n" + "\n".join(lines),
                f"已调阅 {raw_start}–{raw_end}（{len(utts)} 条）",
            )

        if fn_name == "search_meeting_evidence":
            q = str(args.get("query") or "").strip()
            if not q:
                return "（未提供检索关键词）", ""
            evidence = assembler.build_l4_recalled_evidence(
                meeting_id, q, utterance_limit=10, chunk_limit=6
            )
            return (
                evidence or f"（未检索到与「{q}」直接匹配的历史发言或文档片段）",
                f"已完成「{q[:16]}」检索",
            )

        if fn_name == "read_document_section":
            doc_name = str(args.get("doc_name") or "").strip()
            try:
                start_chunk = max(0, int(args.get("start_chunk") or 0))
            except Exception:
                start_chunk = 0
            docs = repo.list_docs(meeting_id)
            if not docs:
                return "（本场会议未上传背景文档）", "本场无上传文档"

            target_doc = None
            if doc_name:
                low = doc_name.lower()
                for d in docs:
                    if low in (d.get("filename") or "").lower():
                        target_doc = d
                        break
            if not target_doc and len(docs) == 1:
                target_doc = docs[0]
            if not target_doc:
                listing = "\n".join(
                    f"- 《{d['filename']}》（原文 {len(d.get('raw_text') or '')} 字）"
                    for d in docs
                )
                return f"请指定 doc_name 翻阅具体文档：\n{listing}", "已列出背景文档目录"

            chunks = repo.list_doc_chunks(meeting_id, target_doc["id"], start_index=start_chunk, limit=4)
            if not chunks:
                return (
                    f"（文档《{target_doc['filename']}》从第 {start_chunk} 块起已无更多原文分块）",
                    f"已读至《{target_doc['filename'][:14]}》末尾",
                )
            blocks = [
                f"[块 #{c['chunk_index']} · {c.get('page_label') or '正文'}]\n{c['content']}"
                for c in chunks
            ]
            return (
                f"=== 文档原文：《{target_doc['filename']}》（块 {start_chunk}–{start_chunk + len(chunks) - 1}） ===\n"
                + "\n\n".join(blocks),
                f"已翻阅《{target_doc['filename'][:14]}》第 {start_chunk}–{start_chunk + len(chunks) - 1} 块",
            )

        return f"（未知工具：{fn_name}）", ""

    return _execute
