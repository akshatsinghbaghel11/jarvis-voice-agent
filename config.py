from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
load_dotenv(BASE_DIR / ".env")


def _get_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _get_int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return int(raw.strip())
    except ValueError:
        return default


def _get_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    try:
        return float(raw.strip())
    except ValueError:
        return default


@dataclass
class Settings:
    gemini_api_key: str = field(default_factory=lambda: os.getenv("GEMINI_API_KEY", "").strip())
    gemini_model: str = field(default_factory=lambda: os.getenv("GEMINI_MODEL", "gemini-3.8-flash").strip())
    gemini_fallback_models: list[str] = field(
        default_factory=lambda: [
            m.strip()
            for m in os.getenv("GEMINI_FALLBACK_MODELS", "gemini-3.5-flash,gemini-3.5-flash-lite").split(",")
            if m.strip()
        ]
    )

    # Wake words (comma-separated, matched case-insensitively)
    wake_words: list[str] = field(
        default_factory=lambda: [
            w.strip().lower()
            for w in os.getenv("WAKE_WORDS", "hey jarvis,jarvis").split(",")
            if w.strip()
        ]
    )

    # Mode: "live" (real-time Gemini Live 1 WebSocket voice) or "classic" (GPU Whisper + Gemini + TTS)
    voice_mode: str = field(default_factory=lambda: os.getenv("VOICE_MODE", "live").strip().lower())
    live_model: str = field(default_factory=lambda: os.getenv("LIVE_MODEL", "gemini-live-1").strip())
    live_voice: str = field(default_factory=lambda: os.getenv("LIVE_VOICE", "en-in-podcaster-1").strip())
    live_language: str = field(default_factory=lambda: os.getenv("LIVE_LANGUAGE", "en-IN").strip())
    live_echo_guard: bool = field(default_factory=lambda: _get_bool("LIVE_ECHO_GUARD", True))

    # Local speech-to-text (faster-whisper, used in classic mode)
    stt_model: str = field(default_factory=lambda: os.getenv("STT_MODEL", "base.en").strip())
    stt_device: str = field(default_factory=lambda: os.getenv("STT_DEVICE", "auto").strip().lower())
    stt_language: str = field(default_factory=lambda: os.getenv("STT_LANGUAGE", "en").strip())

    # Text-to-speech: "sapi" (instant offline Windows voice) or "edge" (neural voice, slightly slower)
    tts_engine: str = field(default_factory=lambda: os.getenv("TTS_ENGINE", "sapi").strip().lower())
    tts_voice: str = field(default_factory=lambda: os.getenv("TTS_VOICE", "en-US-AriaNeural").strip())

    # Audio capture / Voice Activity Detection
    audio_sample_rate: int = field(default_factory=lambda: _get_int("AUDIO_SAMPLE_RATE", 16000))
    vad_energy_threshold: float = field(default_factory=lambda: _get_float("VAD_ENERGY_THRESHOLD", 0.004))
    silence_duration_sec: float = field(default_factory=lambda: _get_float("SILENCE_DURATION_SEC", 0.7))
    max_command_sec: float = field(default_factory=lambda: _get_float("MAX_COMMAND_SEC", 12.0))
    max_wake_chunk_sec: float = field(default_factory=lambda: _get_float("MAX_WAKE_CHUNK_SEC", 5.0))

    # Agent & safety settings
    fast_path_enabled: bool = field(default_factory=lambda: _get_bool("FAST_PATH_ENABLED", True))
    confirm_risky_actions: bool = field(default_factory=lambda: _get_bool("CONFIRM_RISKY_ACTIONS", True))
    max_agent_steps: int = field(default_factory=lambda: _get_int("MAX_AGENT_STEPS", 15))
    screenshot_max_width: int = field(default_factory=lambda: _get_int("SCREENSHOT_MAX_WIDTH", 1280))
    log_file: Path = field(default_factory=lambda: BASE_DIR / "logs" / "agent.log")


settings = Settings()
