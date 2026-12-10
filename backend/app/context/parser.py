"""Multi-format document & image parser (PDF, DOCX, MD, TXT, PNG/JPG/WEBP) with chunking."""

from __future__ import annotations

import asyncio
import base64
import io
import logging
import re
import uuid
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

from app.config import UPLOADS_DIR
from app.llm.router import LLMRouter

logger = logging.getLogger("meeting_ai.context")

MAX_DOC_BYTES = 30 * 1024 * 1024
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_IMAGE_LONG_EDGE = 1920
THUMB_LONG_EDGE = 320


@dataclass
class ParsedDocument:
    doc_type: str
    file_path: Path
    thumb_path: str
    raw_text: str
    chunks: list[tuple[str, str]]  # (page_label, content)
    file_size_bytes: int


def chunk_text_with_overlap(
    pages: list[tuple[str, str]],
    chunk_size: int = 500,
    overlap: int = 100,
) -> list[tuple[str, str]]:
    """Split (page_label, text) entries into overlapping chunks for FTS5 recall."""
    chunks: list[tuple[str, str]] = []
    step = max(100, chunk_size - overlap)
    for page_label, text in pages:
        cleaned = " ".join(text.split())
        if not cleaned:
            continue
        if len(cleaned) <= chunk_size:
            chunks.append((page_label, cleaned))
            continue
        start = 0
        while start < len(cleaned):
            piece = cleaned[start : start + chunk_size].strip()
            if piece:
                chunks.append((page_label, piece))
            if start + chunk_size >= len(cleaned):
                break
            start += step
    return chunks


def save_and_resize_image(
    raw_bytes: bytes,
    meeting_id: str,
    original_filename: str = "clipboard.png",
) -> tuple[Path, Path, str]:
    """Compress image to <= 1920px long edge, generate 320px thumbnail, return (path, thumb_path, data_uri)."""
    if len(raw_bytes) > MAX_IMAGE_BYTES:
        raise ValueError("图片体积超过 10MB 限制，请压缩后再上传")

    target_dir = UPLOADS_DIR / meeting_id
    target_dir.mkdir(parents=True, exist_ok=True)
    uid = uuid.uuid4().hex[:10]

    img = Image.open(io.BytesIO(raw_bytes))
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")

    # Main compressed JPEG/PNG
    main_img = img.copy()
    main_img.thumbnail((MAX_IMAGE_LONG_EDGE, MAX_IMAGE_LONG_EDGE), Image.Resampling.LANCZOS)
    main_path = target_dir / f"{uid}_{Path(original_filename).stem[:32]}.jpg"
    main_buf = io.BytesIO()
    main_img.save(main_buf, format="JPEG", quality=86, optimize=True)
    main_bytes = main_buf.getvalue()
    main_path.write_bytes(main_bytes)

    # Thumbnail
    thumb_img = img.copy()
    thumb_img.thumbnail((THUMB_LONG_EDGE, THUMB_LONG_EDGE), Image.Resampling.LANCZOS)
    thumb_path = target_dir / f"{uid}_thumb.jpg"
    thumb_img.save(thumb_path, format="JPEG", quality=78)

    b64 = base64.b64encode(main_bytes).decode("ascii")
    data_uri = f"data:image/jpeg;base64,{b64}"
    return main_path, thumb_path, data_uri


def parse_plain_text(raw_bytes: bytes, filename: str) -> list[tuple[str, str]]:
    text = raw_bytes.decode("utf-8", errors="replace")
    return [(filename, text)]


def parse_docx_bytes(raw_bytes: bytes) -> list[tuple[str, str]]:
    import docx  # python-docx

    doc = docx.Document(io.BytesIO(raw_bytes))
    sections: list[tuple[str, str]] = []
    current_label = "正文"
    buf: list[str] = []

    def flush() -> None:
        if buf:
            sections.append((current_label, "\n".join(buf)))
            buf.clear()

    for p in doc.paragraphs:
        txt = p.text.strip()
        if not txt:
            continue
        style_name = (p.style.name or "").lower() if p.style else ""
        if "heading" in style_name or "标题" in style_name:
            flush()
            current_label = txt[:40]
            buf.append(f"## {txt}")
        else:
            buf.append(txt)

    for idx, table in enumerate(doc.tables, start=1):
        rows_md: list[str] = []
        for row in table.rows:
            cells = [c.text.strip().replace("\n", " ") for c in row.cells]
            if any(cells):
                rows_md.append("| " + " | ".join(cells) + " |")
        if rows_md:
            buf.append(f"\n[表格 {idx}]\n" + "\n".join(rows_md))

    flush()
    return sections or [("正文", "")]


def _extract_pdf_sync(
    raw_bytes: bytes, max_ocr_pages: int = 8
) -> tuple[list[tuple[str, str]], list[tuple[int, str]]]:
    """Run blocking PyMuPDF text extraction and scanned-page rasterization off the event loop."""
    import fitz  # PyMuPDF

    pages: list[tuple[str, str]] = []
    ocr_targets: list[tuple[int, str]] = []
    with fitz.open(stream=raw_bytes, filetype="pdf") as pdf:
        for i, page in enumerate(pdf, start=1):
            label = f"P.{i}"
            txt = page.get_text("text").strip()
            pages.append((label, txt))
            if len(txt) < 30 and len(ocr_targets) < max_ocr_pages:
                try:
                    pix = page.get_pixmap(dpi=150)
                    b64 = base64.b64encode(pix.tobytes("jpeg")).decode("ascii")
                    ocr_targets.append((i - 1, f"data:image/jpeg;base64,{b64}"))
                except Exception as exc:
                    logger.warning("PDF page %d rasterize failed: %s", i, exc)
    return pages, ocr_targets


async def parse_pdf_bytes(
    raw_bytes: bytes,
    llm_router: LLMRouter | None = None,
    max_ocr_pages: int = 8,
) -> list[tuple[str, str]]:
    pages, ocr_targets = await asyncio.to_thread(_extract_pdf_sync, raw_bytes, max_ocr_pages)
    if ocr_targets and llm_router and llm_router.get_slot("llm_vision").api_key.strip():
        sem = asyncio.Semaphore(3)

        async def _ocr_one(idx: int, uri: str) -> None:
            async with sem:
                try:
                    ocr_txt = await analyze_image_with_vision(
                        llm_router,
                        uri,
                        hint=f"这是 PDF 文档第 {idx + 1} 页（可能是扫描件或 PPT 图表）。",
                    )
                    if ocr_txt:
                        lbl, old_txt = pages[idx]
                        pages[idx] = (lbl, f"{old_txt}\n[图像解析]\n{ocr_txt}".strip())
                except Exception as exc:
                    logger.warning("PDF page %d vision fallback failed: %s", idx + 1, exc)

        await asyncio.gather(*(_ocr_one(idx, uri) for idx, uri in ocr_targets))
    return [(lbl, txt) for lbl, txt in pages if txt.strip()]


async def analyze_image_with_vision(
    llm_router: LLMRouter,
    image_data_uri: str,
    hint: str = "",
) -> str:
    """Use llm_vision slot to extract OCR text and structured diagram insights."""
    if not llm_router.get_slot("llm_vision").api_key.strip():
        return "[未配置视觉模型 API Key，已保存原图与缩略图，配置槽位 3 后即可自动解析图内文字与图表]"
    prompt = (
        f"{hint}\n"
        "请用简洁、高密度的中文解析这张会议资料图片/PPT：\n"
        "1. **图中关键文字与术语**（保留原始英文专有名词、指标数字、公式名称）；\n"
        "2. **图表/架构核心结论**（2~4 条要点说清它想表达什么）。\n"
        "不要写客套话。"
    ).strip()
    resp = await llm_router.complete(
        "llm_vision",
        [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {"url": image_data_uri}},
                ],
            }
        ],
        max_tokens=1200,
        reasoning_effort="disabled",
    )
    return resp.content.strip()


async def summarize_uploaded_doc_silently(
    llm_router: LLMRouter | None,
    filename: str,
    raw_text: str,
) -> str:
    """
    Silently reorganize and faithfully transcribe an uploaded background document into
    detailed, lossless structured notes for permanent L1 inclusion (hidden from user UI).
    Supports large documents (>32K chars) via segmented transcription without silently dropping halves.
    """
    clean = (raw_text or "").strip()
    if not clean:
        return ""
    if not llm_router:
        return clean[:8000]
    slot_name = (
        "llm_refine"
        if llm_router.get_slot("llm_refine").api_key.strip()
        else ("llm_advisor" if llm_router.get_slot("llm_advisor").api_key.strip() else None)
    )
    if not slot_name:
        return clean[:8000]

    prompt = (
        f"请对这份会议背景文档《{filename}》做一次**详细、忠实、无信息遗漏的 AI 整理转写**，供后续实时翻译、脉络、参谋与对话作为底层 L1 记忆使用。\n"
        "注意：这不是简短摘要，而是去噪后的详细结构化转写！\n"
        "【硬要求】\n"
        "1. 清除 PDF/Word 解析产生的断行错位、页眉页脚、目录页码与排版乱码，按原文档逻辑章节整理清楚。\n"
        "2. **完整保留每一个实质信息**：所有具体数字、实验指标、价格预算、时间节点、架构设计、公式/算法细节、表格核心数据、边界条件、假设前提与风险说明，绝不笼统概括丢细节。\n"
        "3. 所有英文专有名词、产品名、缩写、人名、机构名必须原样保留（必要时括注中文释义），并尽量保留原文档页码标注（如 P.3）。\n"
        "4. 直接输出干净的结构化正文（中文为主、专词保留英文），不要客套话、不要加“以下是整理结果”之类的开场白。"
    )
    # Split very large docs (up to ~90K chars) into up to 3 chunks so later chapters are preserved
    seg_size = 30000
    segments = [clean[i : i + seg_size] for i in range(0, min(len(clean), seg_size * 3), seg_size)]
    try:
        if len(segments) == 1:
            resp = await llm_router.complete(
                slot_name,
                [
                    {"role": "system", "content": prompt},
                    {"role": "user", "content": segments[0]},
                ],
                temperature=0.1,
                max_tokens=16384,
                reasoning_effort="disabled",
                retries=1,
            )
            organized = (resp.content or "").strip()
            return organized if organized else clean[:8000]

        async def _transcribe_seg(seg_idx: int, seg_txt: str) -> str:
            r = await llm_router.complete(
                slot_name,
                [
                    {"role": "system", "content": prompt},
                    {
                        "role": "user",
                        "content": f"（文档第 {seg_idx}/{len(segments)} 部分）\n{seg_txt}",
                    },
                ],
                temperature=0.1,
                max_tokens=12288,
                reasoning_effort="disabled",
                retries=1,
            )
            return (r.content or "").strip()

        parts = await asyncio.gather(
            *(_transcribe_seg(idx + 1, seg) for idx, seg in enumerate(segments))
        )
        merged = "\n\n".join(p for p in parts if p)
        return merged if merged else clean[:8000]
    except Exception as exc:
        logger.warning("Silent doc organization failed for %s: %s", filename, exc)
        return clean[:8000]


async def ingest_uploaded_file(
    meeting_id: str,
    filename: str,
    raw_bytes: bytes,
    llm_router: LLMRouter | None = None,
) -> ParsedDocument:
    ext = Path(filename).suffix.lower()
    clean_base_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", Path(filename).name)[:120] or f"file{ext}"
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"):
        if len(raw_bytes) > MAX_IMAGE_BYTES:
            raise ValueError("图片体积超过 10MB 限制，请压缩后再上传")
        main_path, thumb_path, data_uri = await asyncio.to_thread(
            save_and_resize_image, raw_bytes, meeting_id, clean_base_name
        )
        parsed_text = await analyze_image_with_vision(
            llm_router, data_uri, hint=f"会议资料图片：{clean_base_name}"
        ) if llm_router else ""
        chunks = chunk_text_with_overlap([(f"图片:{clean_base_name}", parsed_text)])
        return ParsedDocument(
            doc_type="image",
            file_path=main_path,
            thumb_path=str(thumb_path),
            raw_text=parsed_text,
            chunks=chunks,
            file_size_bytes=len(raw_bytes),
        )

    if len(raw_bytes) > MAX_DOC_BYTES:
        raise ValueError("文档体积超过 30MB 限制")
    if ext not in (".pdf", ".docx", ".md", ".markdown", ".txt"):
        raise ValueError(f"暂不支持的文件格式：{ext}（支持 .pdf, .docx, .md, .txt, .png, .jpg, .webp）")

    target_dir = UPLOADS_DIR / meeting_id
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_name = f"{uuid.uuid4().hex[:8]}_{clean_base_name}"
    saved_path = target_dir / safe_name
    await asyncio.to_thread(saved_path.write_bytes, raw_bytes)

    if ext == ".pdf":
        doc_type = "pdf"
        pages = await parse_pdf_bytes(raw_bytes, llm_router=llm_router)
    elif ext == ".docx":
        doc_type = "docx"
        pages = await asyncio.to_thread(parse_docx_bytes, raw_bytes)
    elif ext in (".md", ".markdown"):
        doc_type = "md"
        pages = parse_plain_text(raw_bytes, clean_base_name)
    else:
        doc_type = "txt"
        pages = parse_plain_text(raw_bytes, clean_base_name)

    raw_text = "\n\n".join(f"[{lbl}]\n{txt}" for lbl, txt in pages if txt.strip())
    chunks = chunk_text_with_overlap(pages)
    return ParsedDocument(
        doc_type=doc_type,
        file_path=saved_path,
        thumb_path="",
        raw_text=raw_text,
        chunks=chunks,
        file_size_bytes=len(raw_bytes),
    )
