"""Meetings, audio recording, speakers, utterances, and single-utterance audio relisten routes."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, File, HTTPException, Response, UploadFile
from pydantic import BaseModel

from app.audio.devices import list_audio_devices
from app.audio.recorder import slice_meeting_audio_wav
from app.deps import get_container

router = APIRouter(prefix="/api", tags=["meetings"])


class CreateMeetingReq(BaseModel):
    title: str = ""
    topic: str = ""
    domain: str = ""
    goal: str = ""
    user_stance: str = ""
    audio_mode: Literal["mic", "system", "dual"] = "dual"
    echo_guard_enabled: bool = False


class UpdateMeetingReq(BaseModel):
    title: str | None = None
    topic: str | None = None
    domain: str | None = None
    goal: str | None = None
    user_stance: str | None = None
    background_summary: str | None = None
    audio_mode: Literal["mic", "system", "dual"] | None = None
    echo_guard_enabled: bool | None = None


class StartRecordingReq(BaseModel):
    mode: Literal["mic", "system", "dual"] = "dual"
    mic_device_index: int | None = None
    system_device_index: int | None = None
    echo_guard_enabled: bool = False


class EchoGuardReq(BaseModel):
    enabled: bool


class UpdateSpeakerReq(BaseModel):
    display_name: str | None = None
    role: Literal["expert", "self", "team", "other"] | None = None
    color_token: str | None = None


class MergeSpeakerReq(BaseModel):
    target_speaker_id: str


class UpdateUtteranceReq(BaseModel):
    speaker_id: str | None = None
    corrected_text: str | None = None
    semantic_translation: str | None = None
    is_starred: bool | None = None


@router.get("/audio/devices")
def api_list_audio_devices():
    return list_audio_devices()


@router.get("/meetings")
def api_list_meetings():
    return {"meetings": get_container().repo.list_meetings()}


@router.post("/meetings")
def api_create_meeting(req: CreateMeetingReq):
    m = get_container().repo.create_meeting(
        title=req.title,
        topic=req.topic,
        domain=req.domain,
        goal=req.goal,
        user_stance=req.user_stance,
        audio_mode=req.audio_mode,
        echo_guard_enabled=req.echo_guard_enabled,
    )
    return {"meeting": m}


@router.get("/meetings/{meeting_id}")
def api_get_meeting_snapshot(meeting_id: str):
    snap = get_container().repo.get_meeting_snapshot(meeting_id)
    if not snap:
        raise HTTPException(status_code=404, detail="会议不存在")
    return snap


@router.patch("/meetings/{meeting_id}")
async def api_update_meeting(meeting_id: str, req: UpdateMeetingReq):
    c = get_container()
    m = c.repo.update_meeting(meeting_id, **req.model_dump(exclude_none=True))
    if not m:
        raise HTTPException(status_code=404, detail="会议不存在")
    if req.echo_guard_enabled is not None:
        c.session_mgr.set_echo_guard(meeting_id, req.echo_guard_enabled)
    await c.session_mgr.broadcast(meeting_id, {"type": "meeting_updated", "meeting": m})
    return {"meeting": m}


@router.delete("/meetings/{meeting_id}")
async def api_delete_meeting(meeting_id: str):
    import shutil
    from app.config import RECORDINGS_DIR, UPLOADS_DIR

    c = get_container()
    await c.session_mgr.cancel_meeting_tasks(meeting_id)
    c.repo.delete_meeting(meeting_id)
    for base in (RECORDINGS_DIR, UPLOADS_DIR):
        target = (base / meeting_id).resolve()
        if target.is_relative_to(base.resolve()) and target.is_dir():
            shutil.rmtree(target, ignore_errors=True)
    return {"ok": True}


@router.post("/meetings/{meeting_id}/recording/start")
async def api_start_recording(meeting_id: str, req: StartRecordingReq):
    c = get_container()
    if not c.repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")
    try:
        res = await c.session_mgr.start_recording(
            meeting_id,
            mode=req.mode,
            mic_device_index=req.mic_device_index,
            system_device_index=req.system_device_index,
            echo_guard_enabled=req.echo_guard_enabled,
        )
        m = c.repo.get_meeting(meeting_id)
        await c.session_mgr.broadcast(meeting_id, {"type": "meeting_updated", "meeting": m})
        return {"ok": True, "meeting": m, **res}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/meetings/{meeting_id}/recording/pause")
async def api_pause_recording(meeting_id: str):
    c = get_container()
    if not c.repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")
    await c.session_mgr.pause_recording(meeting_id)
    m = c.repo.get_meeting(meeting_id)
    await c.session_mgr.broadcast(meeting_id, {"type": "meeting_updated", "meeting": m})
    return {"ok": True, "meeting": m}


@router.post("/meetings/{meeting_id}/recording/resume")
async def api_resume_recording(meeting_id: str):
    c = get_container()
    if not c.repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")
    try:
        await c.session_mgr.resume_recording(meeting_id)
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    m = c.repo.get_meeting(meeting_id)
    await c.session_mgr.broadcast(meeting_id, {"type": "meeting_updated", "meeting": m})
    return {"ok": True, "meeting": m}


@router.post("/meetings/{meeting_id}/recording/stop")
async def api_stop_recording(meeting_id: str):
    c = get_container()
    if not c.repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")
    await c.session_mgr.stop_recording(meeting_id)
    m = c.repo.get_meeting(meeting_id)
    await c.session_mgr.broadcast(meeting_id, {"type": "meeting_updated", "meeting": m})
    return {"ok": True, "meeting": m}


@router.post("/meetings/{meeting_id}/recording/echo-guard")
async def api_toggle_echo_guard(meeting_id: str, req: EchoGuardReq):
    c = get_container()
    if not c.repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")
    c.session_mgr.set_echo_guard(meeting_id, req.enabled)
    m = c.repo.get_meeting(meeting_id)
    await c.session_mgr.broadcast(meeting_id, {"type": "meeting_updated", "meeting": m})
    return {"ok": True, "echo_guard_enabled": req.enabled}


@router.patch("/speakers/{speaker_id}")
async def api_update_speaker(speaker_id: str, req: UpdateSpeakerReq):
    c = get_container()
    sp = c.repo.update_speaker(
        speaker_id,
        display_name=req.display_name,
        role=req.role,
        color_token=req.color_token,
    )
    if not sp:
        raise HTTPException(status_code=404, detail="说话人不存在")
    await c.session_mgr.broadcast(sp["meeting_id"], {"type": "speaker_updated", "speaker": sp})
    return {"speaker": sp}


@router.post("/speakers/{speaker_id}/merge")
async def api_merge_speaker(speaker_id: str, req: MergeSpeakerReq):
    c = get_container()
    src = c.repo.get_speaker(speaker_id)
    if not src:
        raise HTTPException(status_code=404, detail="待合并的说话人不存在")
    meeting_id = src["meeting_id"]
    old_channel = src.get("channel") or "system"
    old_raw_label = src.get("raw_label") or ""
    merged = c.repo.merge_speaker(speaker_id, req.target_speaker_id)
    if not merged:
        raise HTTPException(status_code=400, detail="目标说话人无效")
    c.session_mgr.notify_speaker_merged(meeting_id, old_channel, old_raw_label, req.target_speaker_id)
    snap = c.repo.get_meeting_snapshot(meeting_id)
    if snap:
        await c.session_mgr.broadcast(meeting_id, {"type": "state_sync", "snapshot": snap})
    return {"ok": True, "speaker": merged, "snapshot": snap}


@router.patch("/utterances/{utterance_id}")
async def api_update_utterance(utterance_id: str, req: UpdateUtteranceReq):
    c = get_container()
    fields = req.model_dump(exclude_none=True)
    if "corrected_text" in fields or "semantic_translation" in fields:
        fields["user_edited"] = True
    utt = c.repo.update_utterance(utterance_id, **fields)
    if not utt:
        raise HTTPException(status_code=404, detail="发言记录不存在")
    await c.session_mgr.broadcast(utt["meeting_id"], {"type": "utterance_updated", "utterance": utt})
    return {"utterance": utt}


@router.post("/utterances/{utterance_id}/retry-refine")
async def api_retry_refine(utterance_id: str):
    c = get_container()
    utt = c.repo.get_utterance(utterance_id)
    if not utt:
        raise HTTPException(status_code=404, detail="发言记录不存在")
    updated = await c.session_mgr.refiner.refine_now(
        utt["meeting_id"], utterance_id, force_overwrite_verified=True
    )
    return {"utterance": updated}


@router.post("/utterances/{utterance_id}/relisten")
async def api_relisten_utterance(utterance_id: str):
    c = get_container()
    utt = c.repo.get_utterance(utterance_id)
    if not utt:
        raise HTTPException(status_code=404, detail="发言记录不存在")
    try:
        updated = await c.session_mgr.relistener.relisten_utterance(utt["meeting_id"], utterance_id)
        return {"utterance": updated}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/utterances/{utterance_id}/audio")
def api_get_utterance_audio(utterance_id: str):
    """Stream exact local WAV slice for in-UI playback verification."""
    c = get_container()
    utt = c.repo.get_utterance(utterance_id)
    if not utt:
        raise HTTPException(status_code=404, detail="发言记录不存在")
    # Flush live WAV header first so utterances from the last 5 seconds play cleanly without 404
    c.session_mgr.flush_active_audio(utt["meeting_id"])
    wav_bytes = slice_meeting_audio_wav(
        c.repo,
        meeting_id=utt["meeting_id"],
        channel=utt["channel"],
        start_ms=int(utt["start_ms"]),
        end_ms=int(utt["end_ms"]),
        padding_ms=600,
    )
    if not wav_bytes:
        raise HTTPException(status_code=404, detail="未找到该句对应的本地音频片段")
    return Response(content=wav_bytes, media_type="audio/wav")


@router.post("/meetings/{meeting_id}/rehearsal/start")
async def api_start_rehearsal(meeting_id: str, fast: bool = False):
    c = get_container()
    if not c.repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")
    res = await c.session_mgr.start_mock_rehearsal(meeting_id, fast=fast)
    snap = c.repo.get_meeting_snapshot(meeting_id)
    if snap:
        await c.session_mgr.broadcast(meeting_id, {"type": "meeting_updated", "meeting": snap["meeting"]})
    return {**res, "snapshot": snap}


@router.post("/meetings/{meeting_id}/import-audio")
async def api_import_audio(meeting_id: str, file: UploadFile = File(...)):
    c = get_container()
    if not c.repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")
    suffix = Path(file.filename or "audio.wav").suffix or ".wav"
    max_audio_bytes = 300 * 1024 * 1024
    total_written = 0
    with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tf:
        tmp_path = Path(tf.name)
        while True:
            chunk = await file.read(1024 * 1024)
            if not chunk:
                break
            total_written += len(chunk)
            if total_written > max_audio_bytes:
                tf.close()
                tmp_path.unlink(missing_ok=True)
                raise HTTPException(status_code=400, detail="导入音频文件超过 300MB 限制")
            tf.write(chunk)
    try:
        res = await c.session_mgr.import_audio_file(meeting_id, tmp_path)
        return {"ok": True, **res}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    finally:
        tmp_path.unlink(missing_ok=True)
