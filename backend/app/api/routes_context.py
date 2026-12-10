"""Context Hub routes: document upload, clipboard image paste, AI cold-start extraction, and glossary."""

from __future__ import annotations

import asyncio
import base64
import re
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel

from app.config import UPLOADS_DIR
from app.context.parser import (
    MAX_DOC_BYTES,
    MAX_IMAGE_BYTES,
    analyze_image_with_vision,
    chunk_text_with_overlap,
    ingest_uploaded_file,
    save_and_resize_image,
    summarize_uploaded_doc_silently,
)
from app.deps import get_container
from app.pipeline.prompts import ExtractContextSchema, build_extract_context_messages

router = APIRouter(prefix="/api", tags=["context"])


class PasteImageReq(BaseModel):
    data_uri: str
    filename: str = "screenshot.png"
    add_to_context: bool = False


class AddGlossaryReq(BaseModel):
    source_term: str
    target_term: str = ""
    note: str = ""


class BatchGlossaryReq(BaseModel):
    raw_lines: str


class UpdateGlossaryReq(BaseModel):
    source_term: str | None = None
    target_term: str | None = None
    note: str | None = None
    enabled: bool | None = None


class ApplyExtractedContextReq(BaseModel):
    background_summary: str
    domain: str = ""
    glossary: list[dict] = []


class ImportContextGlossaryItem(BaseModel):
    source_term: str
    target_term: str = ""
    note: str = ""
    enabled: bool = True


class ImportContextJsonReq(BaseModel):
    title: str | None = None
    topic: str | None = None
    domain: str | None = None
    goal: str | None = None
    user_stance: str | None = None
    background_summary: str | None = None
    glossary: list[ImportContextGlossaryItem] = []


@router.post("/meetings/{meeting_id}/docs/upload")
async def api_upload_doc(meeting_id: str, file: UploadFile = File(...)):
    c = get_container()
    if not c.repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")
    # Stream read with strict 30MB cap so huge files cannot OOM the process
    buf = bytearray()
    while True:
        chunk = await file.read(1024 * 1024)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > MAX_DOC_BYTES:
            raise HTTPException(status_code=400, detail="文档体积超过 30MB 限制")
    raw = bytes(buf)
    filename = file.filename or "document.txt"
    try:
        parsed = await ingest_uploaded_file(
            meeting_id=meeting_id,
            filename=filename,
            raw_bytes=raw,
            llm_router=c.session_mgr.llm_router,
        )
        silent_summary = await summarize_uploaded_doc_silently(
            c.session_mgr.llm_router, filename, parsed.raw_text
        )
        doc = c.repo.create_context_doc(
            meeting_id=meeting_id,
            filename=filename,
            doc_type=parsed.doc_type,
            file_path=str(parsed.file_path),
            thumb_path=parsed.thumb_path,
            file_size_bytes=parsed.file_size_bytes,
            raw_text=parsed.raw_text,
            ai_summary=silent_summary,
            parse_status="ready",
        )
        c.repo.replace_doc_chunks(meeting_id, doc["id"], parsed.chunks)
        return {"doc": doc, "chunks_indexed": len(parsed.chunks)}
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/meetings/{meeting_id}/docs/paste-image")
async def api_paste_image(meeting_id: str, req: PasteImageReq):
    """Handle Ctrl+V screenshot paste: save compressed image + thumbnail, optionally add to Context Hub."""
    c = get_container()
    if not c.repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")
    raw_b64 = req.data_uri.split(";base64,", 1)[-1]
    try:
        raw_bytes = base64.b64decode(raw_b64)
        if len(raw_bytes) > MAX_IMAGE_BYTES:
            raise ValueError("单张图片大小不能超过 10MB")
        main_path, thumb_path, data_uri = await asyncio.to_thread(
            save_and_resize_image, raw_bytes, meeting_id, req.filename
        )
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"图片处理失败：{exc}")

    doc = None
    if req.add_to_context:
        parse_status = "ready"
        err_msg = ""
        try:
            parsed_text = await analyze_image_with_vision(
                c.session_mgr.llm_router, data_uri, hint=f"会中粘贴的 PPT/截图：{req.filename}"
            )
        except Exception as exc:
            parsed_text = ""
            parse_status = "failed"
            err_msg = f"视觉解析失败：{str(exc)[:180]}"
        doc = c.repo.create_context_doc(
            meeting_id=meeting_id,
            filename=req.filename,
            doc_type="image",
            file_path=str(main_path),
            thumb_path=str(thumb_path),
            file_size_bytes=len(raw_bytes),
            raw_text=parsed_text,
            ai_summary=parsed_text,
            parse_status=parse_status,
            error_message=err_msg,
        )
        if parsed_text:
            chunks = chunk_text_with_overlap([(f"截屏:{req.filename}", parsed_text)])
            c.repo.replace_doc_chunks(meeting_id, doc["id"], chunks)

    rel_main = main_path.relative_to(UPLOADS_DIR).as_posix()
    rel_thumb = thumb_path.relative_to(UPLOADS_DIR).as_posix()
    return {
        "image_path": str(main_path),
        "image_url": f"/api/uploads/{rel_main}",
        "thumb_url": f"/api/uploads/{rel_thumb}",
        "doc": doc,
    }


@router.get("/uploads/{file_subpath:path}")
def api_serve_upload(file_subpath: str):
    """Safely serve locally uploaded thumbnails & pasted screenshots."""
    base = UPLOADS_DIR.resolve()
    full = (base / file_subpath).resolve()
    if not full.is_relative_to(base) or not full.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")
    return FileResponse(full)


@router.delete("/docs/{doc_id}")
def api_delete_doc(doc_id: str):
    c = get_container()
    doc = c.repo.get_doc(doc_id) if hasattr(c.repo, "get_doc") else None
    c.repo.delete_doc(doc_id)
    if doc:
        base = UPLOADS_DIR.resolve()
        for key in ("file_path", "thumb_path"):
            p_str = doc.get(key) or ""
            if p_str:
                try:
                    fp = Path(p_str).resolve()
                    if fp.is_relative_to(base) and fp.is_file():
                        fp.unlink(missing_ok=True)
                except Exception:
                    pass
    return {"ok": True}


@router.post("/meetings/{meeting_id}/context/extract")
async def api_extract_context(meeting_id: str):
    """AI one-click extraction of meeting background summary + candidate glossary from uploaded docs."""
    c = get_container()
    meeting = c.repo.get_meeting(meeting_id)
    if not meeting:
        raise HTTPException(status_code=404, detail="会议不存在")
    docs = c.repo.list_docs(meeting_id)
    if not docs:
        raise HTTPException(status_code=400, detail="请先上传至少一份会议文档或图片")

    per_doc_budget = max(1200, 28000 // max(1, len(docs)))
    combined = "\n\n".join(
        f"=== 文档：《{d['filename']}》 ===\n{((d.get('ai_summary') or d.get('raw_text') or '').strip())[:per_doc_budget]}"
        for d in docs
    )
    slot = c.session_mgr.llm_router.get_slot("llm_advisor")
    if not slot.api_key.strip():
        # Lightweight heuristic extraction if LLM Key not set yet
        terms = list(dict.fromkeys(re.findall(r"\b[A-Z][A-Za-z0-9\-]{2,18}\b", combined)))[:15]
        return {
            "background_summary": combined[:500].strip(),
            "domain": meeting.get("domain") or "专业讨论",
            "glossary": [{"source_term": t, "target_term": "", "note": "自动候选词"} for t in terms],
        }

    messages = build_extract_context_messages(
        title=meeting.get("title", ""),
        topic=meeting.get("topic", ""),
        goal=meeting.get("goal", ""),
        docs_combined=combined,
    )
    try:
        parsed, resp = await c.session_mgr.llm_router.complete_structured(
            "llm_advisor", messages, ExtractContextSchema, reasoning_effort="disabled"
        )
        c.repo.add_meeting_cost(meeting_id, resp.usage.estimated_cost_usd)
        return parsed.model_dump()
    except Exception as exc:
        raise HTTPException(status_code=400, detail=f"AI 提炼失败：{exc}")


@router.post("/meetings/{meeting_id}/context/apply-extracted")
async def api_apply_extracted_context(meeting_id: str, req: ApplyExtractedContextReq):
    c = get_container()
    if not c.repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")
    m = c.repo.update_meeting(
        meeting_id,
        background_summary=req.background_summary.strip(),
        domain=req.domain.strip() or None,
    )
    added = []
    for item in req.glossary:
        src = str(item.get("source_term", "")).strip()
        if not src:
            continue
        added.append(
            c.repo.add_glossary_term(
                meeting_id,
                source_term=src,
                target_term=str(item.get("target_term", "")),
                note=str(item.get("note", "")),
                source="ai_extracted",
            )
        )
    if m:
        await c.session_mgr.broadcast(meeting_id, {"type": "meeting_updated", "meeting": m})
    return {"meeting": m, "glossary": c.repo.list_glossary(meeting_id)}


@router.post("/meetings/{meeting_id}/context/import-json")
async def api_import_context_json(meeting_id: str, req: ImportContextJsonReq):
    """Atomic lossless import of meeting metadata + structured glossary JSON (no lossy delimiter splitting)."""
    c = get_container()
    if not c.repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")

    update_fields: dict[str, str] = {}
    for k in ("title", "topic", "domain", "goal", "user_stance", "background_summary"):
        val = getattr(req, k)
        if val is not None:
            cleaned = val.strip()
            if k == "title" and not cleaned:
                continue
            update_fields[k] = cleaned

    added_count = 0
    with c.db.transaction():
        m = c.repo.update_meeting(meeting_id, **update_fields) if update_fields else c.repo.get_meeting(meeting_id)
        for item in req.glossary:
            src = item.source_term.strip()
            if not src:
                continue
            c.repo.add_glossary_term(
                meeting_id,
                source_term=src,
                target_term=item.target_term.strip(),
                note=item.note.strip(),
                source="manual",
                enabled=item.enabled,
            )
            added_count += 1

    if m:
        await c.session_mgr.broadcast(meeting_id, {"type": "meeting_updated", "meeting": m})
    return {
        "meeting": m,
        "glossary": c.repo.list_glossary(meeting_id),
        "added_glossary_count": added_count,
    }


@router.get("/meetings/{meeting_id}/glossary")
def api_list_glossary(meeting_id: str):
    return {"glossary": get_container().repo.list_glossary(meeting_id)}


@router.post("/meetings/{meeting_id}/glossary")
def api_add_glossary(meeting_id: str, req: AddGlossaryReq):
    if not req.source_term.strip():
        raise HTTPException(status_code=400, detail="术语原文不能为空")
    repo = get_container().repo
    if not repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")
    term = repo.add_glossary_term(
        meeting_id, req.source_term, req.target_term, req.note, source="manual"
    )
    return {"term": term}


@router.post("/meetings/{meeting_id}/glossary/batch")
def api_batch_add_glossary(meeting_id: str, req: BatchGlossaryReq):
    """Parse pasted lines like 'LoRA | 低秩微调 | 参数高效微调' or 'LoRA=低秩微调'."""
    repo = get_container().repo
    if not repo.get_meeting(meeting_id):
        raise HTTPException(status_code=404, detail="会议不存在")
    added = []
    for raw_line in req.raw_lines.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = [p.strip() for p in re.split(r"[|｜=\t，,]", line, maxsplit=2)]
        src = parts[0] if len(parts) > 0 else ""
        tgt = parts[1] if len(parts) > 1 else ""
        note = parts[2] if len(parts) > 2 else ""
        if src:
            added.append(repo.add_glossary_term(meeting_id, src, tgt, note, source="manual"))
    return {"added_count": len(added), "glossary": repo.list_glossary(meeting_id)}


@router.patch("/glossary/{term_id}")
def api_update_glossary(term_id: str, req: UpdateGlossaryReq):
    term = get_container().repo.update_glossary_term(term_id, **req.model_dump(exclude_none=True))
    if not term:
        raise HTTPException(status_code=404, detail="术语不存在")
    return {"term": term}


@router.delete("/glossary/{term_id}")
def api_delete_glossary(term_id: str):
    get_container().repo.delete_glossary_term(term_id)
    return {"ok": True}
