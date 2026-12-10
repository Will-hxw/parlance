"""Progressive-disclosure retrieval tools for ultra-long meetings (> 75K chars).

Shared by Omniscient Copilot Chat and On-Demand Advisor so that even in 4–8 hour
marathon meetings, the model can inspect the hierarchical Memory directory first and
then pull verbatim bilingual transcript segments by exact time range or keyword query.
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
                "按录音时间区间调阅会议早期某一段的完整原始双语发言（含原文与意译）。"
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
                "当你不确定某个人名、数字、术语或观点出现在哪个时间段时调用。"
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
]


def parse_mmss_to_ms(ts: str) -> int:
    """Parse 'MM:SS' or 'HH:MM:SS' (or plain seconds) cleanly into milliseconds."""
    clean = (ts or "").strip()
    m = re.match(r"^(?:(\d+):)?(\d{1,3}):(\d{1,2})$", clean)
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
    speakers = {s["id"]: s for s in repo.list_speakers(meeting_id)}

    async def _execute(fn_name: str, args: dict[str, Any]) -> tuple[str, str]:
        if fn_name == "read_transcript_range":
            raw_start = str(args.get("start_mmss") or "00:00")
            raw_end = str(args.get("end_mmss") or raw_start)
            s_ms = max(0, parse_mmss_to_ms(raw_start) - 15_000)
            e_ms = parse_mmss_to_ms(raw_end) + 15_000
            if e_ms < s_ms:
                s_ms, e_ms = e_ms, s_ms
            utts = repo.list_utterances_in_range(meeting_id, s_ms, e_ms)
            if not utts:
                return f"（在 {raw_start}–{raw_end} 区间内未找到发言记录）", f"已检索 {raw_start}–{raw_end}"
            lines: list[str] = []
            acc = 0
            for u in utts:
                sp = speakers.get(u["speaker_id"], {})
                ts = format_timestamp_ms(int(u.get("start_ms", 0)))
                orig = (u.get("corrected_text") or u.get("raw_asr_text") or "").strip()
                trans = (u.get("semantic_translation") or u.get("draft_translation") or "").strip()
                entry = f"[{ts}] {sp.get('display_name', 'Speaker')}: {orig}" + (f"\n  译: {trans}" if trans else "")
                if acc + len(entry) > 14000 and lines:
                    lines.append("...（该区间过长已截断，可缩小起止时间再次调阅）")
                    break
                lines.append(entry)
                acc += len(entry) + 1
            return (
                f"=== 调阅录音原文 [{raw_start} – {raw_end}]（共 {len(utts)} 条） ===\n" + "\n".join(lines),
                f"正在调阅 {raw_start}–{raw_end} 原始发言…",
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
                f"正在检索「{q[:18]}」相关记录…",
            )

        return f"（未知工具：{fn_name}）", ""

    return _execute
