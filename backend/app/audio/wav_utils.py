"""RIFF/WAV chunk parsing helpers for exact PCM16 data offsets regardless of metadata chunks."""

from __future__ import annotations

import struct
from pathlib import Path


def parse_wav_data_span(path: Path) -> tuple[int, int]:
    """
    Scan RIFF/WAVE chunks to locate the exact (data_offset, data_size) in bytes.
    Handles arbitrary pre-data metadata chunks (e.g. FFmpeg LIST/INFO, JUNK, bext)
    and gracefully falls back to standard 44-byte header if truncated/streaming.
    """
    try:
        file_size = path.stat().st_size
    except OSError:
        return 44, 0
    if file_size <= 44:
        return 44, 0

    try:
        with open(path, "rb") as fp:
            header = fp.read(12)
            if len(header) < 12 or header[:4] != b"RIFF" or header[8:12] != b"WAVE":
                return 44, max(0, file_size - 44)
            pos = 12
            # Cap scan at 2MB to avoid pathological files
            scan_limit = min(file_size, 2 * 1024 * 1024)
            while pos + 8 <= scan_limit:
                fp.seek(pos)
                ch = fp.read(8)
                if len(ch) < 8:
                    break
                cid = ch[:4]
                csize = struct.unpack("<I", ch[4:8])[0]
                data_start = pos + 8
                if cid == b"data":
                    actual_avail = max(0, file_size - data_start)
                    # During live crash-safe recording, header data_size may lag behind EOF;
                    # trust EOF if header reports 0 or smaller than actual bytes when no trailing chunks exist.
                    if csize == 0 or csize > actual_avail:
                        return data_start, actual_avail
                    return data_start, max(csize, actual_avail) if (file_size - (data_start + csize)) < 8 else csize
                # RIFF chunks are word-aligned (padded by 1 byte if size is odd)
                step = csize + (csize & 1)
                if step <= 0 and cid != b"JUNK":
                    break
                pos = data_start + step
    except OSError:
        pass
    return 44, max(0, file_size - 44)
