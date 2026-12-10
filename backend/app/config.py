"""Application configuration, provider presets, and secure local settings persistence."""

from __future__ import annotations

import json
import os
import re
import sys
import threading
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

# Resolve base directories cleanly in both source mode and PyInstaller portable bundle
if getattr(sys, "frozen", False):
    PROJECT_ROOT = Path(sys.executable).resolve().parent
    BUNDLE_ROOT = Path(getattr(sys, "_MEIPASS", PROJECT_ROOT)).resolve()
else:
    PROJECT_ROOT = Path(__file__).resolve().parents[2]
    BUNDLE_ROOT = PROJECT_ROOT

DATA_DIR = PROJECT_ROOT / "data"
RECORDINGS_DIR = DATA_DIR / "recordings"
UPLOADS_DIR = DATA_DIR / "uploads"
EXPORTS_DIR = DATA_DIR / "exports"
DB_PATH = DATA_DIR / "meeting_ai.db"
ROOT_SETTINGS_PATH = PROJECT_ROOT / "settings.json"
SETTINGS_PATH = ROOT_SETTINGS_PATH if ROOT_SETTINGS_PATH.exists() else (DATA_DIR / "settings.json")
FRONTEND_DIST_DIR = BUNDLE_ROOT / "frontend" / "dist"


def ensure_data_dirs() -> None:
    for d in (DATA_DIR, RECORDINGS_DIR, UPLOADS_DIR, EXPORTS_DIR):
        d.mkdir(parents=True, exist_ok=True)


# Built-in 2026 provider presets (OpenAI-compatible / Gemini / Anthropic)
LLM_PROVIDER_PRESETS: list[dict[str, Any]] = [
    {
        "id": "openai",
        "name": "OpenAI (GPT-6.2)",
        "protocol": "openai",
        "base_url": "https://api.openai.com/v1",
        "models": ["gpt-6.2-sol", "gpt-6.2-astra", "gpt-6.1-terra"],
        "supports_vision": True,
        "supports_audio": False,
        "note": "gpt-6.2-sol 全能旗舰，gpt-6.2-astra 顶级深度推理",
    },
    {
        "id": "deepseek",
        "name": "DeepSeek",
        "protocol": "openai",
        "base_url": "https://api.deepseek.com",
        "models": ["deepseek-flash", "deepseek-v4-pro"],
        "supports_vision": True,
        "supports_audio": False,
        "note": "deepseek-flash 全能主力（国内直连 + 原生读图 + 按场景分档思考 + 超高磁盘缓存）",
    },
    {
        "id": "minimax",
        "name": "MiniMax",
        "protocol": "openai",
        "base_url": "https://api.minimaxi.com/v1",
        "models": ["MiniMax-M4", "MiniMax-M3.1-Flash", "MiniMax-M3"],
        "supports_vision": True,
        "supports_audio": False,
        "note": "MiniMax-M4 全能旗舰（high思考 + 1M上下文 + 原生读图 + 极低AI味）",
    },
    {
        "id": "kimi",
        "name": "Kimi",
        "protocol": "openai",
        "base_url": "https://api.moonshot.cn/v1",
        "models": ["kimi-k3.1-pro", "kimi-k3.1-pro-highspeed", "kimi-k3"],
        "supports_vision": True,
        "supports_audio": False,
        "note": "kimi-k3.1-pro 3T MoE 原生读图 1M 上下文",
    },
    {
        "id": "dashscope_qwen",
        "name": "阿里云百炼 / 千问",
        "protocol": "openai",
        "base_url": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "models": [
            "qwen4-max",
            "qwen3.5-omni-plus",
            "qwen3-omni-flash",
            "qwen3.6-plus",
        ],
        "supports_vision": True,
        "supports_audio": True,
        "note": "qwen4-max 旗舰读图，qwen3.5-omni-plus 原生听原声",
    },
    {
        "id": "gemini",
        "name": "Google Gemini",
        "protocol": "gemini",
        "base_url": "https://generativelanguage.googleapis.com/v1beta",
        "models": ["gemini-4-hydrogen", "gemini-3.8-flash", "gemini-3.5-flash"],
        "supports_vision": True,
        "supports_audio": True,
        "note": "原生 WAV 音频理解与多模态读图天花板",
    },
    {
        "id": "ant_ling",
        "name": "蚂蚁百灵 Ling",
        "protocol": "openai",
        "base_url": "https://api.ant-ling.com/v1",
        "models": ["Ling-3.2-flash"],
        "supports_vision": True,
        "supports_audio": False,
        "note": "Ling-3.2-flash 原生多模态 1M 上下文",
    },
    {
        "id": "glm",
        "name": "智谱 GLM",
        "protocol": "openai",
        "base_url": "https://open.bigmodel.cn/api/paas/v4",
        "models": ["glm-5.3", "glm-5v-turbo", "glm-5.3-flash"],
        "supports_vision": True,
        "supports_audio": False,
        "note": "glm-5.3 旗舰推理 / glm-5v-turbo 视觉",
    },
    {
        "id": "hunyuan",
        "name": "腾讯混元",
        "protocol": "openai",
        "base_url": "https://api.hunyuan.cloud.tencent.com/v1",
        "models": ["hunyuan-turbos-latest", "hunyuan-vision"],
        "supports_vision": True,
        "supports_audio": False,
        "note": "OpenAI 兼容接口",
    },
    {
        "id": "xiaomi_mimo",
        "name": "小米 MiMo",
        "protocol": "openai",
        "base_url": "https://api.xiaomimimo.com/v1",
        "models": ["mimo-v2-flash", "mimo-vl"],
        "supports_vision": True,
        "supports_audio": False,
        "note": "OpenAI 兼容接口",
    },
    {
        "id": "stepfun",
        "name": "阶跃星辰",
        "protocol": "openai",
        "base_url": "https://api.stepfun.com/v1",
        "models": ["step-2-16k", "step-1v-8k", "step-1o-audio"],
        "supports_vision": True,
        "supports_audio": True,
        "note": "OpenAI 兼容接口",
    },
    {
        "id": "anthropic",
        "name": "Anthropic Claude",
        "protocol": "anthropic",
        "base_url": "https://api.anthropic.com",
        "models": ["claude-opus-5-5", "claude-sonnet-5-5", "claude-fable-5-2"],
        "supports_vision": True,
        "supports_audio": False,
        "note": "Claude 5.5 旗舰推理与语言表达",
    },
    {
        "id": "custom_openai",
        "name": "自定义中转站",
        "protocol": "openai",
        "base_url": "https://api.openai.com/v1",
        "models": ["gpt-6.2-sol", "claude-opus-5-5", "deepseek-v4-pro"],
        "supports_vision": True,
        "supports_audio": False,
        "note": "支持任意 OpenAI 兼容聚合网关",
    },
]

STT_PROVIDER_PRESETS: list[dict[str, Any]] = [
    {
        "id": "soniox",
        "name": "Soniox",
        "rt_model": "stt-rt-v6",
        "async_model": "stt-async-v6",
        "note": "中英混说、重口音、15人分离、术语注入",
    },
    {
        "id": "assemblyai",
        "name": "AssemblyAI",
        "rt_model": "universal-streaming",
        "async_model": "best",
        "note": "海外备选",
    },
    {
        "id": "dashscope",
        "name": "阿里云百炼",
        "rt_model": "paraformer-realtime-v2",
        "async_model": "paraformer-v2",
        "note": "国内直连",
    },
]


class LLMSlotConfig(BaseModel):
    provider: str = "deepseek"
    protocol: Literal["openai", "gemini", "anthropic"] = "openai"
    base_url: str = "https://api.deepseek.com"
    api_key: str = ""
    model: str = "deepseek-flash"
    temperature: float = 0.2
    timeout_sec: float = 45.0
    max_tokens: int = 2048
    extra_headers: dict[str, str] = Field(default_factory=dict)


class STTConfig(BaseModel):
    provider: Literal["soniox", "assemblyai", "dashscope", "mock"] = "soniox"
    api_key: str = ""
    rt_model: str = "stt-rt-v6"
    async_model: str = "stt-async-v6"
    language_hints: list[str] = Field(default_factory=lambda: ["zh", "en"])
    enable_speaker_diarization: bool = True
    enable_endpoint_detection: bool = True
    ws_url_override: str = ""
    api_base_override: str = ""


class PipelineConfig(BaseModel):
    coalesce_sentence_pause_sec: float = 1.1
    coalesce_incomplete_pause_sec: float = 2.0
    coalesce_max_words: int = 120
    coalesce_max_chars: int = 240
    coalesce_max_duration_sec: float = 15.0
    refine_concurrency: int = 6
    refine_thinking: bool = False
    advisor_auto_push: bool = False
    advisor_min_words: int = 100
    advisor_cooldown_sec: int = 60
    digest_interval_utterances: int = 22
    digest_interval_sec: int = 300
    vad_silence_hold_sec: float = 6.0
    vad_energy_threshold: float = 0.005
    timeline_order: Literal["original_first", "translation_first"] = "original_first"


class AudioPreferences(BaseModel):
    default_mode: Literal["mic", "system", "dual"] = "dual"
    mic_device_index: int | None = None
    system_device_index: int | None = None
    echo_guard_enabled: bool = False
    dual_independent_stt: bool = True


class AppSettings(BaseModel):
    theme: Literal["paper", "dark"] = "paper"
    proxy_url: str = ""
    stt: STTConfig = Field(default_factory=STTConfig)
    llm_refine: LLMSlotConfig = Field(
        default_factory=lambda: LLMSlotConfig(
            provider="deepseek",
            protocol="openai",
            base_url="https://api.deepseek.com",
            model="deepseek-flash",
            temperature=0.2,
            timeout_sec=45.0,
            max_tokens=4096,
        )
    )
    llm_advisor: LLMSlotConfig = Field(
        default_factory=lambda: LLMSlotConfig(
            provider="deepseek",
            protocol="openai",
            base_url="https://api.deepseek.com",
            model="deepseek-flash",
            temperature=0.3,
            timeout_sec=180.0,
            max_tokens=12288,
        )
    )
    llm_vision: LLMSlotConfig = Field(
        default_factory=lambda: LLMSlotConfig(
            provider="deepseek",
            protocol="openai",
            base_url="https://api.deepseek.com",
            model="deepseek-flash",
            temperature=0.25,
            timeout_sec=150.0,
            max_tokens=12288,
        )
    )
    llm_audio: LLMSlotConfig = Field(
        default_factory=lambda: LLMSlotConfig(
            provider="dashscope_qwen",
            protocol="openai",
            base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
            model="qwen3.5-omni-plus",
            temperature=0.15,
            timeout_sec=60.0,
            max_tokens=2048,
        )
    )
    pipeline: PipelineConfig = Field(default_factory=PipelineConfig)
    audio: AudioPreferences = Field(default_factory=AudioPreferences)


_MASK_RE = re.compile(r"^(.{3,6})(.*)(.{4})$")


def mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 8:
        return "****"
    return f"{value[:4]}****{value[-4:]}"


def is_masked_placeholder(value: str) -> bool:
    return "****" in value


def _same_url_host(url_a: str, url_b: str) -> bool:
    from urllib.parse import urlparse

    a = (urlparse((url_a or "").strip()).hostname or "").lower()
    b = (urlparse((url_b or "").strip()).hostname or "").lower()
    return a == b


class SettingsManager:
    def __init__(self, path: Path = SETTINGS_PATH) -> None:
        self.path = path
        self._lock = threading.Lock()
        self._settings = self._load()

    def _load(self) -> AppSettings:
        ensure_data_dirs()
        if self.path.exists():
            try:
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                return AppSettings.model_validate(raw)
            except Exception as exc:
                import logging, time

                logger = logging.getLogger("meeting_ai.config")
                try:
                    backup = self.path.with_name(f"{self.path.name}.corrupt.{int(time.time())}")
                    self.path.replace(backup)
                    logger.error("Corrupted settings.json backed up to %s: %s", backup, exc)
                except Exception:
                    logger.error("Failed to parse settings.json: %s", exc)
        return AppSettings()

    @property
    def current(self) -> AppSettings:
        return self._settings

    def save(self, incoming: dict[str, Any]) -> AppSettings:
        """Atomically merge and persist incoming settings while preserving masked secrets safely."""
        with self._lock:
            current_dict = self._settings.model_dump()
            merged = self._deep_merge_preserve_secrets(current_dict, incoming)
            # Guard against cross-host / cross-provider secret carryover when frontend holds masked placeholder
            stt_in = incoming.get("stt")
            if isinstance(stt_in, dict) and isinstance(merged.get("stt"), dict):
                in_key = str(stt_in.get("api_key") or "")
                old_stt = current_dict.get("stt") or {}
                if is_masked_placeholder(in_key):
                    if stt_in.get("provider") and stt_in.get("provider") != old_stt.get("provider"):
                        merged["stt"]["api_key"] = ""
                    elif stt_in.get("ws_url_override") is not None and not _same_url_host(
                        str(stt_in.get("ws_url_override") or ""),
                        str(old_stt.get("ws_url_override") or ""),
                    ):
                        merged["stt"]["api_key"] = ""

            # Support cloning real secret between LLM slots when UI only holds masked placeholders
            for slot_name in ("llm_refine", "llm_advisor", "llm_vision", "llm_audio"):
                slot_in = incoming.get(slot_name)
                if not isinstance(slot_in, dict):
                    continue
                old_slot = current_dict.get(slot_name) or {}
                in_key = str(slot_in.get("api_key") or "")
                src_slot = slot_in.get("clone_key_from")
                if src_slot in ("llm_refine", "llm_advisor", "llm_vision", "llm_audio"):
                    src_key = (merged.get(src_slot) or {}).get("api_key", "")
                    if src_key and isinstance(merged.get(slot_name), dict):
                        merged[slot_name]["api_key"] = src_key
                elif is_masked_placeholder(in_key) and slot_in.get("base_url"):
                    if not _same_url_host(str(slot_in["base_url"]), str(old_slot.get("base_url") or "")):
                        merged[slot_name]["api_key"] = ""
                if isinstance(merged.get(slot_name), dict):
                    merged[slot_name].pop("clone_key_from", None)

            validated = AppSettings.model_validate(merged)
            ensure_data_dirs()
            payload = json.dumps(validated.model_dump(), ensure_ascii=False, indent=2)
            tmp_path = self.path.with_suffix(self.path.suffix + ".tmp")
            with open(tmp_path, "w", encoding="utf-8") as fp:
                fp.write(payload)
                fp.flush()
                os.fsync(fp.fileno())
            os.replace(tmp_path, self.path)
            self._settings = validated
            return validated

    def to_masked_dict(self) -> dict[str, Any]:
        data = self._settings.model_dump()
        if data["stt"].get("api_key"):
            data["stt"]["api_key"] = mask_secret(data["stt"]["api_key"])
            data["stt"]["has_api_key"] = True
        else:
            data["stt"]["has_api_key"] = False
        for slot in ("llm_refine", "llm_advisor", "llm_vision", "llm_audio"):
            key = data[slot].get("api_key", "")
            data[slot]["has_api_key"] = bool(key)
            data[slot]["api_key"] = mask_secret(key) if key else ""
        return data

    def _deep_merge_preserve_secrets(
        self, base: dict[str, Any], patch: dict[str, Any]
    ) -> dict[str, Any]:
        result = dict(base)
        for k, v in patch.items():
            if k in ("has_api_key", "clone_key_from"):
                continue
            if isinstance(v, dict) and isinstance(result.get(k), dict):
                result[k] = self._deep_merge_preserve_secrets(result[k], v)
            elif k == "api_key" and isinstance(v, str) and is_masked_placeholder(v):
                # Preserve original secret when frontend sends back masked value
                continue
            else:
                result[k] = v
        return result


settings_manager = SettingsManager()
