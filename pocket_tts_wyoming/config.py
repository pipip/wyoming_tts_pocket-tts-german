"""Configuration: immutable runtime options from the environment plus
user-editable settings that are persisted to disk and changeable from the web UI."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

_LOGGER = logging.getLogger(__name__)

# Settings that can only be applied by reloading the model.
RELOAD_FIELDS = frozenset({"language", "quantize", "workers", "torch_threads"})


def _env(name: str, default: str) -> str:
    value = os.environ.get(name)
    return default if value is None or not value.strip() else value.strip()


def _env_bool(name: str, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _env_int(name: str, default: int) -> int:
    try:
        return int(_env(name, str(default)))
    except ValueError:
        _LOGGER.warning("Invalid integer in %s, using %s", name, default)
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(_env(name, str(default)))
    except ValueError:
        _LOGGER.warning("Invalid float in %s, using %s", name, default)
        return default


def _env_float_or_none(name: str) -> float | None:
    value = os.environ.get(name)
    if value is None or not value.strip():
        return None
    try:
        return float(value)
    except ValueError:
        _LOGGER.warning("Invalid float in %s, ignoring", name)
        return None


def _env_list_or_none(name: str) -> list[str] | None:
    """Comma separated list. Unset means "no restriction"."""
    value = os.environ.get(name)
    if value is None or not value.strip():
        return None
    return [item.strip() for item in value.split(",") if item.strip()]


@dataclass
class Runtime:
    """Options that are fixed for the lifetime of the container."""

    data_dir: Path = field(default_factory=lambda: Path(_env("PTTS_DATA_DIR", "/data")))
    wyoming_host: str = field(default_factory=lambda: _env("PTTS_WYOMING_HOST", "0.0.0.0"))
    wyoming_port: int = field(default_factory=lambda: _env_int("PTTS_WYOMING_PORT", 10200))
    web_host: str = field(default_factory=lambda: _env("PTTS_WEB_HOST", "0.0.0.0"))
    web_port: int = field(default_factory=lambda: _env_int("PTTS_WEB_PORT", 8080))
    web_enabled: bool = field(default_factory=lambda: _env_bool("PTTS_WEB_ENABLED", True))
    debug: bool = field(default_factory=lambda: _env_bool("PTTS_DEBUG", False))

    @property
    def voices_dir(self) -> Path:
        return self.data_dir / "voices"

    @property
    def settings_path(self) -> Path:
        return self.data_dir / "settings.json"

    def ensure_dirs(self) -> None:
        self.voices_dir.mkdir(parents=True, exist_ok=True)


@dataclass
class Settings:
    """Options the user can change at runtime. Persisted as JSON."""

    language: str = field(default_factory=lambda: _env("PTTS_LANGUAGE", "german"))
    language_tag: str = field(default_factory=lambda: _env("PTTS_LANGUAGE_TAG", "de-DE"))
    default_voice: str = field(default_factory=lambda: _env("PTTS_DEFAULT_VOICE", ""))
    quantize: bool = field(default_factory=lambda: _env_bool("PTTS_QUANTIZE", False))
    temperature: float | None = field(default_factory=lambda: _env_float_or_none("PTTS_TEMPERATURE"))
    lsd_decode_steps: int = field(default_factory=lambda: _env_int("PTTS_LSD_DECODE_STEPS", 1))
    # Extra 80 ms frames generated after the model signals end of speech.
    # 0 keeps pocket-tts' own estimate. Measured: raising this does not reliably
    # rescue a clipped word, and past ~8 frames the model invents noise, so it is
    # a knob rather than a default.
    frames_after_eos: int = field(default_factory=lambda: _env_int("PTTS_FRAMES_AFTER_EOS", 0))
    # Padding so players do not swallow the first or last moment of speech.
    # Short sentences start at full energy on sample zero, so without a lead-in
    # the opening consonant is what the player's ramp-up eats.
    leading_silence_ms: int = field(default_factory=lambda: _env_int("PTTS_LEADING_SILENCE_MS", 150))
    trailing_silence_ms: int = field(default_factory=lambda: _env_int("PTTS_TRAILING_SILENCE_MS", 300))
    # Output gain. The model leaves a lot of headroom and its voices differ by
    # more than 10 dB, so this is the knob for evening them out.
    volume: float = field(default_factory=lambda: _env_float("PTTS_VOLUME", 1.0))
    workers: int = field(default_factory=lambda: _env_int("PTTS_WORKERS", 1))
    torch_threads: int = field(default_factory=lambda: _env_int("PTTS_TORCH_THREADS", 0))
    auto_punctuation: str = field(default_factory=lambda: _env("PTTS_AUTO_PUNCTUATION", ".?!"))
    streaming: bool = field(default_factory=lambda: _env_bool("PTTS_STREAMING", True))
    # None = expose every built-in voice of the current language.
    exposed_builtin_voices: list[str] | None = field(
        default_factory=lambda: _env_list_or_none("PTTS_BUILTIN_VOICES")
    )
    # Voices whose state is built at startup instead of on first use.
    preload_voices: list[str] | None = field(
        default_factory=lambda: _env_list_or_none("PTTS_PRELOAD_VOICES")
    )

    # Environment variable behind each setting, for the override warning below.
    ENV_NAMES = {
        "language": "PTTS_LANGUAGE",
        "language_tag": "PTTS_LANGUAGE_TAG",
        "default_voice": "PTTS_DEFAULT_VOICE",
        "quantize": "PTTS_QUANTIZE",
        "temperature": "PTTS_TEMPERATURE",
        "lsd_decode_steps": "PTTS_LSD_DECODE_STEPS",
        "frames_after_eos": "PTTS_FRAMES_AFTER_EOS",
        "leading_silence_ms": "PTTS_LEADING_SILENCE_MS",
        "trailing_silence_ms": "PTTS_TRAILING_SILENCE_MS",
        "volume": "PTTS_VOLUME",
        "workers": "PTTS_WORKERS",
        "torch_threads": "PTTS_TORCH_THREADS",
        "auto_punctuation": "PTTS_AUTO_PUNCTUATION",
        "streaming": "PTTS_STREAMING",
        "exposed_builtin_voices": "PTTS_BUILTIN_VOICES",
        "preload_voices": "PTTS_PRELOAD_VOICES",
    }

    @classmethod
    def load(cls, path: Path) -> "Settings":
        """Environment defaults, overridden by anything stored on disk."""
        settings = cls()
        if not path.exists():
            return settings

        try:
            stored: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as err:
            _LOGGER.warning("Could not read %s (%s), using defaults", path, err)
            return settings

        defaults = asdict(settings)
        overridden = []
        for key, value in stored.items():
            if key not in defaults:
                _LOGGER.debug("Ignoring unknown setting %s", key)
                continue
            env_name = cls.ENV_NAMES.get(key)
            if value != defaults[key] and env_name and os.environ.get(env_name, "").strip():
                overridden.append(f"{env_name}={os.environ[env_name]} -> {key}={value!r}")
            setattr(settings, key, value)

        if overridden:
            # A recurring surprise: someone edits the compose file, restarts, and
            # nothing changes because the web UI already wrote that setting.
            _LOGGER.warning(
                "%s overrides these environment variables (change them in the web UI, "
                "or delete the file to go back to the environment): %s",
                path,
                "; ".join(overridden),
            )

        return settings

    def save(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        # Only persist what differs from the environment, so that untouched
        # settings keep following their PTTS_* variables after a restart.
        defaults = asdict(type(self)())
        data = {k: v for k, v in asdict(self).items() if v != defaults[k]}
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        tmp.replace(path)

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    def apply(self, changes: dict[str, Any]) -> set[str]:
        """Apply a partial update, returning the names of the fields that changed."""
        current = asdict(self)
        changed: set[str] = set()

        for key, value in changes.items():
            if key not in current:
                raise ValueError(f"Unknown setting: {key}")
            if current[key] == value:
                continue
            setattr(self, key, value)
            changed.add(key)

        return changed

    def needs_reload(self, changed: set[str]) -> bool:
        return bool(changed & RELOAD_FIELDS)
