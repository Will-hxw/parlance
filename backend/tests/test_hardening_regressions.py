"""Regression tests covering security hardening, config secret cloning, JSON repair, and routing."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from app.config import SettingsManager
from app.db.database import Database
from app.deps import AppContainer, set_container
from app.llm.json_repair import parse_json_resilient, strip_thinking_blocks
from app.llm.router import _is_cn_direct_endpoint
from app.main import app


def test_settings_atomic_save_and_clone_key_from(tmp_path: Path):
    cfg_path = tmp_path / "settings.json"
    mgr = SettingsManager(path=cfg_path)
    mgr.save({"llm_refine": {"provider": "minimax", "base_url": "https://api.minimaxi.com/v1", "api_key": "sk-real-secret-123456"}})
    masked = mgr.to_masked_dict()
    assert "****" in masked["llm_refine"]["api_key"]

    # Frontend clones masked Slot 1 key into Slot 2/3 using clone_key_from
    mgr.save(
        {
            "llm_advisor": {
                "provider": "minimax",
                "base_url": "https://api.minimaxi.com/v1",
                "api_key": masked["llm_refine"]["api_key"],
                "clone_key_from": "llm_refine",
            }
        }
    )
    assert mgr.current.llm_advisor.api_key == "sk-real-secret-123456"


def test_json_repair_handles_unclosed_think_and_leading_brackets():
    assert strip_thinking_blocks("<think>truncated reasoning without end") == ""
    data = parse_json_resilient('[Note] Here is the payload: {"ok": true, "count": 2}')
    assert data == {"ok": True, "count": 2}


def test_cn_direct_endpoint_matching():
    assert _is_cn_direct_endpoint("https://api.minimaxi.com/v1/chat/completions") is True
    assert _is_cn_direct_endpoint("https://api.deepseek.com/chat/completions") is True
    assert _is_cn_direct_endpoint("https://dashscope.aliyuncs.com/compatible-mode/v1/chat/completions") is True
    assert _is_cn_direct_endpoint("https://api.openai.com/v1/chat/completions") is False
    assert _is_cn_direct_endpoint("https://stt-rt.soniox.com/transcribe-websocket") is False


def test_cors_and_path_traversal_protections(tmp_path: Path):
    cfg_path = tmp_path / "settings.json"
    secret_file = tmp_path / "secret.txt"
    secret_file.write_text("TOP_SECRET_API_KEY", encoding="utf-8")
    set_container(AppContainer(db=Database(tmp_path / "sec.db"), sm=SettingsManager(cfg_path)))
    try:
        with TestClient(app) as client:
            # Malicious external origin must NOT be echoed in Access-Control-Allow-Origin
            r_evil = client.get("/api/health", headers={"Origin": "https://evil.example.com"})
            assert r_evil.status_code == 200
            assert r_evil.headers.get("access-control-allow-origin") is None

            # Localhost origin is allowed
            r_local = client.get("/api/health", headers={"Origin": "http://127.0.0.1:8765"})
            assert r_local.status_code == 200
            assert r_local.headers.get("access-control-allow-origin") == "http://127.0.0.1:8765"

            # Path traversal & directory access on /api/uploads must return 404
            r_trav = client.get("/api/uploads/..%2Fsettings.json")
            assert r_trav.status_code == 404
            r_dir = client.get("/api/uploads/")
            assert r_dir.status_code == 404

            # Arbitrary local file read via chat image_path must be rejected with 400
            m_id = client.post("/api/meetings", json={"title": "SecCheck"}).json()["meeting"]["id"]
            r_chat = client.post(
                f"/api/meetings/{m_id}/chat",
                json={"content": "read this", "image_path": str(secret_file)},
            )
            assert r_chat.status_code == 400
    finally:
        set_container(None)  # type: ignore[arg-type]


def test_coalescer_realtime_translation_and_offline_multi_speaker():
    from app.pipeline.coalescer import UtteranceCoalescer
    from app.stt.base import STTToken

    # 1. Offline single-mic multi-speaker mode: NEVER collapse speakers into mic_local
    c_offline = UtteranceCoalescer(map_mic_single_speaker=False)
    flushed, draft = c_offline.ingest_tokens(
        "mic",
        [
            STTToken(text="Let's", is_final=True, speaker="1", start_ms=0, end_ms=300, is_subword=True),
            STTToken(text=" review", is_final=True, speaker="1", start_ms=300, end_ms=600, is_subword=True),
            STTToken(text=" the", is_final=True, speaker="1", start_ms=600, end_ms=800, is_subword=True),
            STTToken(text=" plan.", is_final=True, speaker="1", start_ms=800, end_ms=1100, is_subword=True),
            STTToken(text="让我们", is_final=True, speaker="1", is_subword=True, is_translation=True, language="zh"),
            STTToken(text="过一下计划。", is_final=False, speaker="1", is_subword=True, is_translation=True, language="zh"),
        ],
        now_mono=10.0,
    )
    assert flushed == []
    assert draft is not None
    assert draft["speaker_label"] == "1"
    assert draft["raw_text"] == "Let's review the plan."
    assert draft["draft_translation"] == "让我们过一下计划。"

    # Speaker 2 interrupts -> flushes Speaker 1 with draft_translation preserved!
    flushed2, draft2 = c_offline.ingest_tokens(
        "mic",
        [
            STTToken(text="Wait,", is_final=True, speaker="2", start_ms=1200, end_ms=1500, is_subword=True),
            STTToken(text=" one", is_final=True, speaker="2", start_ms=1500, end_ms=1800, is_subword=True),
            STTToken(text=" sec.", is_final=True, speaker="2", start_ms=1800, end_ms=2100, is_subword=True),
            # Stale Speaker 1 translation arriving late must NOT pollute Speaker 2
            STTToken(text="迟到旧译文", is_final=True, speaker="1", is_subword=True, is_translation=True),
            STTToken(text="等等，", is_final=True, speaker="2", is_subword=True, is_translation=True),
            STTToken(text="稍等一下。", is_final=True, speaker="2", is_subword=True, is_translation=True),
        ],
        now_mono=11.0,
    )
    assert len(flushed2) == 1
    assert flushed2[0].speaker_label == "1"
    assert flushed2[0].draft_translation == "让我们过一下计划。"
    assert draft2 is not None
    assert draft2["speaker_label"] == "2"
    assert draft2["draft_translation"] == "等等，稍等一下。"

    # 2. Dual mode safety net: if mic receives Speaker 2, split out instead of folding into mic_local
    c_dual = UtteranceCoalescer(map_mic_single_speaker=True)
    _, d_self = c_dual.ingest_tokens(
        "mic",
        [STTToken(text="Hello.", is_final=True, speaker="1", start_ms=0, end_ms=400, is_subword=True)],
        now_mono=1.0,
    )
    assert d_self is not None and d_self["speaker_label"] == "mic_local"
    fl_dual, d_other = c_dual.ingest_tokens(
        "mic",
        [STTToken(text="Hi there.", is_final=True, speaker="2", start_ms=500, end_ms=900, is_subword=True)],
        now_mono=2.0,
    )
    assert len(fl_dual) == 1 and fl_dual[0].speaker_label == "mic_local"
    assert d_other is not None and d_other["speaker_label"] == "2"


def test_memory_tree_digest_full_transcript_and_unified_report(tmp_path: Path):
    from app.config import SettingsManager
    from app.context.memory import ContextAssembler
    from app.db.database import Database
    from app.db.repository import MeetingRepository
    from app.llm.router import LLMRouter
    from app.pipeline.reviewer import MeetingReviewer

    db = Database(tmp_path / "mem.db")
    try:
        repo = MeetingRepository(db)
        m = repo.create_meeting(title="架构评审", domain="AI Infra")
        sp1, _ = repo.get_or_create_speaker(m["id"], "mic", "1")
        sp2, _ = repo.get_or_create_speaker(m["id"], "mic", "2")
        assert sp1["display_name"] == "Speaker 1"
        assert sp2["display_name"] == "Speaker 2"
        # System speaker "1" should not collide with mic "Speaker 1"
        sp_sys, _ = repo.get_or_create_speaker(m["id"], "system", "1")
        assert sp_sys["display_name"] == "Speaker 3"

        repo.create_utterance(
            m["id"], sp1["id"], "mic", 0, 3000, "We need 128K KV cache.",
            language="en", draft_translation="我们需要 128K KV 缓存。", status="refined",
        )
        digest = repo.create_live_digest(
            meeting_id=m["id"],
            last_utterance_seq=1,
            current_topic="确立 128K KV Cache 混合量化路线",
            key_points=[
                {
                    "stage": "00:00–05:00",
                    "title": "长上下文显存瓶颈定位",
                    "summary": "明确了 64K 以上全量 INT4 掉点原因。",
                    "nodes": [
                        {
                            "point": "保留开头 Sink Tokens 为 FP16",
                            "details": ["其余 KV Cache 保持 INT4 压缩"],
                        }
                    ],
                }
            ],
            consensus=["128K 量化：Sink Tokens 留 FP16"],
            open_questions=[],
            action_items=[],
        )
        assert digest["is_memory_tree"] is True
        assert digest["anchors"] == ["128K 量化：Sink Tokens 留 FP16"]

        assembler = ContextAssembler(repo)
        l2 = assembler.build_l2_rolling_digest(m["id"])
        assert "保留开头 Sink Tokens 为 FP16" in l2
        assert "硬指标与关键锚点" in l2
        assert "已达共识" not in l2

        full_tx, truncated, count = assembler.build_full_transcript(m["id"])
        assert truncated is False and count == 1
        assert "We need 128K KV cache." in full_tx

        # Unified report: build_summary_report_md outputs review_markdown directly without redundant Appendix A/B/C
        repo.update_meeting(m["id"], review_markdown="## 1. 执行摘要与核心结论\n- 敲定混合精度方案。")
        router = LLMRouter(SettingsManager(tmp_path / "s.json"))
        reviewer = MeetingReviewer(repo, router, assembler)
        report_md = reviewer.build_summary_report_md(m["id"])
        assert "## 1. 执行摘要与核心结论" in report_md
        assert "附录 A" not in report_md
        assert "附录 B" not in report_md
    finally:
        db.close()


def test_router_per_task_reasoning_effort(tmp_path: Path):
    from app.config import LLMSlotConfig, SettingsManager
    from app.llm.router import LLMRouter

    mgr = SettingsManager(tmp_path / "r.json")
    router = LLMRouter(mgr)
    ds_slot = LLMSlotConfig(
        provider="deepseek",
        base_url="https://api.deepseek.com",
        model="deepseek-flash",
        max_tokens=2048,
    )

    p_disabled: dict = {"max_tokens": 2048}
    router._apply_thinking_policy(p_disabled, ds_slot, "llm_refine", reasoning_effort="disabled")
    assert p_disabled.get("thinking") == {"type": "disabled"}
    assert "reasoning_effort" not in p_disabled

    p_med: dict = {"max_tokens": 2048}
    router._apply_thinking_policy(p_med, ds_slot, "llm_advisor", reasoning_effort="medium")
    assert p_med.get("reasoning_effort") == "medium"
    assert p_med["max_tokens"] >= 6144

    p_high: dict = {"max_tokens": 2048}
    router._apply_thinking_policy(p_high, ds_slot, "llm_advisor", reasoning_effort="high")
    assert p_high.get("reasoning_effort") == "high"
    assert p_high["max_tokens"] >= 8192

    p_max: dict = {"max_tokens": 2048}
    router._apply_thinking_policy(p_max, ds_slot, "llm_advisor", reasoning_effort="max")
    assert p_max.get("reasoning_effort") == "max"
    assert p_max["max_tokens"] >= 12288


def test_advisor_v2_payload_l1_doc_inclusion_and_progressive_tools(tmp_path: Path):
    import asyncio
    from app.context.memory import ContextAssembler
    from app.db.database import Database
    from app.db.repository import MeetingRepository
    from app.pipeline.evidence_tools import make_progressive_tool_executor

    db = Database(tmp_path / "v2.db")
    try:
        repo = MeetingRepository(db)
        m = repo.create_meeting(title="V2 测试")
        repo.update_meeting(m["id"], background_summary="用户手填背景")
        repo.create_context_doc(
            meeting_id=m["id"],
            filename="spec.pdf",
            doc_type="pdf",
            file_path="spec.pdf",
            file_size_bytes=2048,
            raw_text="Raw spec text",
            ai_summary="详细整理转写：P99 延迟红线 420ms，月预算 3.8 万美元。",
        )
        assembler = ContextAssembler(repo)
        l1, _, _ = assembler.build_l1_static_anchor(m["id"])
        # L1 MUST contain BOTH user background_summary AND uploaded doc detailed transcription
        assert "用户手填背景" in l1
        assert "P99 延迟红线 420ms" in l1

        sp, _ = repo.get_or_create_speaker(m["id"], "mic", "1")
        u1 = repo.create_utterance(
            m["id"], sp["id"], "mic", 60_000, 75_000, "Budget is 38k.",
            draft_translation="预算上限是 3.8 万。", status="refined",
        )
        repo.update_utterance(u1["id"], corrected_text="Budget is 38k.", semantic_translation="预算上限是 3.8 万。")

        card = repo.create_advisor_card(
            meeting_id=m["id"],
            trigger_type="manual",
            source_utterance_ids=[u1["id"]],
            topic_tag="预算与方案把关",
            insight_zh="这段主要对齐了 **预算红线**。",
            questions=[],
            perspective_zh="",
            sections=[
                {
                    "title": "预算红线",
                    "time_range": "01:00–01:15",
                    "start_ms": 60000,
                    "tldr": "明确预算封顶 `3.8万`。",
                    "logic_points": ["包含 GPU 租用成本"],
                    "subtext_and_risks": ["未明确是否含存储费"],
                }
            ],
            gaps_and_advice=["尚未确认超预算审批流程"],
            is_v2=True,
        )
        assert card["is_v2"] is True
        assert card["questions"] == []
        assert len(card["sections"]) == 1
        assert card["gaps_and_advice"] == ["尚未确认超预算审批流程"]

        executor = make_progressive_tool_executor(repo, assembler, m["id"])
        txt, status_hint = asyncio.run(executor("read_transcript_range", {"start_mmss": "00:55", "end_mmss": "01:20"}))
        assert "Budget is 38k." in txt
        assert "00:55" in status_hint
    finally:
        db.close()


def test_audio_timeline_mapper_eliminates_vad_silence_and_reconnect_drift():
    import numpy as np
    from app.audio.echo_guard import EnergyVADGate
    from app.stt.base import AudioTimelineMapper

    mapper = AudioTimelineMapper(bytes_per_ms=32.0)
    gate = EnergyVADGate(threshold=0.01, hold_sec=0.2, pre_roll_chunks=5, chunk_duration_sec=0.04)
    loud = np.full(640, 0.1, dtype=np.float32)
    silent = np.zeros(640, dtype=np.float32)
    pcm = b"\x00\x01" * 640  # 1280 bytes = 40ms

    # 1. Speak from 0ms to 4000ms (100 chunks)
    for i in range(100):
        out, _ = gate.feed(loud, pcm, wav_start_ms=i * 40)
        for w_ms, b in out:
            mapper.record_sent(w_ms, len(b))

    # 2. Long silence from 4000ms to 40000ms (36 seconds dropped by VAD!)
    for i in range(100, 1000):
        out, _ = gate.feed(silent, pcm, wav_start_ms=i * 40)
        for w_ms, b in out:
            mapper.record_sent(w_ms, len(b))

    # 3. Speak again at 40000ms..44000ms; pre-roll starts at 39800ms (5*40=200ms earlier)
    stt_cursor_at_speech = None
    for i in range(1000, 1100):
        out, _ = gate.feed(loud, pcm, wav_start_ms=i * 40)
        for w_ms, b in out:
            if w_ms == 40000:
                stt_cursor_at_speech = int(round(mapper._sent_ms))
            mapper.record_sent(w_ms, len(b))

    assert stt_cursor_at_speech is not None
    # STT cursor only advanced ~4.4s (not 40s!), yet mapper recovers EXACT 40000ms WAV offset!
    assert stt_cursor_at_speech < 5000
    assert mapper.map_to_wav_ms(stt_cursor_at_speech) == 40000
    assert mapper.map_to_wav_ms(stt_cursor_at_speech + 2500) == 42500

    # 4. Simulate WS reconnect at WAV = 900,000ms (15:00)
    mapper.reset()
    for i in range(50):
        mapper.record_sent(900_000 + i * 40, len(pcm))
    assert mapper.map_to_wav_ms(1200) == 901_200


def test_soniox_websocket_auth_uses_header_only_without_payload_api_key(monkeypatch):
    import asyncio
    import json
    from app.stt import soniox as soniox_mod
    from app.stt.base import STTSessionConfig

    captured: list[dict] = []

    class FakeWS:
        def __init__(self, url: str, kwargs: dict):
            self.record = {"url": url, "kwargs": kwargs, "sent": []}
            captured.append(self.record)

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def send(self, data):
            self.record["sent"].append(data)

        async def recv(self):
            return json.dumps({"tokens": [], "finished": True})

        async def close(self):
            return None

        def __aiter__(self):
            return self

        async def __anext__(self):
            raise StopAsyncIteration

    def fake_connect(url: str, **kwargs):
        return FakeWS(url, kwargs)

    monkeypatch.setattr(soniox_mod.websockets, "connect", fake_connect)

    cfg = STTSessionConfig(
        api_key="  snx_test_secret_key  ",
        model="stt-rt-v6",
        channel="mic",
    )

    # 1. Verify test_soniox_connection sends Authorization header and omits api_key from first message
    res = asyncio.run(soniox_mod.test_soniox_connection(cfg))
    assert res["ok"] is True
    assert len(captured) == 1
    assert captured[0]["kwargs"]["additional_headers"] == {"Authorization": "Bearer snx_test_secret_key"}
    first_test_payload = json.loads(captured[0]["sent"][0])
    assert "api_key" not in first_test_payload
    assert first_test_payload["model"] == "stt-rt-v6"

    # 2. Verify SonioxRealtimeProvider sends Authorization header and omits api_key from init_payload
    async def run_realtime():
        provider = soniox_mod.SonioxRealtimeProvider()
        await provider.connect(cfg)
        await asyncio.wait_for(provider._connected_evt.wait(), timeout=2.0)
        await provider.close()

    asyncio.run(run_realtime())
    assert len(captured) >= 2
    rt_record = captured[1]
    assert rt_record["kwargs"]["additional_headers"] == {"Authorization": "Bearer snx_test_secret_key"}
    first_rt_payload = json.loads(rt_record["sent"][0])
    assert "api_key" not in first_rt_payload
    assert first_rt_payload["model"] == "stt-rt-v6"
