"""HTTP API and web UI."""

from __future__ import annotations

import logging
import struct
from pathlib import Path
from typing import Any, AsyncIterator

from fastapi import Body, FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from pocket_tts_wyoming.config import Runtime, Settings
from pocket_tts_wyoming.engine import CHANNELS, SAMPLE_WIDTH, EngineError, TtsEngine, available_languages
from pocket_tts_wyoming.voices import VoiceError, slugify

_LOGGER = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"

SAMPLE_TEXTS = {
    "german": "Hallo, ich bin deine neue Stimme für Home Assistant. Die Wohnzimmerlampe ist jetzt eingeschaltet.",
    "english": "Hello, I am your new voice for Home Assistant. The living room light is now on.",
    "french": "Bonjour, je suis votre nouvelle voix pour Home Assistant.",
    "italian": "Ciao, sono la tua nuova voce per Home Assistant.",
    "spanish": "Hola, soy tu nueva voz para Home Assistant.",
    "portuguese": "Olá, eu sou a sua nova voz para o Home Assistant.",
}


def sample_text_for(language: str) -> str:
    for key, text in SAMPLE_TEXTS.items():
        if language.startswith(key):
            return text
    return SAMPLE_TEXTS["english"]


def streaming_wav_header(sample_rate: int) -> bytes:
    """A WAV header with placeholder sizes, patched by the client once complete."""
    byte_rate = sample_rate * CHANNELS * SAMPLE_WIDTH
    return b"".join(
        [
            b"RIFF",
            struct.pack("<I", 0xFFFFFFFF),
            b"WAVEfmt ",
            struct.pack("<IHHIIHH", 16, 1, CHANNELS, sample_rate, byte_rate, CHANNELS * SAMPLE_WIDTH, SAMPLE_WIDTH * 8),
            b"data",
            struct.pack("<I", 0xFFFFFFFF),
        ]
    )


def create_app(engine: TtsEngine, runtime: Runtime, on_settings_change) -> FastAPI:
    app = FastAPI(title="Pocket TTS for Home Assistant", docs_url="/api/docs", redoc_url=None)

    # ------------------------------------------------------------------
    # UI
    # ------------------------------------------------------------------

    @app.get("/", response_class=HTMLResponse)
    async def index() -> str:
        return (STATIC_DIR / "index.html").read_text(encoding="utf-8")

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")

    # ------------------------------------------------------------------
    # status & settings
    # ------------------------------------------------------------------

    @app.get("/health")
    async def health() -> dict[str, Any]:
        return {"status": "ok" if engine.ready else "loading"}

    @app.get("/api/status")
    async def status() -> dict[str, Any]:
        info = engine.status()
        info["wyoming"] = {"host": runtime.wyoming_host, "port": runtime.wyoming_port}
        info["sample_text"] = sample_text_for(engine.settings.language)
        return info

    @app.get("/api/settings")
    async def get_settings() -> dict[str, Any]:
        return {"settings": engine.settings.as_dict(), "languages": available_languages()}

    @app.post("/api/settings")
    async def post_settings(changes: dict[str, Any] = Body(...)) -> dict[str, Any]:
        _validate_settings(changes)
        try:
            changed = engine.settings.apply(changes)
        except ValueError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

        result = await on_settings_change(changed)

        # A model switch rebuilds cloned voices from their recordings, which is
        # impossible without the cloning model. Say so instead of letting the
        # user discover it the next time Home Assistant speaks.
        blocked = [info.name for info in engine.registry.custom_infos() if not engine.usable(info)[0]]
        warning = None
        if blocked:
            warning = (
                f"These cloned voices cannot be used with '{engine.settings.language}': "
                f"{', '.join(blocked)}. Rebuilding them needs the voice cloning model - "
                f"set HF_TOKEN, or switch back to the previous model."
            )

        return {
            "settings": engine.settings.as_dict(),
            "changed": sorted(changed),
            "warning": warning,
            **result,
        }

    # ------------------------------------------------------------------
    # voices
    # ------------------------------------------------------------------

    @app.get("/api/voices")
    async def list_voices() -> dict[str, Any]:
        settings = engine.settings
        exposed = {info.name for info in engine.exposed_voices()}
        voices = []
        for info in engine.registry.all_infos(settings.language):
            usable, reason = engine.usable(info)
            entry = info.to_dict()
            entry["exposed"] = info.name in exposed
            entry["ready"] = info.kind == "builtin" or settings.language in info.languages
            entry["usable"] = usable
            entry["blocked_reason"] = reason
            voices.append(entry)

        return {"voices": voices, "default": engine.default_voice()}

    @app.post("/api/voices")
    async def create_voice(
        name: str = Form(...),
        description: str | None = Form(None),
        file: UploadFile = File(...),
    ) -> dict[str, Any]:
        if not engine.has_voice_cloning:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Voice cloning is unavailable. Accept the terms at "
                    "https://huggingface.co/kyutai/pocket-tts and set HF_TOKEN."
                ),
            )

        audio = await file.read()
        try:
            info = engine.registry.create(
                name,
                audio,
                file.filename or "voice.wav",
                description,
                language=engine.settings.language,
            )
        except VoiceError as err:
            raise HTTPException(status_code=400, detail=str(err)) from err

        # A voice of the same name may have been deleted earlier in this process.
        engine.invalidate_voice(info.name)
        try:
            info = await engine.clone(info)
        except Exception as err:
            engine.registry.delete(info.name)
            engine.invalidate_voice(info.name)
            raise HTTPException(status_code=400, detail=f"The voice could not be created: {err}") from err

        return info.to_dict()

    @app.patch("/api/voices/{name}")
    async def patch_voice(name: str, changes: dict[str, Any] = Body(...)) -> dict[str, Any]:
        _check_voice_name(name)
        try:
            info = engine.registry.update(
                name, changes.get("display_name"), changes.get("description")
            )
        except VoiceError as err:
            raise HTTPException(status_code=404, detail=str(err)) from err
        return info.to_dict()

    @app.delete("/api/voices/{name}")
    async def delete_voice(name: str) -> dict[str, str]:
        _check_voice_name(name)
        try:
            engine.registry.delete(name)
        except VoiceError as err:
            raise HTTPException(status_code=404, detail=str(err)) from err

        engine.invalidate_voice(name)
        if engine.settings.default_voice == name:
            engine.settings.default_voice = ""
            engine.settings.save(runtime.settings_path)

        return {"status": "deleted"}

    @app.get("/api/voices/{name}/source")
    async def voice_source(name: str) -> FileResponse:
        _check_voice_name(name)
        source = engine.registry.source_path(name)
        if source is None:
            raise HTTPException(status_code=404, detail="No source audio stored for this voice.")
        return FileResponse(source)

    # ------------------------------------------------------------------
    # synthesis
    # ------------------------------------------------------------------

    @app.post("/api/synthesize")
    async def synthesize(payload: dict[str, Any] = Body(...)) -> StreamingResponse:
        text = (payload.get("text") or "").strip()
        voice = payload.get("voice") or None
        if not text:
            raise HTTPException(status_code=400, detail="No text given.")
        if len(text) > 5000:
            raise HTTPException(status_code=400, detail="Text is too long (5000 characters maximum).")
        if not engine.ready:
            raise HTTPException(status_code=503, detail="The model is still loading.")

        # Prepare the voice before the response starts. Once the WAV header is on
        # the wire the status code is fixed, and a failure would reach the browser
        # as silence instead of a message.
        resolved = engine.resolve_voice(voice)
        try:
            await engine.ensure_state(resolved)
        except (EngineError, VoiceError) as err:
            raise HTTPException(status_code=409, detail=str(err)) from err
        except Exception as err:
            _LOGGER.exception("Preparing voice '%s' failed", resolved)
            raise HTTPException(status_code=500, detail=str(err)) from err

        async def body() -> AsyncIterator[bytes]:
            yield streaming_wav_header(engine.sample_rate)
            yield engine.leading_silence()
            try:
                async for chunk in engine.stream(text, resolved):
                    yield chunk
            except (EngineError, VoiceError) as err:
                _LOGGER.error("Synthesis failed: %s", err)
                # The header is already on the wire; log and end the stream.
                return
            yield engine.trailing_silence()

        return StreamingResponse(
            body(),
            media_type="audio/wav",
            headers={"X-Sample-Rate": str(engine.sample_rate), "Cache-Control": "no-store"},
        )

    return app


def _check_voice_name(name: str) -> None:
    """Reject anything that is not a plain voice id before it reaches the filesystem."""
    if name != slugify(name):
        raise HTTPException(status_code=400, detail=f"Invalid voice name: {name}")


def _numeric(changes: dict[str, Any], key: str, cast, low, high) -> None:
    """Validate a numeric setting and store it with the right type.

    Values arrive as JSON, so a client can send "2" where 2 is meant; keeping the
    string would break arithmetic on it later.
    """
    if key not in changes:
        return
    try:
        value = cast(changes[key])
    except (TypeError, ValueError) as err:
        raise HTTPException(status_code=400, detail=f"{key} must be a number.") from err
    if not low <= value <= high:
        raise HTTPException(status_code=400, detail=f"{key} must be between {low} and {high}.")
    changes[key] = value


def _validate_settings(changes: dict[str, Any]) -> None:
    if "language" in changes and changes["language"] not in available_languages():
        raise HTTPException(status_code=400, detail=f"Unknown language: {changes['language']}")

    _numeric(changes, "workers", int, 1, 8)
    _numeric(changes, "lsd_decode_steps", int, 1, 16)
    _numeric(changes, "torch_threads", int, 0, 32)
    _numeric(changes, "frames_after_eos", int, 0, 12)
    _numeric(changes, "leading_silence_ms", int, 0, 2000)
    _numeric(changes, "trailing_silence_ms", int, 0, 2000)
    _numeric(changes, "volume", float, 0.1, 8.0)
    if changes.get("temperature") is not None:
        _numeric(changes, "temperature", float, 0.05, 2.0)

    voices = changes.get("exposed_builtin_voices")
    if voices is not None and not (
        isinstance(voices, list) and all(isinstance(v, str) for v in voices)
    ):
        raise HTTPException(
            status_code=400, detail="exposed_builtin_voices must be a list of names or null."
        )
