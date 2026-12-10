"""Windows WASAPI audio device enumeration with thread-safe PortAudio lock & Bluetooth labeling."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

logger = logging.getLogger("meeting_ai.audio.devices")

# PortAudio's global Pa_Initialize / Pa_Terminate is NOT thread-safe under concurrent requests.
PORTAUDIO_LOCK = threading.Lock()
_CACHE_TTL_SEC = 2.0
_cached_result: dict[str, Any] | None = None
_cached_at: float = 0.0
_active_capture_refs = 0


def set_capture_active(active: bool) -> None:
    global _active_capture_refs
    with PORTAUDIO_LOCK:
        _active_capture_refs = max(0, _active_capture_refs + (1 if active else -1))


def _detect_bluetooth_tag(name: str) -> str:
    low = name.lower()
    if "hands-free" in low or "ag audio" in low or "hfp" in low:
        return "蓝牙免提"
    if "bluetooth" in low or "蓝牙" in low or "airpods" in low or "headset" in low or "buds" in low:
        return "蓝牙"
    return ""


def list_audio_devices(force_refresh: bool = False) -> dict[str, Any]:
    """Thread-safe enumeration of Windows microphones and WASAPI loopback endpoints."""
    global _cached_result, _cached_at

    with PORTAUDIO_LOCK:
        now = time.monotonic()
        # NEVER initialize/terminate PortAudio while an active capture session holds WASAPI streams!
        if _active_capture_refs > 0:
            if _cached_result is not None:
                return _cached_result
            return {
                "available": True,
                "error": "",
                "microphones": [],
                "loopbacks": [],
                "default_mic_index": None,
                "default_loopback_index": None,
            }
        if not force_refresh and _cached_result is not None and (now - _cached_at) < _CACHE_TTL_SEC:
            return _cached_result

        try:
            import pyaudiowpatch as pyaudio
        except Exception as exc:
            logger.error("Failed to import pyaudiowpatch: %s", exc)
            return {
                "available": False,
                "error": f"PyAudioWPatch 不可用：{exc}",
                "microphones": [],
                "loopbacks": [],
                "default_mic_index": None,
                "default_loopback_index": None,
            }

        p = pyaudio.PyAudio()
        try:
            wasapi_info = p.get_host_api_info_by_type(pyaudio.paWASAPI)
            wasapi_idx = int(wasapi_info["index"])
            default_out_idx = int(wasapi_info["defaultOutputDevice"])
            default_in_idx = int(wasapi_info["defaultInputDevice"])

            default_out_name = ""
            if default_out_idx >= 0:
                try:
                    default_out_name = str(p.get_device_info_by_index(default_out_idx).get("name", ""))
                except Exception:
                    default_out_name = ""

            microphones: list[dict[str, Any]] = []
            loopbacks: list[dict[str, Any]] = []
            default_loopback_index: int | None = None
            seen_loopback_indices: set[int] = set()

            dev_count = p.get_device_count()
            all_infos: list[dict[str, Any]] = []
            for i in range(dev_count):
                try:
                    all_infos.append(p.get_device_info_by_index(i))
                except Exception:
                    continue

            # Collect WASAPI loopback devices safely
            for info in all_infos:
                if not info.get("isLoopbackDevice"):
                    continue
                idx = int(info["index"])
                seen_loopback_indices.add(idx)
                name = str(info.get("name", f"Loopback #{idx}"))
                is_def = bool(default_out_name and default_out_name in name)
                if is_def and default_loopback_index is None:
                    default_loopback_index = idx
                tag = _detect_bluetooth_tag(name)
                loopbacks.append(
                    {
                        "index": idx,
                        "name": name,
                        "channels": int(info.get("maxInputChannels", 2)),
                        "sample_rate": int(info.get("defaultSampleRate", 48000)),
                        "is_default": is_def,
                        "tag": tag,
                        "is_bluetooth_hfp": tag == "蓝牙免提",
                    }
                )

            if default_loopback_index is None and loopbacks:
                default_loopback_index = loopbacks[0]["index"]
                loopbacks[0]["is_default"] = True

            # Collect WASAPI microphones
            for info in all_infos:
                idx = int(info["index"])
                if int(info.get("hostApi", -1)) != wasapi_idx:
                    continue
                if idx in seen_loopback_indices or info.get("isLoopbackDevice"):
                    continue
                if int(info.get("maxInputChannels", 0)) <= 0:
                    continue
                name = str(info.get("name", f"Mic #{idx}"))
                tag = _detect_bluetooth_tag(name)
                microphones.append(
                    {
                        "index": idx,
                        "name": name,
                        "channels": int(info.get("maxInputChannels", 1)),
                        "sample_rate": int(info.get("defaultSampleRate", 48000)),
                        "is_default": idx == default_in_idx,
                        "tag": tag,
                        "is_bluetooth_hfp": tag == "蓝牙免提",
                    }
                )

            if not microphones:
                for info in all_infos:
                    idx = int(info["index"])
                    if info.get("isLoopbackDevice") or int(info.get("maxInputChannels", 0)) <= 0:
                        continue
                    name = str(info.get("name", f"Mic #{idx}"))
                    microphones.append(
                        {
                            "index": idx,
                            "name": name,
                            "channels": int(info.get("maxInputChannels", 1)),
                            "sample_rate": int(info.get("defaultSampleRate", 44100)),
                            "is_default": idx == default_in_idx,
                            "tag": _detect_bluetooth_tag(name),
                            "is_bluetooth_hfp": False,
                        }
                    )

            default_mic_index = next((m["index"] for m in microphones if m["is_default"]), None)
            if default_mic_index is None and microphones:
                default_mic_index = microphones[0]["index"]
                microphones[0]["is_default"] = True

            result = {
                "available": True,
                "error": "",
                "microphones": microphones,
                "loopbacks": loopbacks,
                "default_mic_index": default_mic_index,
                "default_loopback_index": default_loopback_index,
            }
            _cached_result = result
            _cached_at = time.monotonic()
            return result
        except Exception as exc:
            logger.exception("Error enumerating Windows audio devices")
            return {
                "available": False,
                "error": str(exc),
                "microphones": [],
                "loopbacks": [],
                "default_mic_index": None,
                "default_loopback_index": None,
            }
        finally:
            try:
                p.terminate()
            except Exception:
                pass
