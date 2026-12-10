"""Settings center, provider presets, one-click connectivity tests, and diagnostic logs."""

from __future__ import annotations

import asyncio
import os
from typing import Any, Literal
from urllib.parse import urlparse

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, ValidationError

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
    proxy_url: str | None = None


class TestSTTReq(BaseModel):
    override: dict[str, Any] | None = None
    proxy_url: str | None = None


@router.get("/settings")
def api_get_settings():
    c = get_container()
    return {
        "settings": c.settings_mgr.to_masked_dict(),
        "llm_presets": LLM_PROVIDER_PRESETS,
        "stt_presets": STT_PROVIDER_PRESETS,
    }


def _same_host(url_a: str, url_b: str) -> bool:
    ha = (urlparse((url_a or "").strip()).hostname or "").lower()
    hb = (urlparse((url_b or "").strip()).hostname or "").lower()
    return ha == hb


@router.put("/settings")
def api_save_settings(payload: dict[str, Any]):
    c = get_container()
    try:
        c.settings_mgr.save(payload)
    except ValidationError as exc:
        raise HTTPException(status_code=422, detail=f"配置参数格式不正确：{exc.errors()[0].get('msg', str(exc))}")
    return {"ok": True, "settings": c.settings_mgr.to_masked_dict()}


@router.post("/settings/test-llm")
async def api_test_llm(req: TestLLMReq):
    c = get_container()
    slot_override = None
    if req.override:
        all_cur = c.settings_mgr.current.model_dump()
        base = all_cur[req.slot_name]
        clone_src = req.override.get("clone_key_from")
        merged = {
            **base,
            **{k: v for k, v in req.override.items() if k not in ("has_api_key", "clone_key_from")},
        }
        if isinstance(merged.get("api_key"), str) and is_masked_placeholder(merged["api_key"]):
            if clone_src in ("llm_refine", "llm_advisor", "llm_vision", "llm_audio"):
                src_cfg = all_cur[clone_src]
                if _same_host(merged.get("base_url", ""), src_cfg.get("base_url", "")):
                    merged["api_key"] = src_cfg.get("api_key", "")
                else:
                    merged["api_key"] = ""
            elif _same_host(merged.get("base_url", ""), base.get("base_url", "")):
                merged["api_key"] = base.get("api_key", "")
            else:
                merged["api_key"] = ""
        try:
            slot_override = LLMSlotConfig.model_validate(merged)
        except ValidationError as exc:
            raise HTTPException(status_code=422, detail=f"槽位参数无效：{exc}")
    return await c.session_mgr.llm_router.test_slot(
        req.slot_name, slot_override=slot_override, proxy_override=req.proxy_url
    )


@router.post("/settings/test-stt")
async def api_test_stt(req: TestSTTReq):
    c = get_container()
    base = c.settings_mgr.current.stt.model_dump()
    if req.override:
        merged = {**base, **{k: v for k, v in req.override.items() if k != "has_api_key"}}
        if isinstance(merged.get("api_key"), str) and is_masked_placeholder(merged["api_key"]):
            same_provider = (merged.get("provider") or base.get("provider")) == base.get("provider")
            same_host = _same_host(merged.get("ws_url_override", ""), base.get("ws_url_override", ""))
            if same_provider and same_host:
                merged["api_key"] = base.get("api_key", "")
            else:
                merged["api_key"] = ""
    else:
        merged = base

    provider = merged.get("provider", "soniox")
    if provider == "mock":
        return {"ok": True, "latency_ms": 1, "message": "内置模拟彩排源就绪（零费用本地运行）"}

    effective_proxy = req.proxy_url if req.proxy_url is not None else c.settings_mgr.current.proxy_url
    cfg = STTSessionConfig(
        api_key=merged.get("api_key", ""),
        model=merged.get("rt_model", "stt-rt-v6"),
        ws_url_override=merged.get("ws_url_override", ""),
        proxy_url=effective_proxy,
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
async def api_shutdown_system(x_parlance_control: str | None = Header(default=None)):
    """Gracefully stop active recordings, flush SQLite/WAV, and terminate the local backend process."""
    if x_parlance_control != "1":
        raise HTTPException(status_code=403, detail="缺少本地控制校验头")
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
