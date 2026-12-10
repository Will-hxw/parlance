"""SQLite WAL connection manager and schema initialization."""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path
from threading import RLock
from typing import Iterator

from app.config import DB_PATH, ensure_data_dirs

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS meetings (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    topic TEXT DEFAULT '',
    domain TEXT DEFAULT '',
    goal TEXT DEFAULT '',
    user_stance TEXT DEFAULT '',
    background_summary TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'idle',
    audio_mode TEXT NOT NULL DEFAULT 'dual',
    echo_guard_enabled INTEGER NOT NULL DEFAULT 0,
    started_at TEXT,
    ended_at TEXT,
    recording_epoch_ms INTEGER,
    duration_sec INTEGER NOT NULL DEFAULT 0,
    estimated_cost_usd REAL NOT NULL DEFAULT 0.0,
    review_markdown TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS speakers (
    id TEXT PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    channel TEXT NOT NULL DEFAULT 'system',
    raw_label TEXT NOT NULL,
    display_name TEXT NOT NULL,
    role TEXT NOT NULL DEFAULT 'other',
    color_token TEXT NOT NULL DEFAULT 'slate',
    created_at TEXT NOT NULL,
    UNIQUE(meeting_id, channel, raw_label)
);

CREATE TABLE IF NOT EXISTS utterances (
    id TEXT PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    seq_no INTEGER NOT NULL,
    speaker_id TEXT NOT NULL REFERENCES speakers(id),
    channel TEXT NOT NULL DEFAULT 'system',
    start_ms INTEGER NOT NULL DEFAULT 0,
    end_ms INTEGER NOT NULL DEFAULT 0,
    language TEXT NOT NULL DEFAULT 'en',
    raw_asr_text TEXT NOT NULL,
    corrected_text TEXT NOT NULL,
    has_correction INTEGER NOT NULL DEFAULT 0,
    correction_reason TEXT DEFAULT '',
    audio_verified INTEGER NOT NULL DEFAULT 0,
    audio_note TEXT DEFAULT '',
    draft_translation TEXT DEFAULT '',
    semantic_translation TEXT DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    error_message TEXT DEFAULT '',
    is_starred INTEGER NOT NULL DEFAULT 0,
    user_edited INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_utterances_meeting_seq ON utterances(meeting_id, seq_no);
CREATE INDEX IF NOT EXISTS idx_utterances_speaker ON utterances(speaker_id);

CREATE TABLE IF NOT EXISTS audio_segments (
    id TEXT PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    channel TEXT NOT NULL,
    file_path TEXT NOT NULL,
    segment_index INTEGER NOT NULL,
    timeline_start_ms INTEGER NOT NULL,
    duration_ms INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audio_segments_meeting_ch ON audio_segments(meeting_id, channel, segment_index);

CREATE TABLE IF NOT EXISTS context_docs (
    id TEXT PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    filename TEXT NOT NULL,
    doc_type TEXT NOT NULL,
    file_path TEXT NOT NULL,
    thumb_path TEXT DEFAULT '',
    file_size_bytes INTEGER NOT NULL DEFAULT 0,
    raw_text TEXT DEFAULT '',
    ai_summary TEXT DEFAULT '',
    parse_status TEXT NOT NULL DEFAULT 'ready',
    error_message TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_docs_meeting ON context_docs(meeting_id);

CREATE TABLE IF NOT EXISTS context_chunks (
    id TEXT PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    doc_id TEXT NOT NULL REFERENCES context_docs(id) ON DELETE CASCADE,
    chunk_index INTEGER NOT NULL,
    page_label TEXT DEFAULT '',
    content TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunks_meeting ON context_chunks(meeting_id);
CREATE INDEX IF NOT EXISTS idx_chunks_doc ON context_chunks(doc_id);

CREATE TABLE IF NOT EXISTS glossary_terms (
    id TEXT PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    source_term TEXT NOT NULL,
    target_term TEXT DEFAULT '',
    note TEXT DEFAULT '',
    source TEXT NOT NULL DEFAULT 'manual',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_glossary_meeting ON glossary_terms(meeting_id);

CREATE TABLE IF NOT EXISTS advisor_cards (
    id TEXT PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    trigger_type TEXT NOT NULL,
    source_utterance_ids TEXT DEFAULT '[]',
    topic_tag TEXT DEFAULT '',
    insight_zh TEXT NOT NULL,
    questions_json TEXT NOT NULL,
    perspective_zh TEXT DEFAULT '',
    range_start_ms INTEGER,
    range_end_ms INTEGER,
    last_utterance_seq INTEGER NOT NULL DEFAULT 0,
    payload_json TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_advisor_meeting_created ON advisor_cards(meeting_id, created_at DESC);

CREATE TABLE IF NOT EXISTS live_digests (
    id TEXT PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    version INTEGER NOT NULL DEFAULT 1,
    last_utterance_seq INTEGER NOT NULL DEFAULT 0,
    current_topic TEXT DEFAULT '',
    key_points_json TEXT NOT NULL DEFAULT '[]',
    consensus_json TEXT NOT NULL DEFAULT '[]',
    open_questions_json TEXT NOT NULL DEFAULT '[]',
    action_items_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_digests_meeting_ver ON live_digests(meeting_id, version DESC);

CREATE TABLE IF NOT EXISTS chat_messages (
    id TEXT PRIMARY KEY,
    meeting_id TEXT NOT NULL REFERENCES meetings(id) ON DELETE CASCADE,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    image_path TEXT DEFAULT '',
    quoted_utterance_id TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chat_meeting_created ON chat_messages(meeting_id, created_at ASC);

CREATE VIRTUAL TABLE IF NOT EXISTS utterances_fts USING fts5(
    utterance_id UNINDEXED,
    meeting_id UNINDEXED,
    corrected_text,
    semantic_translation,
    tokenize = 'trigram'
);

CREATE VIRTUAL TABLE IF NOT EXISTS context_chunks_fts USING fts5(
    chunk_id UNINDEXED,
    meeting_id UNINDEXED,
    page_label UNINDEXED,
    content,
    tokenize = 'trigram'
);
"""


class Database:
    """Thread-safe SQLite WAL database wrapper."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = db_path
        self._lock = RLock()
        self._tx_depth = 0
        if str(db_path) != ":memory:":
            ensure_data_dirs()
            db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = self._open_connection()
        self.init_schema()

    def _open_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000;")
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(SCHEMA_SQL)
            # Idempotent migration for pre-existing databases lacking persisted advisor range columns
            existing_cols = {
                r[1] for r in self._conn.execute("PRAGMA table_info(advisor_cards)").fetchall()
            }
            if "range_start_ms" not in existing_cols:
                self._conn.execute("ALTER TABLE advisor_cards ADD COLUMN range_start_ms INTEGER")
            if "range_end_ms" not in existing_cols:
                self._conn.execute("ALTER TABLE advisor_cards ADD COLUMN range_end_ms INTEGER")
            if "last_utterance_seq" not in existing_cols:
                self._conn.execute(
                    "ALTER TABLE advisor_cards ADD COLUMN last_utterance_seq INTEGER NOT NULL DEFAULT 0"
                )
            if "payload_json" not in existing_cols:
                self._conn.execute(
                    "ALTER TABLE advisor_cards ADD COLUMN payload_json TEXT NOT NULL DEFAULT ''"
                )
            self._conn.commit()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._tx_depth += 1
            try:
                yield self._conn
                if self._tx_depth == 1:
                    self._conn.commit()
            except Exception:
                if self._tx_depth == 1:
                    self._conn.rollback()
                raise
            finally:
                self._tx_depth -= 1

    def query_all(self, sql: str, params: tuple = ()) -> list[dict]:
        with self._lock:
            cur = self._conn.execute(sql, params)
            return [dict(r) for r in cur.fetchall()]

    def query_one(self, sql: str, params: tuple = ()) -> dict | None:
        with self._lock:
            cur = self._conn.execute(sql, params)
            row = cur.fetchone()
            return dict(row) if row else None

    def execute(self, sql: str, params: tuple = ()) -> None:
        with self._lock:
            self._conn.execute(sql, params)
            if self._tx_depth == 0:
                self._conn.commit()

    def close(self) -> None:
        with self._lock:
            self._conn.close()
