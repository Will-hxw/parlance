"""Data access repository for meetings, speakers, utterances, context hub, advisor, and FTS5 recall."""

from __future__ import annotations

import json
import re
import uuid
from datetime import datetime, timezone
from typing import Any

from app.db.database import Database

SPEAKER_COLOR_PALETTE = [
    "terracotta",  # warm clay
    "slate",       # muted slate blue
    "sage",        # soft sage green
    "ochre",       # muted ochre
    "plum",        # muted dusty plum
    "teal",        # muted pine teal
]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _new_id() -> str:
    return uuid.uuid4().hex


_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")
_ASCII_TOKEN_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_\-\.]*")
_ZH_SPLIT_RE = re.compile(
    r"(?:是什么|为什么|怎么样|有没有|能不能|是不是|以及|或者|关于|针对|如何|怎么|哪些|什么|一下|这个|那个|我们|他们|你们|刚才|刚才说|提到|说的|时候|的话|因为|所以|但是|而且|如果|就是|还是|已经|目前|现在|里面|其中|一个|问题|情况|内容|部分|方面|的|了|吗|呢|吧|啊|呀|在|和|与|把|被|给|对|从|向|到|就|都|也|很|最|更|再|又|才|却)"
)


def _extract_search_tokens(query: str) -> list[str]:
    """Extract meaningful English words and Chinese sub-phrases/n-grams from freeform query."""
    if not query:
        return []
    stop_words = {
        "the", "and", "for", "that", "this", "with", "from", "have", "what",
        "about", "does", "just", "said", "are", "was", "were", "how", "why",
        "刚才", "那个", "这个", "我们", "他们", "一下", "什么", "怎么",
        "是不是", "帮我", "请问", "可以", "有没有", "哪里", "哪些", "具体",
    }
    candidates: list[tuple[int, str]] = []

    # 1. Extract ASCII/technical terms (e.g. "LoRA", "INT4", "128K", "KV", "batch")
    for m in _ASCII_TOKEN_RE.finditer(query):
        tok = m.group(0).strip(".-_")
        if len(tok) >= 2 and tok.lower() not in stop_words:
            candidates.append((30 + min(len(tok), 12), tok))

    # 2. Extract CJK phrases: split by common function/question words + sliding 2-4 char stems
    for m in _CJK_RUN_RE.finditer(query):
        run = m.group(0)
        sub_segs = [s.strip() for s in _ZH_SPLIT_RE.split(run) if len(s.strip()) >= 2]
        if not sub_segs and len(run) >= 2:
            sub_segs = [run]
        for seg in sub_segs:
            if seg in stop_words:
                continue
            if len(seg) <= 5:
                candidates.append((25 + len(seg), seg))
            else:
                # For long unsegmented Chinese compounds, add 3-gram and 2-gram windows so FTS5/LIKE hit reliably
                candidates.append((22, seg[:6]))
                for n in (3, 2):
                    for i in range(0, len(seg) - n + 1, 1 if n == 3 else 2):
                        sub = seg[i : i + n]
                        if sub not in stop_words:
                            candidates.append((15 + n, sub))

    seen: set[str] = set()
    uniq: list[str] = []
    for _score, tok in sorted(candidates, key=lambda x: (-x[0], -len(x[1]))):
        k = tok.lower()
        if k not in seen:
            seen.add(k)
            uniq.append(tok)
        if len(uniq) >= 12:
            break
    return uniq


class MeetingRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ───────────────────────── Meetings ─────────────────────────

    def create_meeting(
        self,
        title: str = "",
        topic: str = "",
        domain: str = "",
        goal: str = "",
        user_stance: str = "",
        audio_mode: str = "dual",
        echo_guard_enabled: bool = False,
    ) -> dict[str, Any]:
        now = _utc_now()
        mid = _new_id()
        if not title:
            local_stamp = datetime.now().strftime("%m-%d %H:%M")
            title = f"双语会议 {local_stamp}"
        self.db.execute(
            """
            INSERT INTO meetings (
                id, title, topic, domain, goal, user_stance, background_summary,
                status, audio_mode, echo_guard_enabled, duration_sec, estimated_cost_usd,
                review_markdown, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, '', 'idle', ?, ?, 0, 0.0, '', ?, ?)
            """,
            (
                mid, title, topic, domain, goal, user_stance,
                audio_mode, 1 if echo_guard_enabled else 0, now, now,
            ),
        )
        return self.get_meeting(mid)  # type: ignore[return-value]

    def list_meetings(self) -> list[dict[str, Any]]:
        rows = self.db.query_all(
            """
            SELECT m.*,
                   (SELECT COUNT(*) FROM utterances u WHERE u.meeting_id = m.id) AS utterance_count,
                   (SELECT COUNT(*) FROM speakers s WHERE s.meeting_id = m.id) AS speaker_count
            FROM meetings m
            ORDER BY m.created_at DESC
            """
        )
        for r in rows:
            r["echo_guard_enabled"] = bool(r.get("echo_guard_enabled", 0))
        return rows

    def get_meeting(self, meeting_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM meetings WHERE id = ?", (meeting_id,))
        if not row:
            return None
        row["echo_guard_enabled"] = bool(row.get("echo_guard_enabled", 0))
        return row

    def update_meeting(self, meeting_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "title", "topic", "domain", "goal", "user_stance", "background_summary",
            "status", "audio_mode", "echo_guard_enabled", "started_at", "ended_at",
            "recording_epoch_ms", "duration_sec", "estimated_cost_usd", "review_markdown",
        }
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not updates:
            return self.get_meeting(meeting_id)
        if "echo_guard_enabled" in updates:
            updates["echo_guard_enabled"] = 1 if updates["echo_guard_enabled"] else 0
        updates["updated_at"] = _utc_now()
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        params = tuple(updates.values()) + (meeting_id,)
        self.db.execute(f"UPDATE meetings SET {set_clause} WHERE id = ?", params)
        return self.get_meeting(meeting_id)

    def add_meeting_cost(self, meeting_id: str, delta_usd: float) -> float:
        if delta_usd <= 0:
            m = self.get_meeting(meeting_id)
            return float(m["estimated_cost_usd"]) if m else 0.0
        now = _utc_now()
        self.db.execute(
            """
            UPDATE meetings
            SET estimated_cost_usd = estimated_cost_usd + ?, updated_at = ?
            WHERE id = ?
            """,
            (delta_usd, now, meeting_id),
        )
        m = self.get_meeting(meeting_id)
        return float(m["estimated_cost_usd"]) if m else 0.0

    def delete_meeting(self, meeting_id: str) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM utterances_fts WHERE meeting_id = ?", (meeting_id,))
            conn.execute("DELETE FROM context_chunks_fts WHERE meeting_id = ?", (meeting_id,))
            conn.execute("DELETE FROM meetings WHERE id = ?", (meeting_id,))

    def recover_orphaned_recordings(self) -> int:
        """Reset stale 'recording' meetings and stuck utterance states on backend startup."""
        now = _utc_now()
        rows = self.db.query_all("SELECT id FROM meetings WHERE status = 'recording'")
        with self.db.transaction() as conn:
            if rows:
                conn.execute(
                    "UPDATE meetings SET status = 'paused', updated_at = ? WHERE status = 'recording'",
                    (now,),
                )
            # Recover utterances stuck in 'relistening' when backend exited unexpectedly
            conn.execute(
                """
                UPDATE utterances
                SET status = CASE WHEN TRIM(COALESCE(semantic_translation, '')) != '' THEN 'refined' ELSE 'failed' END,
                    error_message = CASE WHEN TRIM(COALESCE(semantic_translation, '')) != '' THEN '' ELSE '上次原声重听因服务重启中断，可重新点击重听' END,
                    updated_at = ?
                WHERE status = 'relistening'
                """,
                (now,),
            )
            # Reset in-flight 'refining' back to 'queued' so RefinementQueue resumes them on startup
            conn.execute(
                """
                UPDATE utterances
                SET status = 'queued', updated_at = ?
                WHERE status = 'refining'
                """,
                (now,),
            )
        return len(rows)

    def list_queued_utterances(self, limit: int = 200) -> list[dict[str, Any]]:
        """List utterances waiting for refinement (newest meetings first, chronological within meeting)."""
        rows = self.db.query_all(
            """
            SELECT u.*
            FROM utterances u
            JOIN meetings m ON m.id = u.meeting_id
            WHERE u.status = 'queued'
            ORDER BY m.updated_at DESC, u.seq_no ASC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        )
        return [self._hydrate_utterance(r) for r in rows]  # type: ignore[misc]

    def get_meeting_snapshot(self, meeting_id: str) -> dict[str, Any] | None:
        meeting = self.get_meeting(meeting_id)
        if not meeting:
            return None
        return {
            "meeting": meeting,
            "speakers": self.list_speakers(meeting_id),
            "utterances": self.list_utterances(meeting_id),
            "docs": self.list_docs(meeting_id),
            "glossary": self.list_glossary(meeting_id),
            "advisor_cards": self.list_advisor_cards(meeting_id),
            "latest_digest": self.get_latest_digest(meeting_id),
            "chat_messages": self.list_chat_messages(meeting_id),
        }

    # ───────────────────────── Speakers ─────────────────────────

    def get_or_create_speaker(
        self,
        meeting_id: str,
        channel: str,
        raw_label: str,
        default_name: str | None = None,
        default_role: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        with self.db.transaction() as conn:
            row = conn.execute(
                """
                SELECT * FROM speakers
                WHERE meeting_id = ? AND channel = ? AND raw_label = ?
                """,
                (meeting_id, channel, raw_label),
            ).fetchone()
            if row:
                return dict(row), False

            count_row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM speakers WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()
            idx = int(count_row["cnt"]) if count_row else 0
            if channel == "mic" and raw_label == "mic_local":
                name = default_name or "我"
                role = default_role or "self"
                color = "terracotta"
            else:
                existing_names = {
                    str(r["display_name"])
                    for r in conn.execute(
                        "SELECT display_name FROM speakers WHERE meeting_id = ?",
                        (meeting_id,),
                    ).fetchall()
                }
                candidate = default_name or f"Speaker {raw_label}"
                if candidate in existing_names:
                    n = 1
                    while f"Speaker {n}" in existing_names:
                        n += 1
                    candidate = f"Speaker {n}"
                name = candidate
                role = default_role or ("expert" if channel == "system" else "other")
                color = SPEAKER_COLOR_PALETTE[(idx + 1) % len(SPEAKER_COLOR_PALETTE)]

            sid = _new_id()
            now = _utc_now()
            conn.execute(
                """
                INSERT INTO speakers (id, meeting_id, channel, raw_label, display_name, role, color_token, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (sid, meeting_id, channel, raw_label, name, role, color, now),
            )
            created = conn.execute("SELECT * FROM speakers WHERE id = ?", (sid,)).fetchone()
            return dict(created), True  # type: ignore[arg-type]

    def list_speakers(self, meeting_id: str) -> list[dict[str, Any]]:
        return self.db.query_all(
            "SELECT * FROM speakers WHERE meeting_id = ? ORDER BY created_at ASC",
            (meeting_id,),
        )

    def get_speaker(self, speaker_id: str) -> dict[str, Any] | None:
        return self.db.query_one("SELECT * FROM speakers WHERE id = ?", (speaker_id,))

    def update_speaker(
        self,
        speaker_id: str,
        display_name: str | None = None,
        role: str | None = None,
        color_token: str | None = None,
    ) -> dict[str, Any] | None:
        updates: dict[str, Any] = {}
        if display_name is not None and display_name.strip():
            updates["display_name"] = display_name.strip()
        if role is not None and role in ("expert", "self", "team", "other"):
            updates["role"] = role
        if color_token is not None:
            updates["color_token"] = color_token
        if not updates:
            return self.get_speaker(speaker_id)
        clause = ", ".join(f"{k} = ?" for k in updates)
        self.db.execute(
            f"UPDATE speakers SET {clause} WHERE id = ?",
            tuple(updates.values()) + (speaker_id,),
        )
        return self.get_speaker(speaker_id)

    def merge_speaker(self, source_speaker_id: str, target_speaker_id: str) -> dict[str, Any] | None:
        """Merge all utterances from source_speaker_id into target_speaker_id and remove duplicate speaker."""
        if source_speaker_id == target_speaker_id:
            return self.get_speaker(target_speaker_id)
        src = self.get_speaker(source_speaker_id)
        tgt = self.get_speaker(target_speaker_id)
        if not src or not tgt or src["meeting_id"] != tgt["meeting_id"]:
            return None
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE utterances SET speaker_id = ?, updated_at = ? WHERE speaker_id = ?",
                (target_speaker_id, _utc_now(), source_speaker_id),
            )
            conn.execute("DELETE FROM speakers WHERE id = ?", (source_speaker_id,))
        return self.get_speaker(target_speaker_id)

    # ───────────────────────── Utterances ─────────────────────────

    def _next_seq_no(self, meeting_id: str) -> int:
        row = self.db.query_one(
            "SELECT COALESCE(MAX(seq_no), 0) AS max_seq FROM utterances WHERE meeting_id = ?",
            (meeting_id,),
        )
        return int(row["max_seq"]) + 1 if row else 1

    def _hydrate_utterance(self, row: dict[str, Any] | None) -> dict[str, Any] | None:
        if not row:
            return None
        row["has_correction"] = bool(row.get("has_correction", 0))
        row["audio_verified"] = bool(row.get("audio_verified", 0))
        row["is_starred"] = bool(row.get("is_starred", 0))
        row["user_edited"] = bool(row.get("user_edited", 0))
        return row

    def create_utterance(
        self,
        meeting_id: str,
        speaker_id: str,
        channel: str,
        start_ms: int,
        end_ms: int,
        raw_asr_text: str,
        language: str = "en",
        draft_translation: str = "",
        status: str = "queued",
    ) -> dict[str, Any]:
        uid = _new_id()
        now = _utc_now()
        with self.db.transaction() as conn:
            cur = conn.execute(
                "SELECT COALESCE(MAX(seq_no), 0) AS max_seq FROM utterances WHERE meeting_id = ?",
                (meeting_id,),
            )
            seq_no = int(cur.fetchone()["max_seq"]) + 1
            conn.execute(
                """
                INSERT INTO utterances (
                    id, meeting_id, seq_no, speaker_id, channel, start_ms, end_ms,
                    language, raw_asr_text, corrected_text, has_correction, correction_reason,
                    audio_verified, audio_note, draft_translation, semantic_translation,
                    status, error_message, is_starred, user_edited, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, '', 0, '', ?, '', ?, '', 0, 0, ?, ?)
                """,
                (
                    uid, meeting_id, seq_no, speaker_id, channel, start_ms, end_ms,
                    language, raw_asr_text, raw_asr_text, draft_translation, status, now, now,
                ),
            )
            conn.execute(
                """
                INSERT INTO utterances_fts (utterance_id, meeting_id, corrected_text, semantic_translation)
                VALUES (?, ?, ?, ?)
                """,
                (uid, meeting_id, raw_asr_text, draft_translation),
            )
        return self.get_utterance(uid)  # type: ignore[return-value]

    def get_utterance(self, utterance_id: str) -> dict[str, Any] | None:
        row = self.db.query_one("SELECT * FROM utterances WHERE id = ?", (utterance_id,))
        return self._hydrate_utterance(row)

    def list_utterances(
        self,
        meeting_id: str,
        speaker_id: str | None = None,
        starred_only: bool = False,
        query: str | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        clauses = ["meeting_id = ?"]
        params: list[Any] = [meeting_id]
        if speaker_id:
            clauses.append("speaker_id = ?")
            params.append(speaker_id)
        if starred_only:
            clauses.append("is_starred = 1")
        if query and query.strip():
            like_q = f"%{query.strip()}%"
            clauses.append(
                "(corrected_text LIKE ? OR raw_asr_text LIKE ? OR semantic_translation LIKE ?)"
            )
            params.extend([like_q, like_q, like_q])
        sql = f"SELECT * FROM utterances WHERE {' AND '.join(clauses)} ORDER BY seq_no ASC"
        if limit:
            sql += f" LIMIT {int(limit)}"
        rows = self.db.query_all(sql, tuple(params))
        return [self._hydrate_utterance(r) for r in rows]  # type: ignore[misc]

    def list_recent_utterances(self, meeting_id: str, limit: int = 20) -> list[dict[str, Any]]:
        rows = self.db.query_all(
            """
            SELECT * FROM (
                SELECT * FROM utterances WHERE meeting_id = ? ORDER BY seq_no DESC LIMIT ?
            ) ORDER BY seq_no ASC
            """,
            (meeting_id, limit),
        )
        return [self._hydrate_utterance(r) for r in rows]  # type: ignore[misc]

    def list_utterances_before_seq(
        self, meeting_id: str, before_seq_no: int, limit: int = 20
    ) -> list[dict[str, Any]]:
        """Strict causal history: only utterances with seq_no < before_seq_no."""
        rows = self.db.query_all(
            """
            SELECT * FROM (
                SELECT * FROM utterances
                WHERE meeting_id = ? AND seq_no < ?
                ORDER BY seq_no DESC LIMIT ?
            ) ORDER BY seq_no ASC
            """,
            (meeting_id, int(before_seq_no), max(1, int(limit))),
        )
        return [self._hydrate_utterance(r) for r in rows]  # type: ignore[misc]

    def list_neighbor_utterances(
        self, meeting_id: str, seq_no: int, window: int = 3
    ) -> list[dict[str, Any]]:
        rows = self.db.query_all(
            """
            SELECT * FROM utterances
            WHERE meeting_id = ? AND seq_no BETWEEN ? AND ?
            ORDER BY seq_no ASC
            """,
            (meeting_id, max(1, seq_no - window), seq_no + window),
        )
        return [self._hydrate_utterance(r) for r in rows]  # type: ignore[misc]

    def list_utterances_in_range(
        self, meeting_id: str, start_ms: int, end_ms: int
    ) -> list[dict[str, Any]]:
        """Fetch all utterances overlapping [start_ms, end_ms] in chronological order."""
        rows = self.db.query_all(
            """
            SELECT * FROM utterances
            WHERE meeting_id = ? AND end_ms >= ? AND start_ms <= ?
            ORDER BY seq_no ASC
            """,
            (meeting_id, max(0, int(start_ms)), max(0, int(end_ms))),
        )
        return [self._hydrate_utterance(r) for r in rows]  # type: ignore[misc]

    def update_utterance(self, utterance_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {
            "speaker_id", "language", "corrected_text", "has_correction",
            "correction_reason", "audio_verified", "audio_note",
            "draft_translation", "semantic_translation", "status",
            "error_message", "is_starred", "user_edited",
        }
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not updates:
            return self.get_utterance(utterance_id)
        for flag in ("has_correction", "audio_verified", "is_starred", "user_edited"):
            if flag in updates:
                updates[flag] = 1 if updates[flag] else 0
        updates["updated_at"] = _utc_now()
        clause = ", ".join(f"{k} = ?" for k in updates)

        with self.db.transaction() as conn:
            conn.execute(
                f"UPDATE utterances SET {clause} WHERE id = ?",
                tuple(updates.values()) + (utterance_id,),
            )
            if "corrected_text" in updates or "semantic_translation" in updates:
                cur = conn.execute(
                    "SELECT meeting_id, corrected_text, semantic_translation FROM utterances WHERE id = ?",
                    (utterance_id,),
                )
                row = cur.fetchone()
                if row:
                    conn.execute(
                        "DELETE FROM utterances_fts WHERE utterance_id = ?",
                        (utterance_id,),
                    )
                    conn.execute(
                        """
                        INSERT INTO utterances_fts (utterance_id, meeting_id, corrected_text, semantic_translation)
                        VALUES (?, ?, ?, ?)
                        """,
                        (
                            utterance_id,
                            row["meeting_id"],
                            row["corrected_text"],
                            row["semantic_translation"],
                        ),
                    )
        return self.get_utterance(utterance_id)

    def search_utterances_fts(
        self, meeting_id: str, query: str, limit: int = 6
    ) -> list[dict[str, Any]]:
        tokens = _extract_search_tokens(query)
        if not tokens:
            return []
        found_ids: list[str] = []
        # Try FTS5 trigram for tokens >= 3 chars
        long_tokens = [t for t in tokens if len(t) >= 3]
        if long_tokens:
            fts_expr = " OR ".join(f'"{t.replace(chr(34), "")}"' for t in long_tokens[:5])
            try:
                rows = self.db.query_all(
                    """
                    SELECT utterance_id FROM utterances_fts
                    WHERE meeting_id = ? AND utterances_fts MATCH ?
                    ORDER BY rank LIMIT ?
                    """,
                    (meeting_id, fts_expr, limit),
                )
                found_ids = [r["utterance_id"] for r in rows]
            except Exception:
                found_ids = []

        # Fallback LIKE search for short Chinese/English terms (e.g. "AI", "LoRA", "算力")
        if len(found_ids) < limit:
            remaining = limit - len(found_ids)
            like_clauses = []
            like_params: list[Any] = [meeting_id]
            for t in tokens[:4]:
                like_clauses.append(
                    "(corrected_text LIKE ? OR semantic_translation LIKE ?)"
                )
                like_params.extend([f"%{t}%", f"%{t}%"])
            if like_clauses:
                sql = f"""
                    SELECT id FROM utterances
                    WHERE meeting_id = ? AND ({' OR '.join(like_clauses)})
                    ORDER BY seq_no DESC LIMIT ?
                """
                like_params.append(remaining + len(found_ids))
                for r in self.db.query_all(sql, tuple(like_params)):
                    if r["id"] not in found_ids:
                        found_ids.append(r["id"])
                    if len(found_ids) >= limit:
                        break

        if not found_ids:
            return []
        placeholders = ",".join("?" for _ in found_ids)
        rows = self.db.query_all(
            f"SELECT * FROM utterances WHERE id IN ({placeholders}) ORDER BY seq_no ASC",
            tuple(found_ids),
        )
        return [self._hydrate_utterance(r) for r in rows]  # type: ignore[misc]

    # ───────────────────────── Audio Segments ─────────────────────────

    def create_audio_segment(
        self,
        meeting_id: str,
        channel: str,
        file_path: str,
        segment_index: int,
        timeline_start_ms: int,
    ) -> dict[str, Any]:
        sid = _new_id()
        now = _utc_now()
        self.db.execute(
            """
            INSERT INTO audio_segments (id, meeting_id, channel, file_path, segment_index, timeline_start_ms, duration_ms, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 0, ?)
            """,
            (sid, meeting_id, channel, file_path, segment_index, timeline_start_ms, now),
        )
        return self.db.query_one("SELECT * FROM audio_segments WHERE id = ?", (sid,))  # type: ignore[return-value]

    def update_audio_segment_duration(self, segment_id: str, duration_ms: int) -> None:
        self.db.execute(
            "UPDATE audio_segments SET duration_ms = ? WHERE id = ?",
            (duration_ms, segment_id),
        )

    def delete_audio_segment(self, segment_id: str) -> None:
        self.db.execute("DELETE FROM audio_segments WHERE id = ?", (segment_id,))

    def list_audio_segments(self, meeting_id: str, channel: str | None = None) -> list[dict[str, Any]]:
        if channel:
            return self.db.query_all(
                """
                SELECT * FROM audio_segments
                WHERE meeting_id = ? AND channel = ?
                ORDER BY segment_index ASC
                """,
                (meeting_id, channel),
            )
        return self.db.query_all(
            "SELECT * FROM audio_segments WHERE meeting_id = ? ORDER BY segment_index ASC",
            (meeting_id,),
        )

    # ───────────────────────── Context Docs & Chunks ─────────────────────────

    def create_context_doc(
        self,
        meeting_id: str,
        filename: str,
        doc_type: str,
        file_path: str,
        file_size_bytes: int,
        thumb_path: str = "",
        raw_text: str = "",
        ai_summary: str = "",
        parse_status: str = "ready",
        error_message: str = "",
    ) -> dict[str, Any]:
        did = _new_id()
        now = _utc_now()
        self.db.execute(
            """
            INSERT INTO context_docs (
                id, meeting_id, filename, doc_type, file_path, thumb_path,
                file_size_bytes, raw_text, ai_summary, parse_status, error_message, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                did, meeting_id, filename, doc_type, file_path, thumb_path,
                file_size_bytes, raw_text, ai_summary, parse_status, error_message, now,
            ),
        )
        return self.get_doc(did)  # type: ignore[return-value]

    def get_doc(self, doc_id: str) -> dict[str, Any] | None:
        return self.db.query_one("SELECT * FROM context_docs WHERE id = ?", (doc_id,))

    def list_docs(self, meeting_id: str) -> list[dict[str, Any]]:
        return self.db.query_all(
            "SELECT * FROM context_docs WHERE meeting_id = ? ORDER BY created_at ASC",
            (meeting_id,),
        )

    def update_doc(self, doc_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {"raw_text", "ai_summary", "parse_status", "error_message"}
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not updates:
            return self.get_doc(doc_id)
        clause = ", ".join(f"{k} = ?" for k in updates)
        self.db.execute(
            f"UPDATE context_docs SET {clause} WHERE id = ?",
            tuple(updates.values()) + (doc_id,),
        )
        return self.get_doc(doc_id)

    def delete_doc(self, doc_id: str) -> None:
        with self.db.transaction() as conn:
            rows = conn.execute(
                "SELECT id FROM context_chunks WHERE doc_id = ?", (doc_id,)
            ).fetchall()
            for r in rows:
                conn.execute("DELETE FROM context_chunks_fts WHERE chunk_id = ?", (r["id"],))
            conn.execute("DELETE FROM context_docs WHERE id = ?", (doc_id,))

    def replace_doc_chunks(
        self, meeting_id: str, doc_id: str, chunks: list[tuple[str, str]]
    ) -> int:
        """Store (page_label, content) chunks and index them in FTS5."""
        with self.db.transaction() as conn:
            old = conn.execute(
                "SELECT id FROM context_chunks WHERE doc_id = ?", (doc_id,)
            ).fetchall()
            for r in old:
                conn.execute("DELETE FROM context_chunks_fts WHERE chunk_id = ?", (r["id"],))
            conn.execute("DELETE FROM context_chunks WHERE doc_id = ?", (doc_id,))

            for idx, (page_label, content) in enumerate(chunks):
                cid = _new_id()
                conn.execute(
                    """
                    INSERT INTO context_chunks (id, meeting_id, doc_id, chunk_index, page_label, content)
                    VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (cid, meeting_id, doc_id, idx, page_label, content),
                )
                conn.execute(
                    """
                    INSERT INTO context_chunks_fts (chunk_id, meeting_id, page_label, content)
                    VALUES (?, ?, ?, ?)
                    """,
                    (cid, meeting_id, page_label, content),
                )
        return len(chunks)

    def list_doc_chunks(
        self,
        meeting_id: str,
        doc_id: str | None = None,
        start_index: int = 0,
        limit: int = 4,
    ) -> list[dict[str, Any]]:
        if doc_id:
            return self.db.query_all(
                """
                SELECT c.*, d.filename
                FROM context_chunks c
                JOIN context_docs d ON d.id = c.doc_id
                WHERE c.meeting_id = ? AND c.doc_id = ? AND c.chunk_index >= ?
                ORDER BY c.chunk_index ASC
                LIMIT ?
                """,
                (meeting_id, doc_id, max(0, int(start_index)), max(1, int(limit))),
            )
        return self.db.query_all(
            """
            SELECT c.*, d.filename
            FROM context_chunks c
            JOIN context_docs d ON d.id = c.doc_id
            WHERE c.meeting_id = ? AND c.chunk_index >= ?
            ORDER BY d.created_at ASC, c.chunk_index ASC
            LIMIT ?
            """,
            (meeting_id, max(0, int(start_index)), max(1, int(limit))),
        )

    def search_chunks_fts(
        self, meeting_id: str, query: str, limit: int = 4
    ) -> list[dict[str, Any]]:
        tokens = _extract_search_tokens(query)
        if not tokens:
            return []
        found_ids: list[str] = []
        long_tokens = [t for t in tokens if len(t) >= 3]
        if long_tokens:
            fts_expr = " OR ".join(f'"{t.replace(chr(34), "")}"' for t in long_tokens[:5])
            try:
                rows = self.db.query_all(
                    """
                    SELECT chunk_id FROM context_chunks_fts
                    WHERE meeting_id = ? AND context_chunks_fts MATCH ?
                    ORDER BY rank LIMIT ?
                    """,
                    (meeting_id, fts_expr, limit),
                )
                found_ids = [r["chunk_id"] for r in rows]
            except Exception:
                found_ids = []

        if len(found_ids) < limit:
            remaining = limit - len(found_ids)
            like_clauses = []
            like_params: list[Any] = [meeting_id]
            for t in tokens[:4]:
                like_clauses.append("(c.content LIKE ? OR c.page_label LIKE ?)")
                like_params.extend([f"%{t}%", f"%{t}%"])
            if like_clauses:
                sql = f"""
                    SELECT c.id FROM context_chunks c
                    WHERE c.meeting_id = ? AND ({' OR '.join(like_clauses)})
                    ORDER BY c.chunk_index ASC LIMIT ?
                """
                like_params.append(remaining + len(found_ids))
                for r in self.db.query_all(sql, tuple(like_params)):
                    if r["id"] not in found_ids:
                        found_ids.append(r["id"])
                    if len(found_ids) >= limit:
                        break

        if not found_ids:
            return []
        placeholders = ",".join("?" for _ in found_ids)
        return self.db.query_all(
            f"""
            SELECT c.*, d.filename
            FROM context_chunks c
            JOIN context_docs d ON d.id = c.doc_id
            WHERE c.id IN ({placeholders})
            ORDER BY c.chunk_index ASC
            """,
            tuple(found_ids),
        )

    # ───────────────────────── Glossary ─────────────────────────

    def get_max_audio_end_ms(self, meeting_id: str) -> int:
        from pathlib import Path
        from app.audio.wav_utils import parse_wav_data_span

        max_end = 0
        for seg in self.list_audio_segments(meeting_id):
            start_ms = int(seg.get("timeline_start_ms") or 0)
            dur_ms = int(seg.get("duration_ms") or 0)
            fp = Path(seg.get("file_path") or "")
            if fp.is_file():
                _off, data_bytes = parse_wav_data_span(fp)
                if data_bytes > 0:
                    dur_ms = max(dur_ms, data_bytes // 32)
            end_ms = start_ms + dur_ms
            if end_ms > max_end:
                max_end = end_ms
        return max_end

    def list_glossary(self, meeting_id: str, enabled_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM glossary_terms WHERE meeting_id = ?"
        if enabled_only:
            sql += " AND enabled = 1"
        sql += " ORDER BY created_at ASC"
        rows = self.db.query_all(sql, (meeting_id,))
        for r in rows:
            r["enabled"] = bool(r.get("enabled", 1))
        return rows

    def add_glossary_term(
        self,
        meeting_id: str,
        source_term: str,
        target_term: str = "",
        note: str = "",
        source: str = "manual",
        enabled: bool = True,
    ) -> dict[str, Any]:
        clean_src = source_term.strip()
        with self.db.transaction() as conn:
            existing = conn.execute(
                """
                SELECT * FROM glossary_terms
                WHERE meeting_id = ? AND LOWER(source_term) = LOWER(?)
                """,
                (meeting_id, clean_src),
            ).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE glossary_terms
                    SET target_term = ?, note = ?, enabled = ?
                    WHERE id = ?
                    """,
                    (
                        target_term.strip() or existing["target_term"],
                        note.strip() or existing["note"],
                        1 if enabled else 0,
                        existing["id"],
                    ),
                )
                row = dict(
                    conn.execute("SELECT * FROM glossary_terms WHERE id = ?", (existing["id"],)).fetchone()
                )
                row["enabled"] = bool(row["enabled"])
                return row

            gid = _new_id()
            now = _utc_now()
            conn.execute(
                """
                INSERT INTO glossary_terms (id, meeting_id, source_term, target_term, note, source, enabled, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (gid, meeting_id, clean_src, target_term.strip(), note.strip(), source, 1 if enabled else 0, now),
            )
            row = dict(conn.execute("SELECT * FROM glossary_terms WHERE id = ?", (gid,)).fetchone())
            row["enabled"] = bool(row["enabled"])
            return row

    def update_glossary_term(self, term_id: str, **fields: Any) -> dict[str, Any] | None:
        allowed = {"source_term", "target_term", "note", "enabled"}
        updates = {k: v for k, v in fields.items() if k in allowed and v is not None}
        if not updates:
            row = self.db.query_one("SELECT * FROM glossary_terms WHERE id = ?", (term_id,))
            if row:
                row["enabled"] = bool(row["enabled"])
            return row
        if "enabled" in updates:
            updates["enabled"] = 1 if updates["enabled"] else 0
        clause = ", ".join(f"{k} = ?" for k in updates)
        self.db.execute(
            f"UPDATE glossary_terms SET {clause} WHERE id = ?",
            tuple(updates.values()) + (term_id,),
        )
        row = self.db.query_one("SELECT * FROM glossary_terms WHERE id = ?", (term_id,))
        if row:
            row["enabled"] = bool(row["enabled"])
        return row

    def delete_glossary_term(self, term_id: str) -> None:
        self.db.execute("DELETE FROM glossary_terms WHERE id = ?", (term_id,))

    # ───────────────────────── Advisor Cards & Live Digest ─────────────────────────

    def _compute_utterance_range(self, src_ids: list[str]) -> tuple[int | None, int | None, int]:
        clean_ids = [str(x) for x in src_ids if x]
        if not clean_ids:
            return None, None, 0
        placeholders = ",".join("?" for _ in clean_ids)
        stats = self.db.query_one(
            f"""
            SELECT MIN(start_ms) AS min_s, MAX(end_ms) AS max_e, MAX(seq_no) AS max_seq
            FROM utterances
            WHERE id IN ({placeholders})
            """,
            tuple(clean_ids),
        )
        if stats and stats.get("min_s") is not None:
            r_start = int(stats["min_s"])
            r_end = int(stats["max_e"]) if stats.get("max_e") is not None else r_start
            return r_start, r_end, int(stats.get("max_seq") or 0)
        return None, None, 0

    def _hydrate_advisor_card(self, row: dict[str, Any] | None) -> dict[str, Any] | None:
        if not row:
            return None
        try:
            row["source_utterance_ids"] = json.loads(row.get("source_utterance_ids") or "[]")
        except Exception:
            row["source_utterance_ids"] = []
        try:
            row["questions"] = json.loads(row.pop("questions_json", "[]") or "[]")
        except Exception:
            row["questions"] = []
        # Use persisted range columns to avoid N+1 SQL queries; lazily backfill legacy rows once
        if row.get("range_start_ms") is None and row["source_utterance_ids"]:
            r_start, r_end, last_seq = self._compute_utterance_range(row["source_utterance_ids"])
            row["range_start_ms"] = r_start
            row["range_end_ms"] = r_end
            row["last_utterance_seq"] = last_seq
            if r_start is not None:
                try:
                    self.db.execute(
                        """
                        UPDATE advisor_cards
                        SET range_start_ms = ?, range_end_ms = ?, last_utterance_seq = ?
                        WHERE id = ?
                        """,
                        (r_start, r_end, last_seq, row["id"]),
                    )
                except Exception:
                    pass
        else:
            row["last_utterance_seq"] = int(row.get("last_utterance_seq") or 0)
        raw_payload = row.pop("payload_json", "") or ""
        try:
            extra = json.loads(raw_payload) if raw_payload else {}
        except Exception:
            extra = {}
        if isinstance(extra, dict):
            row["sections"] = extra.get("sections") or []
            row["gaps_and_advice"] = extra.get("gaps_and_advice") or []
            row["is_v2"] = bool(extra.get("is_v2", False))
        else:
            row["sections"] = []
            row["gaps_and_advice"] = []
            row["is_v2"] = False
        return row

    def create_advisor_card(
        self,
        meeting_id: str,
        trigger_type: str,
        source_utterance_ids: list[str],
        topic_tag: str,
        insight_zh: str,
        questions: list[dict[str, Any]],
        perspective_zh: str = "",
        sections: list[dict[str, Any]] | None = None,
        gaps_and_advice: list[str] | None = None,
        is_v2: bool = False,
    ) -> dict[str, Any]:
        cid = _new_id()
        now = _utc_now()
        r_start, r_end, last_seq = self._compute_utterance_range(source_utterance_ids)
        payload_obj: dict[str, Any] = {}
        if is_v2 or sections is not None or gaps_and_advice is not None:
            payload_obj = {
                "is_v2": True,
                "sections": sections or [],
                "gaps_and_advice": gaps_and_advice or [],
            }
        self.db.execute(
            """
            INSERT INTO advisor_cards (
                id, meeting_id, trigger_type, source_utterance_ids,
                topic_tag, insight_zh, questions_json, perspective_zh,
                range_start_ms, range_end_ms, last_utterance_seq, payload_json, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                cid,
                meeting_id,
                trigger_type,
                json.dumps(source_utterance_ids, ensure_ascii=False),
                topic_tag,
                insight_zh,
                json.dumps(questions, ensure_ascii=False),
                perspective_zh,
                r_start,
                r_end,
                last_seq,
                json.dumps(payload_obj, ensure_ascii=False) if payload_obj else "",
                now,
            ),
        )
        row = self.db.query_one("SELECT * FROM advisor_cards WHERE id = ?", (cid,))
        return self._hydrate_advisor_card(row)  # type: ignore[return-value]

    def list_advisor_cards(self, meeting_id: str, limit: int | None = None) -> list[dict[str, Any]]:
        if limit is not None:
            rows = self.db.query_all(
                "SELECT * FROM advisor_cards WHERE meeting_id = ? ORDER BY created_at DESC LIMIT ?",
                (meeting_id, max(1, int(limit))),
            )
        else:
            rows = self.db.query_all(
                "SELECT * FROM advisor_cards WHERE meeting_id = ? ORDER BY created_at DESC",
                (meeting_id,),
            )
        return [self._hydrate_advisor_card(r) for r in rows]  # type: ignore[misc]

    def _hydrate_digest(self, row: dict[str, Any] | None) -> dict[str, Any] | None:
        if not row:
            return None
        for src, dst in (
            ("key_points_json", "key_points"),
            ("consensus_json", "consensus"),
            ("open_questions_json", "open_questions"),
            ("action_items_json", "action_items"),
        ):
            try:
                row[dst] = json.loads(row.pop(src, "[]") or "[]")
            except Exception:
                row[dst] = []
        covered_end_ms: int | None = None
        last_seq = int(row.get("last_utterance_seq") or 0)
        if last_seq > 0 and row.get("meeting_id"):
            st = self.db.query_one(
                """
                SELECT MAX(end_ms) AS max_e
                FROM utterances
                WHERE meeting_id = ? AND seq_no <= ?
                """,
                (row["meeting_id"], last_seq),
            )
            if st and st.get("max_e") is not None:
                covered_end_ms = int(st["max_e"])
        row["covered_end_ms"] = covered_end_ms
        kps = row.get("key_points") or []
        is_memory_tree = (
            any(isinstance(kp, dict) and "nodes" in kp for kp in kps)
            or (
                len(kps) == 0
                and len(row.get("open_questions") or []) == 0
                and len(row.get("action_items") or []) == 0
            )
        )
        row["is_memory_tree"] = is_memory_tree
        row["anchors"] = list(row.get("consensus") or []) if is_memory_tree else []
        return row

    def create_live_digest(
        self,
        meeting_id: str,
        last_utterance_seq: int,
        current_topic: str,
        key_points: list[dict[str, Any]],
        consensus: list[str],
        open_questions: list[str],
        action_items: list[dict[str, Any]],
    ) -> dict[str, Any]:
        did = _new_id()
        now = _utc_now()
        with self.db.transaction() as conn:
            ver_row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) AS max_ver FROM live_digests WHERE meeting_id = ?",
                (meeting_id,),
            ).fetchone()
            version = (int(ver_row["max_ver"]) if ver_row else 0) + 1
            conn.execute(
                """
                INSERT INTO live_digests (
                    id, meeting_id, version, last_utterance_seq, current_topic,
                    key_points_json, consensus_json, open_questions_json, action_items_json, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    did,
                    meeting_id,
                    version,
                    last_utterance_seq,
                    current_topic,
                    json.dumps(key_points, ensure_ascii=False),
                    json.dumps(consensus, ensure_ascii=False),
                    json.dumps(open_questions, ensure_ascii=False),
                    json.dumps(action_items, ensure_ascii=False),
                    now,
                ),
            )
            row = dict(conn.execute("SELECT * FROM live_digests WHERE id = ?", (did,)).fetchone())
        return self._hydrate_digest(row)  # type: ignore[return-value]

    def get_latest_digest(self, meeting_id: str) -> dict[str, Any] | None:
        row = self.db.query_one(
            """
            SELECT * FROM live_digests
            WHERE meeting_id = ?
            ORDER BY version DESC LIMIT 1
            """,
            (meeting_id,),
        )
        return self._hydrate_digest(row)

    # ───────────────────────── Chat Messages ─────────────────────────

    def create_chat_message(
        self,
        meeting_id: str,
        role: str,
        content: str,
        image_path: str = "",
        quoted_utterance_id: str = "",
    ) -> dict[str, Any]:
        mid = _new_id()
        now = _utc_now()
        self.db.execute(
            """
            INSERT INTO chat_messages (id, meeting_id, role, content, image_path, quoted_utterance_id, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (mid, meeting_id, role, content, image_path, quoted_utterance_id, now),
        )
        return self.db.query_one("SELECT * FROM chat_messages WHERE id = ?", (mid,))  # type: ignore[return-value]

    def list_chat_messages(self, meeting_id: str) -> list[dict[str, Any]]:
        return self.db.query_all(
            "SELECT * FROM chat_messages WHERE meeting_id = ? ORDER BY created_at ASC",
            (meeting_id,),
        )

    def delete_chat_message(self, message_id: str) -> None:
        self.db.execute("DELETE FROM chat_messages WHERE id = ?", (message_id,))
