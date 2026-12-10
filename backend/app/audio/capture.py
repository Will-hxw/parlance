"""Windows dual-channel PyAudioWPatch capture engine with 20ms sync clock & Bluetooth HFP watchdog."""

from __future__ import annotations

import asyncio
import logging
import math
import queue
import threading
import time
from dataclasses import dataclass
from typing import Callable

import numpy as np
from scipy.signal import resample_poly

from app.audio.devices import PORTAUDIO_LOCK, set_capture_active
from app.audio.echo_guard import (
    TARGET_SAMPLE_RATE,
    EchoDuckingGuard,
    HighPassFilter,
    compute_level,
)

logger = logging.getLogger("meeting_ai.audio.capture")

FRAME_MS = 40  # 40ms frames -> 640 samples @ 16kHz -> 1280 bytes PCM16
FRAME_SAMPLES = (TARGET_SAMPLE_RATE * FRAME_MS) // 1000  # 640


def _to_mono_float32(raw_bytes: bytes, channels: int, is_float32: bool) -> np.ndarray:
    if is_float32:
        arr = np.frombuffer(raw_bytes, dtype=np.float32)
    else:
        arr = np.frombuffer(raw_bytes, dtype=np.int16).astype(np.float32) / 32768.0
    if channels > 1:
        usable = (arr.size // channels) * channels
        arr = arr[:usable].reshape(-1, channels).mean(axis=1)
    return arr.astype(np.float32, copy=False)


def _resample_to_16k(samples: np.ndarray, src_rate: int) -> np.ndarray:
    if src_rate == TARGET_SAMPLE_RATE or samples.size == 0:
        return samples
    g = math.gcd(TARGET_SAMPLE_RATE, src_rate)
    up = TARGET_SAMPLE_RATE // g
    down = src_rate // g
    resampled = resample_poly(samples, up, down)
    return resampled.astype(np.float32, copy=False)


def _float32_to_pcm16_bytes(samples: np.ndarray) -> bytes:
    clipped = np.clip(samples, -1.0, 1.0)
    return (clipped * 32767.0).astype(np.int16).tobytes()


@dataclass
class AudioChunkPacket:
    channel: str  # "mic" | "system"
    pcm16_bytes: bytes
    raw_pcm16_bytes: bytes  # pre-ducking raw PCM for lossless backup
    pcm_f32: np.ndarray
    level: float
    timeline_ms: int
    echo_risk: bool = False


class _SingleChannelStream:
    """Manages one PortAudio input/loopback stream with automatic format fallback & resampling."""

    def __init__(self, pa, channel: str, device_index: int | None, is_loopback: bool) -> None:
        self._pa = pa
        self.channel = channel
        self.device_index = device_index
        self.is_loopback = is_loopback
        self._stream = None
        self._queue: queue.Queue[np.ndarray] = queue.Queue(maxsize=200)
        self._src_rate = TARGET_SAMPLE_RATE
        self._src_channels = 1
        self._is_float32 = True
        self._device_name = ""
        self._hp_filter = HighPassFilter() if channel == "mic" else None
        self._leftover = np.zeros(0, dtype=np.float32)
        self.last_callback_ts = time.monotonic()
        self.error_count = 0

    def open(self) -> str:
        import pyaudiowpatch as pyaudio

        info = self._resolve_device_info(pyaudio)
        self.device_index = int(info["index"])
        self._device_name = str(info.get("name", f"Device #{self.device_index}"))
        self._src_rate = int(info.get("defaultSampleRate", 48000))
        max_ch = max(1, int(info.get("maxInputChannels", 1)))
        preferred_ch = min(max_ch, 2) if self.is_loopback else min(max_ch, 2)

        # Try float32 first, fallback to int16; try preferred channels then max channels
        attempts = [
            (pyaudio.paFloat32, True, preferred_ch),
            (pyaudio.paInt16, False, preferred_ch),
            (pyaudio.paFloat32, True, max_ch),
            (pyaudio.paInt16, False, max_ch),
            (pyaudio.paInt16, False, 1),
        ]
        last_exc: Exception | None = None
        frames_per_buf = max(256, int(self._src_rate * 0.04))

        for fmt, is_f32, ch in attempts:
            if ch > max_ch:
                continue
            try:
                self._src_channels = ch
                self._is_float32 = is_f32
                self._stream = self._pa.open(
                    format=fmt,
                    channels=ch,
                    rate=self._src_rate,
                    input=True,
                    input_device_index=self.device_index,
                    frames_per_buffer=frames_per_buf,
                    stream_callback=self._callback,
                )
                self._stream.start_stream()
                self.last_callback_ts = time.monotonic()
                logger.info(
                    "Opened %s audio stream: '%s' (%dHz, %dch, %s)",
                    self.channel,
                    self._device_name,
                    self._src_rate,
                    ch,
                    "float32" if is_f32 else "int16",
                )
                return self._device_name
            except Exception as exc:
                last_exc = exc
                self._stream = None

        raise RuntimeError(f"无法打开音频设备 '{self._device_name}'：{last_exc}")

    def _resolve_device_info(self, pyaudio) -> dict:
        if self.device_index is not None:
            try:
                info = self._pa.get_device_info_by_index(self.device_index)
                if not self.is_loopback or info.get("isLoopbackDevice"):
                    return info
            except Exception:
                pass

        wasapi_info = self._pa.get_host_api_info_by_type(pyaudio.paWASAPI)
        if self.is_loopback:
            default_out = self._pa.get_device_info_by_index(wasapi_info["defaultOutputDevice"])
            if default_out.get("isLoopbackDevice"):
                return default_out
            for lb in self._pa.get_loopback_device_info_generator():
                if default_out["name"] in lb["name"]:
                    return lb
            for lb in self._pa.get_loopback_device_info_generator():
                return lb
            raise RuntimeError("未找到可用的 Windows WASAPI Loopback 系统音频设备")
        return self._pa.get_device_info_by_index(wasapi_info["defaultInputDevice"])

    def _callback(self, in_data, frame_count, time_info, status):
        import pyaudiowpatch as pyaudio

        self.last_callback_ts = time.monotonic()
        try:
            mono = _to_mono_float32(in_data, self._src_channels, self._is_float32)
            resampled = _resample_to_16k(mono, self._src_rate)
            if self._hp_filter is not None:
                resampled = self._hp_filter.process(resampled)
            try:
                self._queue.put_nowait(resampled)
            except queue.Full:
                try:
                    self._queue.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self._queue.put_nowait(resampled)
                except queue.Full:
                    pass
        except Exception:
            self.error_count += 1
        return (None, pyaudio.paContinue)

    def pull_frame_40ms(self) -> np.ndarray:
        """
        Pull exactly 40ms (640 samples @ 16kHz).
        For WASAPI Loopback, Windows pauses callbacks when silent; we pad exact silence
        so recording timelines never drift out of sync!
        """
        while True:
            try:
                chunk = self._queue.get_nowait()
                if self._leftover.size == 0:
                    self._leftover = chunk
                else:
                    self._leftover = np.concatenate((self._leftover, chunk))
            except queue.Empty:
                break

        if self._leftover.size >= FRAME_SAMPLES:
            out = self._leftover[:FRAME_SAMPLES]
            self._leftover = self._leftover[FRAME_SAMPLES:]
            # Cap queue lag if burst arrived
            if self._leftover.size > FRAME_SAMPLES * 25:
                self._leftover = self._leftover[-FRAME_SAMPLES * 5 :]
            return out

        if self._leftover.size > 0:
            padded = np.zeros(FRAME_SAMPLES, dtype=np.float32)
            padded[: self._leftover.size] = self._leftover
            self._leftover = np.zeros(0, dtype=np.float32)
            return padded

        return np.zeros(FRAME_SAMPLES, dtype=np.float32)

    def is_healthy(self, check_callback_stall: bool = True) -> bool:
        if self._stream is None:
            return False
        try:
            if not bool(self._stream.is_active()):
                return False
        except Exception:
            return False
        # Mic streams fire callbacks continuously even in silence; >6s without callback means zombie stream
        if check_callback_stall and not self.is_loopback:
            if (time.monotonic() - self.last_callback_ts) > 6.0:
                return False
        return True

    def close(self) -> None:
        if self._stream is not None:
            try:
                self._stream.stop_stream()
            except Exception:
                pass
            try:
                self._stream.close()
            except Exception:
                pass
            self._stream = None


class DualAudioCaptureEngine:
    """
    Clocked 40ms Windows dual-channel capture engine.
    - Supports 'mic', 'system', and 'dual' modes.
    - Automatically heals Bluetooth A2DP->HFP device switch drops via Watchdog.
    - Keeps mic & system timelines lockstepped for exact millisecond WAV slicing.
    """

    def __init__(
        self,
        loop: asyncio.AbstractEventLoop,
        on_packet: Callable[[AudioChunkPacket], None],
        on_notice: Callable[[str], None] | None = None,
    ) -> None:
        self.loop = loop
        self.on_packet = on_packet
        self.on_notice = on_notice

        self.mode: str = "dual"
        self.mic_device_index: int | None = None
        self.system_device_index: int | None = None
        self.echo_guard_enabled: bool = False

        self._stop_event = threading.Event()
        self._pause_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._timeline_ms: int = 0
        self._echo_guard = EchoDuckingGuard()
        self.active_devices: dict[str, str] = {}

    def start(
        self,
        *,
        mode: str = "dual",
        mic_device_index: int | None = None,
        system_device_index: int | None = None,
        echo_guard_enabled: bool = False,
        initial_timeline_ms: int = 0,
    ) -> dict[str, str]:
        if self._thread and self._thread.is_alive():
            self.stop()

        self.mode = mode
        self.mic_device_index = mic_device_index
        self.system_device_index = system_device_index
        self.echo_guard_enabled = echo_guard_enabled
        self._timeline_ms = initial_timeline_ms
        self._stop_event.clear()
        self._pause_event.clear()

        ready_evt = threading.Event()
        startup_error: list[Exception] = []

        self._thread = threading.Thread(
            target=self._run_loop,
            args=(ready_evt, startup_error),
            name="dual-audio-capture",
            daemon=True,
        )
        self._thread.start()
        if not ready_evt.wait(timeout=8.0):
            self.stop()
            raise RuntimeError("音频设备初始化超时，请检查麦克风/系统声音权限或设备连接")
        if startup_error:
            self.stop()
            raise startup_error[0]
        return dict(self.active_devices)

    def set_echo_guard(self, enabled: bool) -> None:
        self.echo_guard_enabled = enabled

    def pause(self) -> None:
        self._pause_event.set()

    def resume(self) -> None:
        self._pause_event.clear()

    @property
    def timeline_ms(self) -> int:
        return self._timeline_ms

    def stop(self) -> None:
        self._stop_event.set()
        if self._thread and self._thread.is_alive():
            self._thread.join(timeout=3.0)
        self._thread = None

    def _notify(self, text: str) -> None:
        if self.on_notice:
            try:
                self.loop.call_soon_threadsafe(self.on_notice, text)
            except RuntimeError:
                pass

    def _emit_packet(self, pkt: AudioChunkPacket) -> None:
        try:
            self.loop.call_soon_threadsafe(self.on_packet, pkt)
        except RuntimeError:
            pass

    def _run_loop(self, ready_evt: threading.Event, startup_error: list[Exception]) -> None:
        import pyaudiowpatch as pyaudio

        pa = None
        mic_stream: _SingleChannelStream | None = None
        sys_stream: _SingleChannelStream | None = None
        set_capture_active(True)
        try:
            with PORTAUDIO_LOCK:
                pa = pyaudio.PyAudio()
                self.active_devices = {}
                if self.mode in ("mic", "dual"):
                    mic_stream = _SingleChannelStream(pa, "mic", self.mic_device_index, is_loopback=False)
                    self.active_devices["mic"] = mic_stream.open()
                if self.mode in ("system", "dual"):
                    sys_stream = _SingleChannelStream(pa, "system", self.system_device_index, is_loopback=True)
                    self.active_devices["system"] = sys_stream.open()
        except Exception as exc:
            startup_error.append(exc)
            with PORTAUDIO_LOCK:
                if mic_stream:
                    mic_stream.close()
                if sys_stream:
                    sys_stream.close()
                if pa is not None:
                    try:
                        pa.terminate()
                    except Exception:
                        pass
            set_capture_active(False)
            ready_evt.set()
            return

        ready_evt.set()

        next_tick = time.perf_counter()
        last_watchdog = time.monotonic()
        rebind_backoff = 2.0
        rebind_failures = 0

        try:
            while not self._stop_event.is_set():
                now_perf = time.perf_counter()
                sleep_s = next_tick - now_perf
                if sleep_s > 0:
                    time.sleep(min(sleep_s, 0.04))
                next_tick += FRAME_MS / 1000.0
                if time.perf_counter() - next_tick > 0.2:
                    next_tick = time.perf_counter()

                if self._pause_event.is_set():
                    if sys_stream:
                        sys_stream.pull_frame_40ms()
                    if mic_stream:
                        mic_stream.pull_frame_40ms()
                    continue

                cur_ts_ms = self._timeline_ms
                self._timeline_ms += FRAME_MS

                # 1. Process system loopback first so it serves as echo reference
                if sys_stream is not None:
                    sys_f32 = sys_stream.pull_frame_40ms()
                    self._echo_guard.push_system_reference(sys_f32)
                    sys_pcm16 = _float32_to_pcm16_bytes(sys_f32)
                    pkt = AudioChunkPacket(
                        channel="system",
                        pcm16_bytes=sys_pcm16,
                        raw_pcm16_bytes=sys_pcm16,
                        pcm_f32=sys_f32,
                        level=compute_level(sys_f32),
                        timeline_ms=cur_ts_ms,
                    )
                    self._emit_packet(pkt)

                # 2. Process microphone stream (with optional echo ducking)
                if mic_stream is not None:
                    mic_raw_f32 = mic_stream.pull_frame_40ms()
                    mic_raw_pcm16 = _float32_to_pcm16_bytes(mic_raw_f32)
                    if sys_stream is not None:
                        mic_proc_f32, _, echo_risk = self._echo_guard.process_mic(
                            mic_raw_f32, enabled=self.echo_guard_enabled
                        )
                    else:
                        mic_proc_f32, echo_risk = mic_raw_f32, False
                    mic_proc_pcm16 = _float32_to_pcm16_bytes(mic_proc_f32)
                    pkt = AudioChunkPacket(
                        channel="mic",
                        pcm16_bytes=mic_proc_pcm16,
                        raw_pcm16_bytes=mic_raw_pcm16,
                        pcm_f32=mic_proc_f32,
                        level=compute_level(mic_raw_f32),
                        timeline_ms=cur_ts_ms,
                        echo_risk=echo_risk,
                    )
                    self._emit_packet(pkt)

                # 3. Bluetooth / device hot-swap health watchdog with exponential backoff
                now_mono = time.monotonic()
                if now_mono - last_watchdog >= rebind_backoff:
                    last_watchdog = now_mono
                    sys_bad = sys_stream is not None and not sys_stream.is_healthy()
                    mic_bad = mic_stream is not None and not mic_stream.is_healthy()
                    if sys_bad or mic_bad:
                        reason = "系统音频" if sys_bad else "麦克风"
                        logger.warning("%s stream unhealthy/stalled, rebinding safely (attempt %d)...", reason, rebind_failures + 1)
                        try:
                            with PORTAUDIO_LOCK:
                                # First try rebinding ONLY the failed channel without disrupting the healthy one
                                if rebind_failures == 0 and pa is not None:
                                    if sys_bad and sys_stream is not None:
                                        sys_stream.close()
                                        sys_stream = _SingleChannelStream(pa, "system", None, is_loopback=True)
                                        self.active_devices["system"] = sys_stream.open()
                                    if mic_bad and mic_stream is not None:
                                        mic_stream.close()
                                        mic_stream = _SingleChannelStream(pa, "mic", None, is_loopback=False)
                                        self.active_devices["mic"] = mic_stream.open()
                                else:
                                    # Full PortAudio refresh only if single-channel rebind failed
                                    if mic_stream is not None:
                                        mic_stream.close()
                                    if sys_stream is not None:
                                        sys_stream.close()
                                    if pa is not None:
                                        try:
                                            pa.terminate()
                                        finally:
                                            pa = None
                                    pa = pyaudio.PyAudio()
                                    if self.mode in ("system", "dual"):
                                        sys_stream = _SingleChannelStream(pa, "system", None if sys_bad else self.system_device_index, is_loopback=True)
                                        self.active_devices["system"] = sys_stream.open()
                                    if self.mode in ("mic", "dual"):
                                        mic_stream = _SingleChannelStream(pa, "mic", None if mic_bad else self.mic_device_index, is_loopback=False)
                                        self.active_devices["mic"] = mic_stream.open()
                            rebind_failures = 0
                            rebind_backoff = 2.0
                            self._notify(f"检测到{reason}设备静默挂起或切换，已自动无感重连")
                        except Exception as re_err:
                            rebind_failures += 1
                            rebind_backoff = min(20.0, 2.0 * (2 ** min(rebind_failures, 3)))
                            logger.error("Failed to rebind audio devices (backoff=%.1fs): %s", rebind_backoff, re_err)
                            if rebind_failures <= 2:
                                self._notify(f"{reason}设备断开，自动重连失败：{re_err}")
                    else:
                        rebind_failures = 0
                        rebind_backoff = 2.0
        finally:
            with PORTAUDIO_LOCK:
                if mic_stream:
                    mic_stream.close()
                if sys_stream:
                    sys_stream.close()
                if pa is not None:
                    try:
                        pa.terminate()
                    except Exception:
                        pass
            set_capture_active(False)
