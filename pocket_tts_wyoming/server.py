"""Entry point: runs the Wyoming server and the web UI in one event loop."""

from __future__ import annotations

import asyncio
import logging
from functools import partial
from importlib.metadata import PackageNotFoundError, version as package_version
from typing import Any

import uvicorn
from wyoming.server import AsyncServer

from pocket_tts_wyoming.config import Runtime, Settings
from pocket_tts_wyoming.engine import TtsEngine
from pocket_tts_wyoming.voices import VoiceRegistry
from pocket_tts_wyoming.web import create_app
from pocket_tts_wyoming.wyoming_handler import PocketTtsEventHandler

_LOGGER = logging.getLogger(__name__)


def _version() -> str:
    try:
        return package_version("pocket-tts")
    except PackageNotFoundError:
        return "unknown"


async def async_main() -> None:
    runtime = Runtime()
    logging.basicConfig(
        level=logging.DEBUG if runtime.debug else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    # These are extremely chatty at DEBUG level and drown out our own logs.
    for noisy in ("huggingface_hub", "httpcore", "httpx", "filelock", "urllib3", "multipart"):
        logging.getLogger(noisy).setLevel(logging.WARNING)

    runtime.ensure_dirs()
    settings = Settings.load(runtime.settings_path)
    settings.save(runtime.settings_path)  # only values that differ from the environment

    registry = VoiceRegistry(runtime.voices_dir)
    engine = TtsEngine(settings, registry)
    pocket_version = _version()

    _LOGGER.info(
        "pocket-tts %s | language=%s | data=%s", pocket_version, settings.language, runtime.data_dir
    )

    async def on_settings_change(changed: set[str]) -> dict[str, Any]:
        settings.save(runtime.settings_path)
        engine.apply_live_settings()
        if settings.needs_reload(changed) and engine.ready:
            _LOGGER.info("Reloading model because of: %s", ", ".join(sorted(changed)))
            await engine.reload()
            return {"reloaded": True}
        return {"reloaded": False}

    tasks = [asyncio.create_task(_load_engine(engine), name="load-model")]

    wyoming_uri = f"tcp://{runtime.wyoming_host}:{runtime.wyoming_port}"
    wyoming_server = AsyncServer.from_uri(wyoming_uri)
    _LOGGER.info("Wyoming server listening on %s", wyoming_uri)
    tasks.append(
        asyncio.create_task(
            wyoming_server.run(partial(PocketTtsEventHandler, engine, pocket_version)),
            name="wyoming",
        )
    )

    if runtime.web_enabled:
        app = create_app(engine, runtime, on_settings_change)
        config = uvicorn.Config(
            app,
            host=runtime.web_host,
            port=runtime.web_port,
            log_level="debug" if runtime.debug else "warning",
            access_log=runtime.debug,
        )
        _LOGGER.info("Web UI on http://%s:%d", runtime.web_host, runtime.web_port)
        tasks.append(asyncio.create_task(uvicorn.Server(config).serve(), name="web"))

    done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
    for task in pending:
        task.cancel()
    for task in done:
        # Surface whatever brought the service down.
        task.result()


async def _load_engine(engine: TtsEngine) -> None:
    """Load in the background so Home Assistant can connect during the first download."""
    try:
        await engine.start()
    except Exception:
        _LOGGER.exception("Model loading failed - the service stays up but cannot synthesise")


def main() -> None:
    try:
        asyncio.run(async_main())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
