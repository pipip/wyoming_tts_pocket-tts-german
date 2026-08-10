"""Wyoming protocol server for Home Assistant."""

from __future__ import annotations

import logging
from typing import Optional

from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.error import Error
from wyoming.event import Event
from wyoming.info import Attribution, Describe, Info, TtsProgram, TtsVoice
from wyoming.server import AsyncEventHandler
from wyoming.tts import (
    Synthesize,
    SynthesizeChunk,
    SynthesizeStart,
    SynthesizeStop,
    SynthesizeStopped,
)

from pocket_tts_wyoming.engine import CHANNELS, SAMPLE_WIDTH, TtsEngine

_LOGGER = logging.getLogger(__name__)

_ATTRIBUTION = Attribution(
    name="Kyutai Labs", url="https://github.com/kyutai-labs/pocket-tts"
)


def build_info(engine: TtsEngine, version: str) -> Info:
    """Describe the service and the voices currently on offer."""
    settings = engine.settings
    voices = [
        TtsVoice(
            name=info.name,
            description=info.description or info.display_name,
            attribution=_ATTRIBUTION,
            installed=True,
            version=None,
            languages=[settings.language_tag],
        )
        for info in engine.exposed_voices()
    ]

    return Info(
        tts=[
            TtsProgram(
                name="pocket-tts",
                description=f"Kyutai Pocket TTS ({settings.language})",
                attribution=_ATTRIBUTION,
                installed=True,
                version=version,
                voices=voices,
                supports_synthesize_streaming=settings.streaming,
            )
        ]
    )


class PocketTtsEventHandler(AsyncEventHandler):
    """One instance per connected client."""

    def __init__(self, engine: TtsEngine, version: str, *args, **kwargs) -> None:
        super().__init__(*args, **kwargs)
        self.engine = engine
        self.version = version
        self._is_streaming = False
        self._voice_name: Optional[str] = None
        self._detector = None
        self._audio_started = False

    # ------------------------------------------------------------------

    async def handle_event(self, event: Event) -> bool:
        if Describe.is_type(event.type):
            # Rebuilt every time so newly cloned voices show up without a restart.
            await self.write_event(build_info(self.engine, self.version).event())
            _LOGGER.debug("Sent info")
            return True

        try:
            if Synthesize.is_type(event.type):
                if self._is_streaming:
                    # Only sent for backwards compatibility during a stream.
                    return True

                synthesize = Synthesize.from_event(event)
                voice = synthesize.voice.name if synthesize.voice else None
                _LOGGER.debug("Synthesize: voice=%s, text=%r", voice, synthesize.text)

                # pocket-tts splits long text into sentences internally.
                await self._speak(synthesize.text, voice)
                await self._finish_audio()
                return True

            if not self.engine.settings.streaming:
                return True

            if SynthesizeStart.is_type(event.type):
                start = SynthesizeStart.from_event(event)
                self._is_streaming = True
                self._audio_started = False
                self._voice_name = start.voice.name if start.voice else None
                self._detector = _new_detector()
                _LOGGER.debug("Text stream started (voice=%s)", self._voice_name)
                return True

            if SynthesizeChunk.is_type(event.type):
                if self._detector is None:
                    # Chunk without a preceding start; treat it as its own stream.
                    self._detector = _new_detector()
                chunk = SynthesizeChunk.from_event(event)
                for sentence in _add_chunk(self._detector, chunk.text):
                    await self._speak(sentence, self._voice_name)
                return True

            if SynthesizeStop.is_type(event.type):
                if self._detector is None:
                    self._detector = _new_detector()
                remainder = _finish(self._detector)
                if remainder:
                    await self._speak(remainder, self._voice_name)

                await self._finish_audio()
                await self.write_event(SynthesizeStopped().event())
                self._is_streaming = False
                _LOGGER.debug("Text stream stopped")
                return True
        except Exception as err:
            _LOGGER.exception("Synthesis failed")

            # The error has to be the first thing the client reads: Home Assistant
            # stops at the first terminator (audio-stop or synthesize-stopped) and
            # would report the empty result as "Error playing audio" instead of
            # showing why synthesis failed. Never announce audio that never came.
            await self.write_event(Error(text=str(err), code=err.__class__.__name__).event())

            if self._audio_started:
                await self.write_event(AudioStop().event())
                self._audio_started = False

            if self._is_streaming:
                await self.write_event(SynthesizeStopped().event())
                self._is_streaming = False

            return True

        return True

    # ------------------------------------------------------------------

    async def _speak(self, text: str, voice_name: Optional[str]) -> None:
        if not text.strip():
            return

        rate = self.engine.sample_rate
        async for pcm in self.engine.stream(text, voice_name):
            if not self._audio_started:
                await self.write_event(
                    AudioStart(rate=rate, width=SAMPLE_WIDTH, channels=CHANNELS).event()
                )
                self._audio_started = True

                # Give the player something to swallow while it ramps up, so the
                # first consonant survives. Only once per response, not per
                # sentence, or streaming answers would gain pauses.
                lead = self.engine.leading_silence()
                if lead:
                    await self.write_event(
                        AudioChunk(
                            rate=rate, width=SAMPLE_WIDTH, channels=CHANNELS, audio=lead
                        ).event()
                    )

            await self.write_event(
                AudioChunk(rate=rate, width=SAMPLE_WIDTH, channels=CHANNELS, audio=pcm).event()
            )

    async def _finish_audio(self) -> None:
        rate = self.engine.sample_rate
        if self._audio_started:
            silence = self.engine.trailing_silence()
            if silence:
                await self.write_event(
                    AudioChunk(
                        rate=rate, width=SAMPLE_WIDTH, channels=CHANNELS, audio=silence
                    ).event()
                )
        else:
            # Home Assistant expects a start/stop pair even for empty results.
            await self.write_event(
                AudioStart(rate=rate, width=SAMPLE_WIDTH, channels=CHANNELS).event()
            )

        await self.write_event(AudioStop().event())
        self._audio_started = False


# ----------------------------------------------------------------------
# Sentence splitting for streaming mode. sentence-stream is a tiny optional
# helper; without it we fall back to a punctuation based split.
# ----------------------------------------------------------------------

_SENTENCE_END = ".!?…"


def _new_detector():
    try:
        from sentence_stream import SentenceBoundaryDetector

        return SentenceBoundaryDetector()
    except ImportError:
        return _SimpleDetector()


def _add_chunk(detector, text: str):
    return detector.add_chunk(text)


def _finish(detector) -> str:
    return detector.finish()


class _SimpleDetector:
    def __init__(self) -> None:
        self._buffer = ""

    def add_chunk(self, text: str):
        self._buffer += text
        while True:
            ends = [i for i in (self._buffer.find(c) for c in _SENTENCE_END) if i >= 0]
            if not ends:
                break
            index = min(ends)
            sentence, self._buffer = self._buffer[: index + 1], self._buffer[index + 1 :]
            sentence = sentence.strip()
            if sentence:
                yield sentence

    def finish(self) -> str:
        remainder, self._buffer = self._buffer.strip(), ""
        return remainder
