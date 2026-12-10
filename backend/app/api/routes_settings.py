"""Settings center, provider presets, one-click connectivity tests, and diagnostic logs."""

from __future__ import annotations

import asyncio
import os
from typing import Any, Literal

from fastapi import APIRouter
from pydantic import BaseModel

from app.config import (
    LLM_PROVIDER_PRESETS,
    STT_PROVIDER_PRESETS,
    LLMSlotConfig,
    is_masked_placeholder,
)
from app.deps import get_container
from app.logging_bus import log_bus
from app.stt.assemblyai import test_assemblyai_connection
from app.stt.base import STTSessionConfig
from app.stt.dashscope_asr import test_dashscope_asr_connection
from app.stt.soniox import test_soniox_connection

router = APIRouter(prefix="/api", tags=["settings"])


class TestLLMReq(BaseModel):
    slot_name: Literal["llm_refine", "llm_advisor", "llm_vision", "llm_audio"]
    override: dict[str, Any] | None = None


class TestSTTReq(BaseModel):
    override: dict[str, Any] | None = None


@router.get("/settings")
def api_get_settings():
    c = get_container()
    return {
        "settings": c.settings_mgr.to_masked_dict(),
        "llm_presets": LLM_PROVIDER_PRESETS,
        "stt_presets": STT_PROVIDER_PRESETS,
    }


@router.put("/settings")
def api_save_settings(payload: dict[str, Any]):
    c = get_container()
    c.settings_mgr.save(payload)
    return {"ok": True, "settings": c.settings_mgr.to_masked_dict()}


@router.post("/settings/test-llm")
async def api_test_llm(req: TestLLMReq):
    c = get_container()
    slot_override = None
    if req.override:
        base = c.settings_mgr.current.model_dump()[req.slot_name]
        merged = {**base, **{k: v for k, v in req.override.items() if k != "has_api_key"}}
        if isinstance(merged.get("api_key"), str) and is_masked_placeholder(merged["api_key"]):
            merged["api_key"] = base.get("api_key", "")
        slot_override = LLMSlotConfig.model_validate(merged)
    return await c.session_mgr.llm_router.test_slot(req.slot_name, slot_override=slot_override)


@router.post("/settings/test-stt")
async def api_test_stt(req: TestSTTReq):
    c = get_container()
    base = c.settings_mgr.current.stt.model_dump()
    if req.override:
        merged = {**base, **{k: v for k, v in req.override.items() if k != "has_api_key"}}
        if isinstance(merged.get("api_key"), str) and is_masked_placeholder(merged["api_key"]):
            merged["api_key"] = base.get("api_key", "")
    else:
        merged = base

    provider = merged.get("provider", "soniox")
    if provider == "mock":
        return {"ok": True, "latency_ms": 1, "message": "内置模拟彩排源就绪（零费用本地运行）"}

    cfg = STTSessionConfig(
        api_key=merged.get("api_key", ""),
        model=merged.get("rt_model", "stt-rt-v6"),
        ws_url_override=merged.get("ws_url_override", ""),
        proxy_url=c.settings_mgr.current.proxy_url,
    )
    if provider == "assemblyai":
        return await test_assemblyai_connection(cfg)
    if provider == "dashscope":
        return await test_dashscope_asr_connection(cfg)
    return await test_soniox_connection(cfg)


@router.get("/debug/logs")
def api_get_debug_logs(limit: int = 200, level: str | None = None):
    return {"logs": log_bus.recent(limit=limit, level=level)}


@router.post("/debug/logs/clear")
def api_clear_debug_logs():
    log_bus.clear()
    return {"ok": True}


@router.post("/system/shutdown")
async def api_shutdown_system():
    """Gracefully stop active recordings, flush SQLite/WAV, and terminate the local backend process."""
    c = get_container()

    async def _delayed_exit():
        await asyncio.sleep(0.35)
        try:
            await c.session_mgr.shutdown()
            c.db.close()
        except Exception:
            pass
        os._exit(0)

    asyncio.create_task(_delayed_exit())
    return {"ok": True}
