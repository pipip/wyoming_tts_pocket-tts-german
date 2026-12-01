"""The TTS engine: owns the pocket-tts models and turns text into PCM.

pocket-tts generation is single threaded and not re-entrant per model instance,
so a small pool of identical models is kept and borrowed for the duration of one
request. With the default pool size of one, the Wyoming server and the web UI
simply take turns.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from queue import Queue
from typing import AsyncIterator, Any

import torch
try:
    import torch.backends.nnpack as _nnpack
    _nnpack.set_flags(False)
except Exception:  # ältere PyTorch-Version ohne diese Funktion
    pass

from pocket_tts.models.tts_model import TTSModel, export_model_state
from pocket_tts.utils.config import CONFIGS_DIR

from pocket_tts_wyoming.config import Settings
from pocket_tts_wyoming.text_rewrites import normalize_for_tts
from pocket_tts_wyoming.voices import VoiceError, VoiceInfo, VoiceRegistry

_LOGGER = logging.getLogger(__name__)

STATE_CACHE_SIZE = 4
SAMPLE_WIDTH = 2
CHANNELS = 1


def available_languages() -> list[str]:
    """Language/variant names shipped with the installed pocket-tts."""
    return sorted(p.stem for p in CONFIGS_DIR.glob("*.yaml"))


# Level above which the soft knee starts bending peaks instead of cutting them.
SOFT_CLIP_KNEE = 0.8


def to_pcm(chunk: torch.Tensor, gain: float = 1.0) -> tuple[bytes, int]:
    """Float32 audio in [-1, 1] to little-endian 16 bit PCM, with optional gain.

    Peaks vary by more than 10 dB between generations of the same sentence, so a
    gain that is fine most of the time will occasionally overshoot. Everything
    below the knee passes through untouched and louder peaks are bent smoothly
    rather than chopped flat, which would rasp. Returns the sample bytes and how
    many samples needed that treatment.
    """
    samples = chunk.detach().to(torch.float32).flatten()
    if gain != 1.0:
        samples = samples * gain

    over = samples.abs() > SOFT_CLIP_KNEE
    clipped = int(torch.count_nonzero(over))
    if clipped:
        headroom = 1.0 - SOFT_CLIP_KNEE
        excess = (samples.abs() - SOFT_CLIP_KNEE).clamp(min=0.0)
        bent = SOFT_CLIP_KNEE + headroom * torch.tanh(excess / headroom)
        samples = torch.where(over, torch.sign(samples) * bent, samples)

    return (samples.clamp(-1.0, 1.0) * 32767.0).to(torch.int16).numpy().tobytes(), clipped


class EngineError(Exception):
    pass


class TtsEngine:
    def __init__(self, settings: Settings, registry: VoiceRegistry) -> None:
        self.settings = settings
        self.registry = registry

        self._pool: Queue[TTSModel] = Queue()
        self._models: list[TTSModel] = []
        self._states: OrderedDict[tuple[str, str], dict] = OrderedDict()
        self._states_lock = threading.Lock()
        self._swap_lock = asyncio.Lock()
        self._loading = False
        self._load_error: str | None = None
        self._last_rtf: float | None = None
        self._model_default_temp: float = 0.7

    # ------------------------------------------------------------------
    # lifecycle
    # ------------------------------------------------------------------

    @property
    def ready(self) -> bool:
        return bool(self._models)

    @property
    def sample_rate(self) -> int:
        if not self._models:
            return 24000
        return self._models[0].sample_rate

    @property
    def has_voice_cloning(self) -> bool:
        return bool(self._models) and bool(getattr(self._models[0], "has_voice_cloning", False))

    async def start(self) -> None:
        await self._load_models()
        await self._preload_states()

    async def _load_models(self) -> None:
        settings = self.settings
        self._loading = True
        self._load_error = None
        started = time.monotonic()

        try:
            models = await asyncio.get_running_loop().run_in_executor(
                None, self._build_models, settings
            )
        except Exception as err:
            self._load_error = str(err)
            self._loading = False
            _LOGGER.exception("Model could not be loaded")
            raise EngineError(str(err)) from err

        self._models = models
        if settings.temperature is None:
            # Remember what the config recommends so the UI can go back to it.
            self._model_default_temp = float(models[0].temp)
        self._pool = Queue()
        for model in models:
            self._pool.put(model)
        with self._states_lock:
            self._states.clear()
        self._loading = False

        _LOGGER.info(
            "Loaded %d model instance(s) for '%s'%s in %.1fs (voice cloning: %s)",
            len(models),
            settings.language,
            " (int8)" if settings.quantize else "",
            time.monotonic() - started,
            "yes" if self.has_voice_cloning else "no",
        )
        if not self.has_voice_cloning:
            _LOGGER.warning(
                "Voice cloning is unavailable: accept the terms at "
                "https://huggingface.co/kyutai/pocket-tts and pass a token via HF_TOKEN."
            )

    def _build_models(self, settings: Settings) -> list[TTSModel]:
        if settings.torch_threads > 0:
            torch.set_num_threads(settings.torch_threads)

        kwargs: dict[str, Any] = {
            "language": settings.language,
            "lsd_decode_steps": settings.lsd_decode_steps,
            "quantize": settings.quantize,
        }
        # Passing temp=None is documented but rejected by the runtime type check;
        # leaving it out selects the config's recommended temperature.
        if settings.temperature is not None:
            kwargs["temp"] = settings.temperature

        models = []
        for index in range(max(1, settings.workers)):
            _LOGGER.info("Loading model %d/%d (%s)", index + 1, settings.workers, settings.language)
            models.append(TTSModel.load_model(**kwargs))
        return models

    async def _preload_states(self) -> None:
        names = self.settings.preload_voices
        if names is None:
            default = self.default_voice()
            names = [default] if default else []

        for name in names:
            try:
                await self.ensure_state(name)
                _LOGGER.info("Preloaded voice '%s'", name)
            except Exception as err:
                _LOGGER.warning("Could not preload voice '%s': %s", name, err)

    async def reload(self) -> None:
        """Rebuild the model pool, e.g. after a language or quantization change.

        Requests that are already running keep the pool they borrowed from; the
        old models are dropped once they finish.
        """
        async with self._swap_lock:
            await self._load_models()
            await self._preload_states()

    @contextmanager
    def _borrow(self):
        """Take a model out of the pool and return it to the *same* pool.

        Holding on to the queue matters across a reload: an in-flight request
        must not hand a stale model to the new pool.
        """
        pool = self._pool
        model = pool.get()
        try:
            yield model
        finally:
            pool.put(model)

    def apply_live_settings(self) -> None:
        """Push settings that do not need a reload onto the loaded models."""
        for model in self._models:
            # Clearing the temperature restores the value the model config recommends.
            model.temp = (
                self.settings.temperature
                if self.settings.temperature is not None
                else self._model_default_temp
            )
            model.lsd_decode_steps = self.settings.lsd_decode_steps

    def invalidate_voice(self, voice_name: str) -> None:
        """Forget cached states of a voice that was deleted or replaced."""
        with self._states_lock:
            for key in [k for k in self._states if k[1] == voice_name]:
                del self._states[key]

    # ------------------------------------------------------------------
    # voices
    # ------------------------------------------------------------------

    def default_voice(self) -> str:
        configured = (self.settings.default_voice or "").strip()
        known = {info.name for info in self.registry.all_infos(self.settings.language)}
        if configured and configured in known:
            return configured

        for fallback in ("juergen", "alba"):
            if fallback in known:
                return fallback

        return next(iter(sorted(known)), "")

    def exposed_voices(self) -> list[VoiceInfo]:
        """Voices advertised over Wyoming (custom ones always, built-ins optionally filtered)."""
        allowed = self.settings.exposed_builtin_voices
        infos = self.registry.custom_infos()
        for info in self.registry.builtin_infos(self.settings.language):
            if allowed is None or info.name in allowed:
                infos.append(info)
        return infos

    def resolve_voice(self, voice_name: str | None) -> str:
        """The voice that will actually be spoken with."""
        voice = voice_name or self.default_voice()
        if self.registry.get(voice, self.settings.language) is None:
            # Home Assistant may still hold the name of a deleted voice; speaking
            # with the default one beats failing the whole pipeline.
            fallback = self.default_voice()
            _LOGGER.warning("Unknown voice '%s', falling back to '%s'", voice, fallback)
            voice = fallback
        return voice

    def usable(self, info: VoiceInfo) -> tuple[bool, str | None]:
        """Whether a voice can be spoken with right now, and why not."""
        language = self.settings.language
        if info.kind == "builtin" or language in info.languages:
            return True, None
        if not self.has_voice_cloning:
            return False, (
                f"Not prepared for model '{language}'. Rebuilding it from the "
                f"recording needs the voice cloning model - set HF_TOKEN."
            )
        return True, None

    async def ensure_state(self, voice_name: str) -> None:
        """Make sure the voice can be used, building its state if necessary."""
        await asyncio.get_running_loop().run_in_executor(None, self._state_for, voice_name)

    def _state_for(self, voice_name: str) -> dict:
        language = self.settings.language
        key = (language, voice_name)

        with self._states_lock:
            state = self._states.get(key)
            if state is not None:
                self._states.move_to_end(key)
                return state

        conditioning = self.registry.conditioning_for(voice_name, language)
        if isinstance(conditioning, Path) and not conditioning.exists():
            raise VoiceError(f"Source audio for voice '{voice_name}' is missing.")

        if isinstance(conditioning, Path) and conditioning.suffix != ".safetensors":
            # Rebuilding a clone from its recording needs the gated cloning model.
            # Without it pocket-tts would raise deep inside generation, where the
            # error can no longer reach the client.
            if not self.has_voice_cloning:
                raise VoiceError(
                    f"Voice '{voice_name}' has no prepared state for model "
                    f"'{language}' yet, and rebuilding it needs the voice cloning "
                    f"model. Set HF_TOKEN (after accepting the terms at "
                    f"https://huggingface.co/kyutai/pocket-tts) and restart, or "
                    f"switch back to a model this voice was already prepared for."
                )

        with self._borrow() as model:
            _LOGGER.info("Building state for voice '%s' from %s", voice_name, conditioning)
            state = model.get_state_for_audio_prompt(conditioning, truncate=True)

            # Cache the (slow) audio encoding of a cloned voice on disk.
            state_file = self.registry.state_path(voice_name, language)
            source = self.registry.source_path(voice_name)
            if source is not None and not state_file.exists():
                state_file.parent.mkdir(parents=True, exist_ok=True)
                export_model_state(state, state_file)
                _LOGGER.info("Exported %s", state_file)

        with self._states_lock:
            self._states[key] = state
            self._states.move_to_end(key)
            while len(self._states) > STATE_CACHE_SIZE:
                self._states.popitem(last=False)

        return state

    async def clone(self, info: VoiceInfo) -> VoiceInfo:
        """Build and persist the state of a freshly uploaded voice."""
        if not self.has_voice_cloning:
            raise EngineError(
                "Voice cloning is unavailable. Accept the terms at "
                "https://huggingface.co/kyutai/pocket-tts and set HF_TOKEN."
            )
        await self.ensure_state(info.name)
        refreshed = self.registry.get(info.name, self.settings.language)
        return refreshed or info

    # ------------------------------------------------------------------
    # synthesis
    # ------------------------------------------------------------------

    def _silence(self, milliseconds: int) -> bytes:
        samples = int(self.sample_rate * max(0, milliseconds) / 1000)
        return bytes(samples * SAMPLE_WIDTH * CHANNELS)

    def leading_silence(self) -> bytes:
        """Padding for the start of a response.

        Short sentences begin at full amplitude on the very first sample, so a
        player that ramps up eats the opening consonant instead.
        """
        return self._silence(self.settings.leading_silence_ms)

    def trailing_silence(self) -> bytes:
        """Padding for the end of a response.

        Players routinely swallow the last few milliseconds; pocket-tts' own CLI
        appends silence for the same reason.
        """
        return self._silence(self.settings.trailing_silence_ms)

    def prepare_text(self, text: str) -> str:
        # Numbers, prices, URLs and similar are rewritten into speakable text first
        # (PTTS_NORMALIZE / PTTS_REWRITES, see text_rewrites.py).
        text = normalize_for_tts(text, self.settings.language_tag.split("-")[0])
        cleaned = " ".join(text.strip().split())
        punctuation = self.settings.auto_punctuation
        if cleaned and punctuation and cleaned[-1] not in punctuation:
            cleaned += punctuation[0]
        return cleaned

    async def stream(self, text: str, voice_name: str | None = None) -> AsyncIterator[bytes]:
        """Yield 16 bit PCM chunks as they are generated."""
        if not self.ready:
            raise EngineError("The model is still loading.")

        prepared = self.prepare_text(text)
        if not prepared:
            return

        voice = self.resolve_voice(voice_name)
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        stop = threading.Event()
        started = time.monotonic()
        samples = 0
        gain = self.settings.volume
        clipped = 0

        def worker() -> None:
            try:
                state = self._state_for(voice)
                with self._borrow() as model:
                    for chunk in model.generate_audio_stream(
                        model_state=state,
                        text_to_generate=prepared,
                        frames_after_eos=self.settings.frames_after_eos or None,
                    ):
                        if stop.is_set():
                            break
                        loop.call_soon_threadsafe(queue.put_nowait, to_pcm(chunk, gain))
            except BaseException as err:  # forwarded to the consumer
                loop.call_soon_threadsafe(queue.put_nowait, err)
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        thread = threading.Thread(target=worker, name=f"tts-{voice}", daemon=True)
        thread.start()

        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                if isinstance(item, BaseException):
                    raise EngineError(str(item)) from item
                pcm, clipped_here = item
                clipped += clipped_here
                samples += len(pcm) // SAMPLE_WIDTH
                yield pcm
        finally:
            stop.set()
            if clipped and samples and clipped / samples > 0.02:
                _LOGGER.warning(
                    "Volume %.1fx pushed %.1f%% of the samples into the limiter - "
                    "lower it if the result sounds harsh",
                    gain,
                    100 * clipped / samples,
                )
            if samples:
                elapsed = time.monotonic() - started
                audio_seconds = samples / self.sample_rate
                self._last_rtf = audio_seconds / elapsed if elapsed > 0 else None
                _LOGGER.debug(
                    "Generated %.1fs of audio in %.1fs (%.1fx realtime)",
                    audio_seconds,
                    elapsed,
                    self._last_rtf or 0.0,
                )

    # ------------------------------------------------------------------
    # introspection
    # ------------------------------------------------------------------

    def status(self) -> dict[str, Any]:
        return {
            "ready": self.ready,
            "loading": self._loading,
            "error": self._load_error,
            "language": self.settings.language,
            "language_tag": self.settings.language_tag,
            "languages": available_languages(),
            "sample_rate": self.sample_rate,
            "voice_cloning": self.has_voice_cloning,
            "default_voice": self.default_voice(),
            "workers": len(self._models),
            "quantize": self.settings.quantize,
            "effective_temperature": float(self._models[0].temp) if self._models else None,
            "torch_threads": torch.get_num_threads(),
            "last_realtime_factor": self._last_rtf,
        }
