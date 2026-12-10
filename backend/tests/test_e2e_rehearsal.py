"""End-to-end backend rehearsal verification covering all 6 acceptance criteria."""

import time
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import SettingsManager
from app.db.database import Database
from app.deps import AppContainer, set_container
from app.main import create_app


def test_e2e_rehearsal_full_acceptance_flow(tmp_path: Path):
    db_path = tmp_path / "e2e.db"
    settings_path = tmp_path / "settings.json"
    db = Database(db_path)
    sm = SettingsManager(settings_path)
    container = AppContainer(db=db, sm=sm)
    set_container(container)

    app = create_app()
    with TestClient(app) as client:
        # 1. Create meeting and upload a markdown background doc
        r_m = client.post("/api/meetings", json={"title": "端到端彩排测试"})
        assert r_m.status_code == 200
        mid = r_m.json()["meeting"]["id"]

        r_up = client.post(
            f"/api/meetings/{mid}/docs/upload",
            files={"file": ("exp_report.md", b"# Experiment Report\nPage 3: 32K INT4 KV Cache recall is 98.2%.", "text/markdown")},
        )
        assert r_up.status_code == 200
        assert r_up.json()["chunks_indexed"] >= 1

        # 2. Run fast built-in rehearsal (4 speakers + homophone accent errors + advisor + digest)
        r_reh = client.post(f"/api/meetings/{mid}/rehearsal/start?fast=true")
        assert r_reh.status_code == 200

        # Poll via HTTP until rehearsal completes & all 6 utterances finish Stage-2 refinement
        snap = {}
        deadline = time.monotonic() + 20.0
        while time.monotonic() < deadline:
            snap = client.get(f"/api/meetings/{mid}").json()
            utts_cur = snap.get("utterances", [])
            if (
                snap["meeting"]["status"] == "ended"
                and len(utts_cur) == 6
                and all(u["status"] == "refined" for u in utts_cur)
                and snap.get("latest_digest") is not None
            ):
                break
            time.sleep(0.2)
        # Criterion 1: 4+ speakers separated (Speaker 1/2/3/4 + 我)
        assert len(snap["speakers"]) >= 5
        first_expert = next(s for s in snap["speakers"] if s["raw_label"] == "1")
        r_rename = client.patch(
            f"/api/speakers/{first_expert['id']}",
            json={"display_name": "Prof. Miller", "role": "expert"},
        )
        assert r_rename.status_code == 200
        assert r_rename.json()["speaker"]["display_name"] == "Prof. Miller"

        # Criterion 2 & 3: Permanent bilingual timeline + homophone correction + natural translation
        utts = snap["utterances"]
        assert len(utts) == 6
        corrected_utts = [u for u in utts if u["has_correction"]]
        assert len(corrected_utts) >= 3
        for u in utts:
            assert u["raw_asr_text"]
            assert u["corrected_text"]
            assert u["semantic_translation"]
            assert u["status"] == "refined"

        # Single-utterance audio slice playback & audio re-listen verification
        target_uid = corrected_utts[0]["id"]
        r_wav = client.get(f"/api/utterances/{target_uid}/audio")
        assert r_wav.status_code == 200
        assert r_wav.content[:4] == b"RIFF"

        r_relisten = client.post(f"/api/utterances/{target_uid}/relisten")
        assert r_relisten.status_code == 200
        assert r_relisten.json()["utterance"]["audio_verified"] is True

        # Criterion 4: Advisor card with 2-part per-event structure (logic chain + 0..N bilingual questions)
        assert len(snap["advisor_cards"]) >= 1
        card = snap["advisor_cards"][0]
        assert card["insight_zh"]
        all_qs = list(card.get("questions") or [])
        for sec in card.get("sections") or []:
            all_qs.extend(sec.get("questions") or [])
        assert len(all_qs) >= 1
        assert all_qs[0]["speakable_en"]

        # Criterion 5: Always-on Copilot Chat recalls context & answers
        r_chat = client.post(
            f"/api/meetings/{mid}/chat",
            json={"content": "他刚才提到的 KV Cache 量化跟我们背景实验 98.2% 冲突吗？"},
        )
        assert r_chat.status_code == 200
        assert "98.2%" in r_chat.text or "KV" in r_chat.text

        # Criterion 6: Review generation & Markdown / JSON export
        r_rev = client.post(f"/api/meetings/{mid}/review/generate")
        assert r_rev.status_code == 200
        assert "## 1." in r_rev.json()["review_markdown"]

        r_md = client.get(f"/api/meetings/{mid}/export?format=md")
        assert r_md.status_code == 200
        assert "Prof. Miller" in r_md.text
        assert "LoRA" in r_md.text

        r_js = client.get(f"/api/meetings/{mid}/export?format=json")
        assert r_js.status_code == 200
        assert "utterances" in r_js.text

    # Re-open SQLite to prove crash/restart 100% persistence
    db2 = Database(db_path)
    from app.db.repository import MeetingRepository
    snap_after = MeetingRepository(db2).get_meeting_snapshot(mid)
    assert snap_after is not None
    assert len(snap_after["utterances"]) == 6
    assert any(s["display_name"] == "Prof. Miller" for s in snap_after["speakers"])
    db2.close()
