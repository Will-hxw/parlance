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
