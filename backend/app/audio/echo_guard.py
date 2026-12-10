"""Lightweight high-pass filter, RMS meter, VAD gate, and reference-aware echo ducking."""

from __future__ import annotations

from collections import deque
import math

import numpy as np
from scipy.signal import butter, sosfilt, sosfilt_zi

TARGET_SAMPLE_RATE = 16000


def compute_level(pcm_f32: np.ndarray) -> float:
    """Compute perceptual 0.0~1.0 audio meter level from float32 samples (-1..1)."""
    if pcm_f32.size == 0:
        return 0.0
    rms = float(np.sqrt(np.mean(np.square(pcm_f32), dtype=np.float64)))
    if rms < 1e-6:
        return 0.0
    db = 20.0 * math.log10(rms)
    # Map -56 dBFS .. -4 dBFS -> 0.0 .. 1.0
    norm = (db + 56.0) / 52.0
    return max(0.0, min(1.0, norm))


def compute_rms(pcm_f32: np.ndarray) -> float:
    if pcm_f32.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(np.square(pcm_f32), dtype=np.float64)))


class HighPassFilter:
    """2nd-order 80Hz Butterworth high-pass filter to remove AC/laptop fan rumble."""

    def __init__(self, sample_rate: int = TARGET_SAMPLE_RATE, cutoff_hz: float = 80.0) -> None:
        self._sos = butter(2, cutoff_hz, btype="highpass", fs=sample_rate, output="sos")
        self._zi = sosfilt_zi(self._sos) * 0.0

    def process(self, samples: np.ndarray) -> np.ndarray:
        if samples.size == 0:
            return samples
        out, self._zi = sosfilt(self._sos, samples, zi=self._zi)
        return out.astype(np.float32, copy=False)


class EnergyVADGate:
    """Lightweight energy VAD with 600ms pre-roll buffer preserving exact WAV timestamps."""

    def __init__(
        self,
        threshold: float = 0.005,
        hold_sec: float = 6.0,
        pre_roll_chunks: int = 15,
        chunk_duration_sec: float = 0.04,
    ) -> None:
        self.threshold = threshold
        self.hold_chunks = max(1, int(hold_sec / chunk_duration_sec))
        self._pre_roll: deque[tuple[int, bytes]] = deque(maxlen=pre_roll_chunks)
        self._active_countdown = 0
        self._was_active = False

    def reset(self) -> None:
        """Clear pre-roll & active state on pause/resume so stale pre-pause audio never leaks."""
        self._pre_roll.clear()
        self._active_countdown = 0
        self._was_active = False

    def feed(
        self, pcm_f32: np.ndarray, pcm16_bytes: bytes, wav_start_ms: int = 0
    ) -> tuple[list[tuple[int, bytes]], bool]:
        """Return (list of (wav_start_ms, pcm16_bytes), just_went_silent)."""
        rms = compute_rms(pcm_f32)
        if rms >= self.threshold:
            chunks_out: list[tuple[int, bytes]] = []
            if not self._was_active:
                chunks_out.extend(self._pre_roll)
                self._pre_roll.clear()
                self._was_active = True
            self._active_countdown = self.hold_chunks
            chunks_out.append((wav_start_ms, pcm16_bytes))
            return chunks_out, False

        if self._active_countdown > 0:
            self._active_countdown -= 1
            if self._active_countdown == 0:
                self._was_active = False
                return [(wav_start_ms, pcm16_bytes)], True  # trigger STT finalize before idling
            return [(wav_start_ms, pcm16_bytes)], False

        self._pre_roll.append((wav_start_ms, pcm16_bytes))
        return [], False


class EchoDuckingGuard:
    """Reference-aware ducking gate to suppress speaker echo bleeding into microphone."""

    def __init__(self, history_chunks: int = 4) -> None:
        # Store recent system chunks (covering ~0..160ms acoustic delay)
        self._sys_rms_hist: deque[float] = deque(maxlen=history_chunks)
        self._sys_wave_hist: deque[np.ndarray] = deque(maxlen=history_chunks)
        self._echo_warning_hits = 0

    def push_system_reference(self, sys_f32: np.ndarray) -> None:
        self._sys_rms_hist.append(compute_rms(sys_f32))
        self._sys_wave_hist.append(sys_f32)

    def process_mic(
        self, mic_f32: np.ndarray, enabled: bool
    ) -> tuple[np.ndarray, bool, bool]:
        """
        Return (processed_mic_f32, suppressed, echo_risk_detected).
        When speaker playback is loud and mic looks like acoustic bleed, attenuate mic by -24dB.
        """
        if not self._sys_rms_hist:
            return mic_f32, False, False

        peak_sys_rms = max(self._sys_rms_hist)
        mic_rms = compute_rms(mic_f32)
        if peak_sys_rms < 0.015 or mic_rms < 0.004:
            self._echo_warning_hits = max(0, self._echo_warning_hits - 1)
            return mic_f32, False, False

        # Compute max normalized cross-correlation against recent system frames
        corr = self._max_correlation(mic_f32)
        ratio = mic_rms / (peak_sys_rms + 1e-6)
        looks_like_echo = (corr > 0.28 and ratio < 1.35) or (peak_sys_rms > 0.04 and ratio < 0.45)

        echo_risk = False
        if looks_like_echo:
            self._echo_warning_hits += 1
            if self._echo_warning_hits >= 15:
                echo_risk = True
                self._echo_warning_hits = 0
        else:
            self._echo_warning_hits = max(0, self._echo_warning_hits - 1)

        if enabled and looks_like_echo:
            # Attenuate by -24 dB (~0.063) so STT ignores loudspeaker bleed
            return (mic_f32 * 0.063).astype(np.float32), True, echo_risk
        return mic_f32, False, echo_risk

    def _max_correlation(self, mic_f32: np.ndarray) -> float:
        """FFT-based max normalized cross-correlation across arbitrary lag within recent reference frames."""
        m_norm = float(np.linalg.norm(mic_f32))
        if m_norm < 1e-6 or not self._sys_wave_hist:
            return 0.0
        ref_concat = np.concatenate(list(self._sys_wave_hist))
        n = mic_f32.size
        if ref_concat.size < n or n < 64:
            return 0.0
        # FFT linear cross-correlation finds true peak regardless of 5-120ms speaker-to-mic acoustic delay
        fft_len = 1 << int(math.ceil(math.log2(ref_concat.size + n)))
        m_zero = mic_f32 - float(np.mean(mic_f32))
        r_zero = ref_concat - float(np.mean(ref_concat))
        m_std = float(np.linalg.norm(m_zero))
        if m_std < 1e-6:
            return 0.0
        cc = np.fft.irfft(np.fft.rfft(r_zero, fft_len) * np.conj(np.fft.rfft(m_zero, fft_len)), fft_len)
        valid_len = ref_concat.size - n + 1
        if valid_len <= 0:
            return 0.0
        # Local reference energy per lag via cumulative sum of squares
        sq = np.concatenate(([0.0], np.cumsum(r_zero.astype(np.float64) ** 2)))
        win_e = np.sqrt(np.maximum(1e-12, sq[n : n + valid_len] - sq[:valid_len]))
        norm_cc = np.abs(cc[:valid_len]) / (win_e * m_std + 1e-6)
        return float(min(1.0, float(np.max(norm_cc))))
