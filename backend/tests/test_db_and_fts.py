"""Unit tests for SQLite WAL persistence, FTS5 Chinese/English recall, and four-tier memory."""

from pathlib import Path

from app.context.memory import ContextAssembler
from app.context.parser import chunk_text_with_overlap
from app.db.database import Database
from app.db.repository import MeetingRepository


def test_sqlite_persistence_and_fts5_bilingual_recall(tmp_path: Path):
    db_file = tmp_path / "test_meeting.db"
    db = Database(db_file)
    repo = MeetingRepository(db)

    m = repo.create_meeting(
        title="技术评审会",
        topic="KV Cache Quantization",
        goal="确定 128K 量化策略",
    )
    sp, _ = repo.get_or_create_speaker(m["id"], "system", "1", "Prof. Miller", "expert")
    u1 = repo.create_utterance(
        m["id"], sp["id"], "system", 1000, 4000,
        "Aggressive KV cache quantization hurts perplexity.", "en",
    )
    repo.update_utterance(
        u1["id"],
        semantic_translation="激进的 KV 缓存量化会损害困惑度表现。",
        status="refined",
    )

    doc = repo.create_context_doc(m["id"], "paper.pdf", "pdf", str(tmp_path / "paper.pdf"), 1234, raw_text="PDF内容")
    chunks = chunk_text_with_overlap([("P.3", "在第3页的实验结论中，32K上下文下INT4量化召回率达到98.2%。")])
    repo.replace_doc_chunks(m["id"], doc["id"], chunks)

    # Recall both English term & Chinese phrase
    u_hits = repo.search_utterances_fts(m["id"], "perplexity 困惑度")
    assert len(u_hits) == 1
    assert u_hits[0]["id"] == u1["id"]

    c_hits = repo.search_chunks_fts(m["id"], "第3页 98.2% 量化")
    assert len(c_hits) == 1
    assert c_hits[0]["page_label"] == "P.3"

    # Assemble 4-tier context
    assembler = ContextAssembler(repo)
    ctx = assembler.assemble(m["id"], recall_query="第3页 实验结论 量化")
    assert "Prof. Miller" in ctx.l1_static_anchor
    assert "P.3" in ctx.l4_recalled_evidence

    # Simulate restart by reopening DB from disk
    db.close()
    db2 = Database(db_file)
    repo2 = MeetingRepository(db2)
    snap = repo2.get_meeting_snapshot(m["id"])
    assert snap is not None
    assert len(snap["utterances"]) == 1
    assert snap["utterances"][0]["semantic_translation"] == "激进的 KV 缓存量化会损害困惑度表现。"
    db2.close()
