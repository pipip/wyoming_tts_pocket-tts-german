"""Voice registry.

Two kinds of voices exist:

* **built-in** – shipped by Kyutai as pre-computed embeddings inside the
  ``pocket-tts-without-voice-cloning`` repository, one set per language.
* **custom** – cloned from an audio sample supplied by the user.

A cloned voice is stored as the *source audio*, not as a model state: the state
(a KV cache) has the shape of the model that produced it, so it is only valid
for one language variant. States are therefore exported per language into
``states/<language>.safetensors`` and rebuilt on demand when the variant changes.

    <voices_dir>/<slug>/voice.json
                       /source.<ext>
                       /states/german.safetensors
"""

from __future__ import annotations

import json
import logging
import re
import shutil
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from huggingface_hub import HfApi
from pocket_tts.utils.utils import _ORIGINS_OF_PREDEFINED_VOICES, get_predefined_voice

_LOGGER = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"[^a-z0-9_-]+")
_EMBEDDINGS_REPO = "kyutai/pocket-tts-without-voice-cloning"

# Audio extensions pocket-tts can read (non-wav needs soundfile, which we install).
SUPPORTED_AUDIO_SUFFIXES = frozenset({".wav", ".mp3", ".flac", ".ogg", ".opus", ".m4a"})

MAX_SOURCE_BYTES = 25 * 1024 * 1024


def slugify(name: str) -> str:
    """Turn a display name into an id usable as a directory and Wyoming voice name."""
    lowered = name.strip().lower()
    for src, dst in (("ä", "ae"), ("ö", "oe"), ("ü", "ue"), ("ß", "ss"), (" ", "_")):
        lowered = lowered.replace(src, dst)
    slug = _SLUG_RE.sub("-", lowered).strip("-_")
    return slug[:48]


@dataclass
class VoiceInfo:
    name: str
    display_name: str
    kind: str  # "builtin" | "custom"
    description: str | None = None
    created: float | None = None
    source_file: str | None = None
    languages: list[str] = field(default_factory=list)  # languages with a cached state

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "display_name": self.display_name,
            "kind": self.kind,
            "description": self.description,
            "created": self.created,
            "source_file": self.source_file,
            "languages": self.languages,
        }


class VoiceError(Exception):
    """Raised for user-fixable problems (bad name, unsupported file, ...)."""


class VoiceRegistry:
    """Filesystem-backed catalogue of built-in and cloned voices."""

    def __init__(self, voices_dir: Path) -> None:
        self.voices_dir = voices_dir
        self.voices_dir.mkdir(parents=True, exist_ok=True)
        self._builtin_cache: dict[str, list[str]] = {}

    # ------------------------------------------------------------------
    # built-in voices
    # ------------------------------------------------------------------

    def builtin_names(self, language: str) -> list[str]:
        """Names of the pre-computed embeddings that exist for ``language``.

        Which voices Kyutai ships differs per language, so ask the Hub instead of
        assuming. Falls back to the library's static catalogue when offline.
        """
        if language in self._builtin_cache:
            return self._builtin_cache[language]

        cache_file = self.voices_dir.parent / f"builtin-voices-{language}.json"
        prefix = f"languages/{language}/embeddings/"
        revision = get_predefined_voice(language, "probe").rsplit("@", 1)[-1]

        names: list[str] = []
        try:
            files = HfApi().list_repo_files(_EMBEDDINGS_REPO, revision=revision)
            names = sorted(
                path[len(prefix) : -len(".safetensors")]
                for path in files
                if path.startswith(prefix) and path.endswith(".safetensors")
            )
        except Exception as err:  # network, auth, rate limit ...
            _LOGGER.warning("Could not list built-in voices for %s: %s", language, err)

        if not names and cache_file.exists():
            try:
                names = json.loads(cache_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                names = []

        if not names:
            _LOGGER.warning("Falling back to the static built-in voice list")
            names = sorted(_ORIGINS_OF_PREDEFINED_VOICES)
        else:
            try:
                cache_file.write_text(json.dumps(names), encoding="utf-8")
            except OSError:
                pass

        self._builtin_cache[language] = names
        return names

    def builtin_infos(self, language: str) -> list[VoiceInfo]:
        return [
            VoiceInfo(name=name, display_name=name.replace("_", " ").title(), kind="builtin")
            for name in self.builtin_names(language)
        ]

    # ------------------------------------------------------------------
    # custom voices
    # ------------------------------------------------------------------

    def custom_dirs(self) -> list[Path]:
        return sorted(p for p in self.voices_dir.iterdir() if p.is_dir() and (p / "voice.json").exists())

    def custom_infos(self) -> list[VoiceInfo]:
        infos = []
        for directory in self.custom_dirs():
            info = self._read_info(directory)
            if info is not None:
                infos.append(info)
        return infos

    def custom_names(self) -> list[str]:
        return [info.name for info in self.custom_infos()]

    def get(self, name: str, language: str) -> VoiceInfo | None:
        directory = self.voices_dir / name
        if (directory / "voice.json").exists():
            return self._read_info(directory)
        if name in self.builtin_names(language):
            return VoiceInfo(name=name, display_name=name.title(), kind="builtin")
        return None

    def all_infos(self, language: str) -> list[VoiceInfo]:
        return self.custom_infos() + self.builtin_infos(language)

    def _read_info(self, directory: Path) -> VoiceInfo | None:
        try:
            data = json.loads((directory / "voice.json").read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as err:
            _LOGGER.warning("Skipping unreadable voice %s: %s", directory.name, err)
            return None

        states_dir = directory / "states"
        languages = (
            sorted(p.stem for p in states_dir.glob("*.safetensors")) if states_dir.exists() else []
        )
        return VoiceInfo(
            name=directory.name,
            display_name=data.get("display_name", directory.name),
            kind="custom",
            description=data.get("description"),
            created=data.get("created"),
            source_file=data.get("source_file"),
            languages=languages,
        )

    # ------------------------------------------------------------------
    # paths
    # ------------------------------------------------------------------

    def source_path(self, name: str) -> Path | None:
        directory = self.voices_dir / name
        if not directory.is_dir():
            return None
        for candidate in sorted(directory.glob("source.*")):
            return candidate
        return None

    def state_path(self, name: str, language: str) -> Path:
        return self.voices_dir / name / "states" / f"{language}.safetensors"

    def conditioning_for(self, name: str, language: str) -> str | Path:
        """What to hand to ``TTSModel.get_state_for_audio_prompt``.

        Prefers an exported state (fast), then the source audio (requires a
        voice-cloning capable model), then the built-in embedding name.
        """
        state = self.state_path(name, language)
        if state.exists():
            return state

        source = self.source_path(name)
        if source is not None:
            return source

        if name in self.builtin_names(language):
            return name

        raise VoiceError(f"Unknown voice: {name}")

    # ------------------------------------------------------------------
    # mutations
    # ------------------------------------------------------------------

    def create(
        self,
        display_name: str,
        audio: bytes,
        filename: str,
        description: str | None = None,
    ) -> VoiceInfo:
        """Store the source audio for a new cloned voice.

        The model state is exported separately by the engine, which owns the model.
        """
        slug = slugify(display_name)
        if not slug:
            raise VoiceError("The name contains no usable characters.")
        if (self.voices_dir / slug).exists():
            raise VoiceError(f"A voice named '{slug}' already exists.")
        if not audio:
            raise VoiceError("The audio file is empty.")
        if len(audio) > MAX_SOURCE_BYTES:
            raise VoiceError(f"The file is larger than {MAX_SOURCE_BYTES // (1024 * 1024)} MB.")

        suffix = Path(filename or "").suffix.lower() or ".wav"
        if suffix not in SUPPORTED_AUDIO_SUFFIXES:
            supported = ", ".join(sorted(SUPPORTED_AUDIO_SUFFIXES))
            raise VoiceError(f"Format {suffix} is not supported. Allowed: {supported}")

        directory = self.voices_dir / slug
        directory.mkdir(parents=True)
        try:
            (directory / f"source{suffix}").write_bytes(audio)
            (directory / "states").mkdir()
            (directory / "voice.json").write_text(
                json.dumps(
                    {
                        "display_name": display_name.strip() or slug,
                        "description": description,
                        "created": time.time(),
                        "source_file": filename,
                    },
                    indent=2,
                    ensure_ascii=False,
                ),
                encoding="utf-8",
            )
        except Exception:
            shutil.rmtree(directory, ignore_errors=True)
            raise

        info = self._read_info(directory)
        assert info is not None
        return info

    def update(self, name: str, display_name: str | None, description: str | None) -> VoiceInfo:
        directory = self.voices_dir / name
        metadata_file = directory / "voice.json"
        if not metadata_file.exists():
            raise VoiceError(f"'{name}' is not one of your own voices.")

        data = json.loads(metadata_file.read_text(encoding="utf-8"))
        if display_name is not None:
            data["display_name"] = display_name.strip() or name
        if description is not None:
            data["description"] = description
        metadata_file.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")

        info = self._read_info(directory)
        assert info is not None
        return info

    def delete(self, name: str) -> None:
        directory = self.voices_dir / name
        if not (directory / "voice.json").exists():
            raise VoiceError(f"'{name}' is a built-in voice and cannot be deleted.")
        shutil.rmtree(directory)

    def drop_states(self, languages: Iterable[str] | None = None) -> None:
        """Delete cached states, e.g. after a pocket-tts upgrade."""
        for directory in self.custom_dirs():
            states = directory / "states"
            if not states.exists():
                continue
            for state_file in states.glob("*.safetensors"):
                if languages is None or state_file.stem in languages:
                    state_file.unlink(missing_ok=True)
