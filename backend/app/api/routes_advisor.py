"""Advisor cards, Live Digest, streaming copilot chat, and post-meeting review/export routes."""

from __future__ import annotations

import asyncio
import json
from urllib.parse import quote

from fastapi import APIRouter, HTTPException, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel

from app.audio.exporter import export_meeting_audio
from app.deps import get_container

router = APIRouter(prefix="/api", tags=["advisor"])


class TriggerAdvisorReq(BaseModel):
    trigger_type: str = "manual"
    utterance_ids: list[str] | None = None
    action_hint: str = ""


class ChatReq(BaseModel):
    content: str
    image_path: str = ""
    quoted_utterance_id: str = ""


@router.post("/meetings/{meeting_id}/advisor/trigger")
async def api_trigger_advisor(meeting_id: str, req: TriggerAdvisorReq):
    c = get_container()
    if not c.repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")
    try:
        card = await c.session_mgr.advisor.generate_advisor_card(
            meeting_id,
            trigger_type=req.trigger_type,
            utterance_ids=req.utterance_ids,
            action_hint=req.action_hint,
        )
        return {"card": card}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"参谋分析失败：{exc}")


@router.post("/meetings/{meeting_id}/digest/refresh")
async def api_refresh_digest(meeting_id: str):
    c = get_container()
    if not c.repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")
    try:
        digest = await c.session_mgr.advisor.refresh_live_digest(meeting_id)
        return {"digest": digest}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"刷新会议脉络失败：{exc}")


@router.post("/meetings/{meeting_id}/chat")
async def api_stream_chat(meeting_id: str, req: ChatReq):
    c = get_container()
    if not c.repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")
    if not req.content.strip() and not req.image_path:
        raise HTTPException(status_code=400, detail="消息内容不能为空")

    async def event_gen():
        try:
            async for evt in c.session_mgr.advisor.stream_copilot_chat(
                meeting_id,
                req.content.strip() or "请帮我解读这张截图并结合当前会议给出 2 个高质量英文追问。",
                image_path=req.image_path,
                quoted_utterance_id=req.quoted_utterance_id,
            ):
                yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
        except Exception as exc:
            yield f"data: {json.dumps({'type': 'error', 'message': str(exc)}, ensure_ascii=False)}\n\n"

    return StreamingResponse(event_gen(), media_type="text/event-stream")


@router.post("/meetings/{meeting_id}/review/generate")
async def api_generate_review(meeting_id: str):
    c = get_container()
    if not c.repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")
    try:
        md = await c.session_mgr.reviewer.generate_review(meeting_id)
        return {"review_markdown": md}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"生成深度复盘失败：{exc}")


@router.post("/meetings/{meeting_id}/review/stream")
async def api_stream_review(meeting_id: str):
    c = get_container()
    if not c.repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")

    async def event_gen():
        try:
            async for evt in c.session_mgr.reviewer.stream_review(meeting_id):
                yield f"data: {json.dumps(evt, ensure_ascii=False)}\n\n"
        except Exception as exc:
            yield f"data: {json.dumps({'type': 'error', 'message': f'生成复盘失败：{exc}'}, ensure_ascii=False)}\n\n"

    return StreamingResponse(event_gen(), media_type="text/event-stream")


@router.get("/meetings/{meeting_id}/export")
def api_export_meeting(meeting_id: str, format: str = "md"):
    c = get_container()
    m = c.repo.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="会议不存在")
    safe_title = (m["title"] or "meeting").replace("/", "_").replace("\\", "_")[:48]
    if format.lower() == "json":
        content = c.session_mgr.reviewer.export_json(meeting_id)
        filename = quote(f"{safe_title}.json")
        return Response(
            content=content,
            media_type="application/json; charset=utf-8",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
        )
    content = c.session_mgr.reviewer.export_markdown(meeting_id)
    filename = quote(f"{safe_title}.md")
    return Response(
        content=content,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


@router.get("/meetings/{meeting_id}/export/audio")
async def api_export_meeting_audio(meeting_id: str):
    c = get_container()
    m = c.repo.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="会议不存在")
    res = await asyncio.to_thread(export_meeting_audio, c.repo, meeting_id, prefer_mp3=True)
    if not res:
        raise HTTPException(status_code=404, detail="本场会议暂无可导出的本地录音")
    audio_bytes, ext, media_type = res
    safe_title = (m["title"] or "meeting").replace("/", "_").replace("\\", "_")[:48]
    filename = quote(f"{safe_title}_完整录音.{ext}")
    return Response(
        content=audio_bytes,
        media_type=media_type,
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


@router.post("/meetings/{meeting_id}/export/archive")
async def api_export_meeting_archive(meeting_id: str, regenerate_summary: bool = False):
    c = get_container()
    m = c.repo.get_meeting(meeting_id)
    if not m:
        raise HTTPException(status_code=404, detail="会议不存在")
    try:
        if regenerate_summary:
            await c.session_mgr.reviewer.generate_review(meeting_id)
        zip_bytes, zip_name = await c.session_mgr.reviewer.export_archive_zip(
            meeting_id, ensure_ai_summary=True
        )
        encoded = quote(zip_name)
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"},
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"打包导出失败：{exc}")
