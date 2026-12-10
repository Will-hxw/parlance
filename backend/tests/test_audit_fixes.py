"""Regression test suite locking in all P0/P1 audit fixes across audio, translation, 4 AI modules & security."""

from __future__ import annotations

import asyncio
import struct
from pathlib import Path

from fastapi.testclient import TestClient

from app.audio.exporter import export_meeting_audio_to_file
from app.audio.recorder import slice_meeting_audio_wav
from app.audio.wav_utils import parse_wav_data_span
from app.config import SettingsManager, mask_secret
from app.context.memory import ContextAssembler
from app.db.database import Database
from app.db.repository import MeetingRepository
from app.deps import AppContainer, set_container
from app.llm.json_repair import parse_json_resilient
from app.main import create_app
from app.pipeline.coalescer import UtteranceCoalescer
from app.pipeline.evidence_tools import make_progressive_tool_executor, parse_mmss_to_ms
from app.pipeline.prompts import AdvisorCardSchema, LiveDigestSchema, _sanitize_chat_history
from app.pipeline.refiner import _is_same_language_echo
from app.stt.base import AudioTimelineMapper, STTToken


def test_l1_budget_never_drops_large_or_multi_docs(tmp_path: Path):
    db = Database(tmp_path / "l1.db")
    repo = MeetingRepository(db)
    asm = ContextAssembler(repo)

    # Case 1: Single large document (>= 12,000 chars) previously triggered break and produced 0 doc bytes in L1!
    m1 = repo.create_meeting(title="大文档测试", topic="Quantization")
    big_text = "MARKER_START " + ("核心技术指标与实验记录数据。" * 1200)
    repo.create_context_doc(
        m1["id"], "big_spec.pdf", "pdf", "/tmp/big.pdf", len(big_text),
        raw_text=big_text, ai_summary=big_text,
    )
    l1_single, _, _ = asm.build_l1_static_anchor(m1["id"])
    assert "big_spec.pdf" in l1_single
    assert "MARKER_START" in l1_single

    # Case 2: 8 uploaded docs must ALL be represented in L1 rather than dropping docs 7-8
    m2 = repo.create_meeting(title="多文档测试")
    for i in range(1, 9):
        txt = f"DOC_TAG_{i} " + ("细节说明内容。" * 500)
        repo.create_context_doc(
            m2["id"], f"doc_{i}.md", "md", f"/tmp/d{i}.md", len(txt),
            raw_text=txt, ai_summary=txt,
        )
    l1_multi, _, _ = asm.build_l1_static_anchor(m2["id"])
    for i in range(1, 9):
        assert f"DOC_TAG_{i}" in l1_multi
    db.close()


def test_chinese_unsegmented_search_tokens_and_fts_recall(tmp_path: Path):
    db = Database(tmp_path / "fts_zh.db")
    repo = MeetingRepository(db)
    m = repo.create_meeting(title="中文检索测试")
    sp, _ = repo.get_or_create_speaker(m["id"], "system", "1", default_name="专家A")

    u = repo.create_utterance(m["id"], sp["id"], "system", 12000, 18000, "raw", status="refined")
    repo.update_utterance(
        u["id"],
        corrected_text="We saw severe perplexity drop at 128K context.",
        semantic_translation="上下文拉到 128K 时因为量化掉点严重导致精度暴跌，必须保留 Sink Tokens。",
    )
    doc = repo.create_context_doc(m["id"], "report.pdf", "pdf", "/tmp/r.pdf", 200, raw_text="test")
    repo.replace_doc_chunks(
        m["id"], doc["id"],
        [("P.7", "实验表明 128K 长度下直接 INT4 量化掉点的主要原因是注意力汇点失真。")],
    )

    # Unsegmented Chinese question previously produced 0 matches!
    u_hits = repo.search_utterances_fts(m["id"], "量化掉点原因是什么", limit=5)
    c_hits = repo.search_chunks_fts(m["id"], "量化掉点原因是什么", limit=5)
    assert len(u_hits) == 1
    assert u_hits[0]["id"] == u["id"]
    assert len(c_hits) == 1
    assert c_hits[0]["page_label"] == "P.7"
    db.close()


def test_soniox_translation_orphan_gate_and_missing_speaker_for_speaker2():
    c = UtteranceCoalescer(sentence_pause_sec=1.0, map_mic_single_speaker=False)

    # Speaker 2 speaks; Soniox emits translation token WITHOUT speaker field (speaker="")
    flushed, draft = c.ingest_tokens(
        "system",
        [
            STTToken(text="Let's check latency first.", is_final=True, speaker="2", language="en", start_ms=10000, end_ms=12000, is_subword=True),
            STTToken(text="我们先看看延迟。", is_final=True, speaker="", language="zh", is_translation=True, is_subword=True),
        ],
        now_mono=1.0,
    )
    assert flushed == []
    assert draft is not None
    assert draft["speaker_label"] == "2"
    assert "我们先看看延迟" in draft["draft_translation"]

    # Flush sentence 1 on silence
    done = c.poll_timeouts(now_mono=3.0)
    assert len(done) == 1
    assert "我们先看看延迟" in done[0].draft_translation

    # Late-arriving orphan translation token after flush MUST be dropped, NOT prepended to sentence 2!
    c.ingest_tokens(
        "system",
        [STTToken(text="遗留尾句译文。", is_final=True, speaker="", language="zh", is_translation=True, is_subword=True)],
        now_mono=3.2,
    )
    _, draft2 = c.ingest_tokens(
        "system",
        [
            STTToken(text="Next topic is budget.", is_final=True, speaker="3", language="en", start_ms=15000, end_ms=17000, is_subword=True),
            STTToken(text="下个议题是预算。", is_final=True, speaker="", language="zh", is_translation=True, is_subword=True),
        ],
        now_mono=3.5,
    )
    assert draft2 is not None
    assert "遗留尾句译文" not in draft2["draft_translation"]
    assert "下个议题是预算" in draft2["draft_translation"]

    # Missing start_ms sentinel (-1) on first token must NOT zero-out start_ms when second token brings real time
    c2 = UtteranceCoalescer(max_duration_sec=15.0)
    flushed3, _ = c2.ingest_tokens(
        "system",
        [
            STTToken(text="Wait", is_final=True, speaker="1", language="en", start_ms=-1, end_ms=-1, is_subword=True),
            STTToken(text=" a second.", is_final=True, speaker="1", language="en", start_ms=300000, end_ms=301000, is_subword=True),
        ],
        now_mono=1.0,
    )
    assert flushed3 == []  # Must NOT false-trigger 300s duration hard cut!
    done3 = c2.poll_timeouts(now_mono=3.0)
    assert len(done3) == 1
    assert done3[0].start_ms == 300000


def test_audio_timeline_mapper_sub80ms_drift_and_vad_jump_clamp():
    mapper = AudioTimelineMapper(bytes_per_ms=32.0)
    # 20 frames each skipping 50ms of WAV time -> cumulative 1000ms drift MUST be tracked accurately!
    wav_cursor = 0
    for _ in range(20):
        mapper.record_sent(wav_start_ms=wav_cursor, byte_len=1280)  # 40ms PCM
        wav_cursor += 90  # 40ms audio + 50ms micro-gap
    # Last frame started at sent_ms = 19 * 40 = 760ms, wav_ms = 19 * 90 = 1710ms
    mapped_tail = mapper.map_to_wav_ms(760)
    assert abs(mapped_tail - 1710) <= 25

    # VAD silence jump: 60s silence gap at sent_ms = 800ms -> wav jumps to 62000ms
    mapper.record_sent(wav_start_ms=62000, byte_len=1280)
    # Prior token starting at 760ms and ending at 810ms (overshooting jump boundary by 10ms)
    # MUST NOT stretch across the 60s silence gap!
    s_wav, e_wav = mapper.map_span_to_wav_ms(760, 810)
    assert abs(s_wav - 1710) <= 25
    assert (e_wav - s_wav) < 500


def test_wav_non44_metadata_chunk_slicing_and_chunked_export(tmp_path: Path):
    # Craft a valid WAV file with a 44-byte LIST/INFO metadata chunk BEFORE the 'data' chunk (header = 88 bytes)
    pcm = struct.pack("<" + "h" * 16000, *([4000] * 16000))  # 1.0s constant 4000 amplitude
    info_payload = b"INFOISFT\x0c\x00\x00\x00Lavf61.0.0\x00\x00"
    list_chunk = b"LIST" + struct.pack("<I", len(info_payload)) + info_payload
    fmt_chunk = struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, 1, 16000, 32000, 2, 16)
    data_chunk = b"data" + struct.pack("<I", len(pcm)) + pcm
    riff_body = b"WAVE" + fmt_chunk + list_chunk + data_chunk
    wav_bytes = b"RIFF" + struct.pack("<I", len(riff_body)) + riff_body

    wav_path = tmp_path / "with_list_info.wav"
    wav_path.write_bytes(wav_bytes)

    off, size = parse_wav_data_span(wav_path)
    assert off > 44
    assert size == len(pcm)

    db = Database(tmp_path / "audio.db")
    repo = MeetingRepository(db)
    m = repo.create_meeting(title="非44头测试")
    seg = repo.create_audio_segment(m["id"], "system", str(wav_path), 0, 0)
    repo.update_audio_segment_duration(seg["id"], 1000)

    # Slicing should skip LIST/INFO cleanly without injecting metadata garbage into PCM!
    sliced = slice_meeting_audio_wav(repo, m["id"], "system", 0, 500, padding_ms=0)
    assert sliced is not None
    # First PCM sample right after 44-byte output header must be 4000, NOT ASCII "LIST"!
    first_sample = struct.unpack("<h", sliced[44:46])[0]
    assert first_sample == 4000

    # Chunked streaming exporter returns valid file on disk and cleans up smoothly
    res = export_meeting_audio_to_file(repo, m["id"], prefer_mp3=False)
    assert res is not None
    out_path, ext, _mime = res
    try:
        assert ext == "wav"
        assert out_path.is_file()
        assert out_path.stat().st_size > 44
    finally:
        out_path.unlink(missing_ok=True)
    db.close()


def test_causal_l3_history_and_same_language_echo_guard(tmp_path: Path):
    db = Database(tmp_path / "causal.db")
    repo = MeetingRepository(db)
    asm = ContextAssembler(repo)
    m = repo.create_meeting(title="因果窗口测试")
    sp, _ = repo.get_or_create_speaker(m["id"], "system", "1")

    utts = []
    for i in range(1, 6):
        u = repo.create_utterance(m["id"], sp["id"], "system", i * 1000, i * 1000 + 500, f"Sentence {i}", status="refined")
        repo.update_utterance(u["id"], corrected_text=f"Sentence {i}", semantic_translation=f"第 {i} 句", status="refined")
        utts.append(u)

    # Refining seq_no=2 MUST ONLY see seq_no=1, NEVER future seq_no=3..5!
    l3 = asm.build_l3_recent_window(m["id"], limit=10, exclude_utterance_id=utts[1]["id"], before_seq_no=2)
    assert "Sentence 1" in l3
    assert "Sentence 3" not in l3
    assert "Sentence 5" not in l3

    # Same-language echo detection
    is_echo_en, _ = _is_same_language_echo("We need to reduce latency under 120ms.", "We must cut latency below 120ms.")
    is_echo_zh, _ = _is_same_language_echo("我们下周二把线上压测跑完。", "我们要在下周二完成线上压力测试。")
    is_ok_bilingual, _ = _is_same_language_echo("We need to reduce latency under 120ms.", "我们要把延迟压到 120 毫秒以内。")
    assert is_echo_en is True
    assert is_echo_zh is True
    assert is_ok_bilingual is False
    db.close()


def test_startup_recovery_resets_stuck_refining_and_relistening(tmp_path: Path):
    db = Database(tmp_path / "recover.db")
    repo = MeetingRepository(db)
    m = repo.create_meeting(title="崩溃恢复测试")
    repo.update_meeting(m["id"], status="recording")
    sp, _ = repo.get_or_create_speaker(m["id"], "mic", "mic_local")

    u_ref = repo.create_utterance(m["id"], sp["id"], "mic", 0, 1000, "hello", status="refining")
    u_rel_ok = repo.create_utterance(m["id"], sp["id"], "mic", 1000, 2000, "world", status="relistening")
    repo.update_utterance(u_rel_ok["id"], semantic_translation="世界", status="relistening")
    u_rel_empty = repo.create_utterance(m["id"], sp["id"], "mic", 2000, 3000, "empty", status="relistening")

    recovered = repo.recover_orphaned_recordings()
    assert recovered == 1
    assert repo.get_meeting(m["id"])["status"] == "paused"
    assert repo.get_utterance(u_ref["id"])["status"] == "queued"
    assert repo.get_utterance(u_rel_ok["id"])["status"] == "refined"
    assert repo.get_utterance(u_rel_empty["id"])["status"] == "failed"
    db.close()


def test_settings_cross_provider_and_short_key_secret_guard(tmp_path: Path):
    sm = SettingsManager(tmp_path / "settings.json")
    # Save short secret (<=8 chars) and verify masking preserves it on save!
    sm.save({"stt": {"provider": "soniox", "api_key": "short123"}})
    masked = sm.to_masked_dict()
    assert masked["stt"]["api_key"] == "****"
    assert mask_secret("abc") == "****"
    sm.save({"stt": {"provider": "soniox", "api_key": "****"}})
    assert sm.current.stt.api_key == "short123"

    # Switching STT provider while UI holds masked placeholder MUST clear old provider's secret!
    sm.save({"stt": {"provider": "dashscope", "api_key": "****"}})
    assert sm.current.stt.api_key == ""

    # Switching LLM base_url host while UI holds masked placeholder MUST clear old host's secret!
    sm.save({"llm_refine": {"base_url": "https://api.deepseek.com/v1", "api_key": "sk-deepseek-real-123456"}})
    sm.save({"llm_refine": {"base_url": "https://evil.example.com/v1", "api_key": "sk-d****3456"}})
    assert sm.current.llm_refine.api_key == ""


def test_atomic_context_json_import_and_shutdown_csrf(tmp_path: Path):
    db = Database(tmp_path / "ctx_import.db")
    sm = SettingsManager(tmp_path / "settings.json")
    set_container(AppContainer(db=db, sm=sm))
    app = create_app()

    with TestClient(app) as client:
        mid = client.post("/api/meetings", json={"title": "资料导入"}).json()["meeting"]["id"]
        # Commas, '=', '|' inside glossary terms & empty target_term with non-empty note MUST be preserved verbatim!
        r = client.post(
            f"/api/meetings/{mid}/context/import-json",
            json={
                "topic": "LoRA & KV Cache",
                "domain": "LLM Infra",
                "glossary": [
                    {"source_term": "LoRA (r=8, alpha=16)", "target_term": "", "note": "低秩适配，秩=8|缩放=16"},
                    {"source_term": "TTFT", "target_term": "首字延迟", "note": "目标 <= 300ms"},
                ],
            },
        )
        assert r.status_code == 200
        g_list = r.json()["glossary"]
        lora = next(g for g in g_list if "LoRA" in g["source_term"])
        assert lora["source_term"] == "LoRA (r=8, alpha=16)"
        assert lora["target_term"] == ""  # Note MUST NOT overwrite empty target_term!
        assert lora["note"] == "低秩适配，秩=8|缩放=16"

        # Shutdown endpoint rejects cross-site requests lacking X-Parlance-Control header
        r_csrf = client.post("/api/system/shutdown")
        assert r_csrf.status_code == 403
    db.close()


def test_advisor_two_part_schema_tools_and_resilient_json(tmp_path: Path):
    # 1. Advisor v2 per-event 2-part schema (logic chain + 0..N per-section bilingual questions)
    card = AdvisorCardSchema.model_validate(
        {
            "topic_tag": "方案把关",
            "insight_zh": "推进了量化与压测两件事。",
            "sections": [
                {
                    "title": "128K 量化方案",
                    "time_range": "04:20–08:10",
                    "start_ms": 260000,
                    "tldr": "必须保留 Sink Tokens。",
                    "logic_points": ["**漏洞：**没给延迟数据"],
                    "questions": [
                        {
                            "kind": "unknown_kind_auto_norm",
                            "angle_zh": "确认显存开销",
                            "ask_zh": "显存大概多占多少？",
                            "speakable_en": "How much extra memory does that take?",
                        }
                    ],
                },
                {
                    "title": "背景同步",
                    "tldr": "已交代清楚，无需追问。",
                    "logic_points": ["本周五前提交基线"],
                    "questions": [],
                },
            ],
        }
    )
    assert len(card.sections) == 2
    assert card.sections[0].questions[0].kind == "followup"
    assert card.sections[1].questions == []

    # 2. Digest enum normalization & parse_mmss_to_ms on range strings
    dig = LiveDigestSchema.model_validate(
        {
            "current_topic": "压测对齐",
            "key_points": [
                {
                    "title": "延迟优化",
                    "status": "unknown_status",
                    "nodes": [{"tag": "key", "point": "首字延迟压到 `300ms`"}],
                }
            ],
        }
    )
    assert dig.key_points[0].status == "active"
    assert dig.key_points[0].nodes[0].tag == "core"
    assert parse_mmss_to_ms("04:20-12:30") == 260_000

    # 3. Resilient JSON handles orphan </think>, prose {braces}, and commas inside strings
    tricky = '前文解释 {topic_1} </think>\n{"a": "hello, ] world", "b": [1, 2,],}'
    assert parse_json_resilient(tricky) == {"a": "hello, ] world", "b": [1, 2]}

    # 4. Chat history sanitizer prevents consecutive user turns after crashes
    hist = [
        {"role": "user", "content": "q1"},
        {"role": "user", "content": "q2"},
        {"role": "assistant", "content": "a2"},
        {"role": "user", "content": "orphan_q3"},
    ]
    cleaned = _sanitize_chat_history(hist)
    assert [m["role"] for m in cleaned] == ["user", "assistant"]
    assert "q1" in cleaned[0]["content"] and "q2" in cleaned[0]["content"]

    # 5. Progressive tool: read_document_section
    db = Database(tmp_path / "doc_tool.db")
    repo = MeetingRepository(db)
    asm = ContextAssembler(repo)
    m = repo.create_meeting(title="文档翻页工具测试")
    doc = repo.create_context_doc(m["id"], "architecture.pdf", "pdf", "/tmp/a.pdf", 500, raw_text="x" * 9000)
    repo.replace_doc_chunks(
        m["id"],
        doc["id"],
        [("P.1", "第一章引言"), ("P.2", "第二章核心公式 Alpha=0.75")],
    )
    assert asm.has_long_documents(m["id"]) is True
    exec_fn = make_progressive_tool_executor(repo, asm, m["id"])
    txt, hint = asyncio.run(exec_fn("read_document_section", {"doc_name": "architecture", "start_chunk": 0}))
    assert "Alpha=0.75" in txt
    assert "architecture" in hint
    db.close()
