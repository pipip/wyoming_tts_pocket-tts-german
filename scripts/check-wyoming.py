"""Check a running pocket-tts-wyoming service the way Home Assistant would.

    python scripts/check-wyoming.py [host] [port] [voice] [text]

Needs the `wyoming` package (pip install wyoming), or run it inside the container:

    docker exec -i pocket-tts python - < scripts/check-wyoming.py
"""

import asyncio
import sys

from wyoming.audio import AudioChunk, AudioStart, AudioStop
from wyoming.client import AsyncTcpClient
from wyoming.error import Error
from wyoming.info import Describe, Info
from wyoming.tts import Synthesize, SynthesizeVoice

HOST = sys.argv[1] if len(sys.argv) > 1 else "localhost"
PORT = int(sys.argv[2]) if len(sys.argv) > 2 else 10200
VOICE = sys.argv[3] if len(sys.argv) > 3 else None
TEXT = sys.argv[4] if len(sys.argv) > 4 else "This is a test of the voice pipeline."


async def main() -> None:
    async with AsyncTcpClient(HOST, PORT) as client:
        await client.write_event(Describe().event())
        info = Info.from_event(await client.read_event())
        program = info.tts[0]
        print(f"service  : {program.name} {program.version or ''}")
        print(f"streaming: {program.supports_synthesize_streaming}")
        print(f"voices   : {len(program.voices)} -> {', '.join(v.name for v in program.voices[:8])}"
              f"{' …' if len(program.voices) > 8 else ''}")

        voice = VOICE or program.voices[0].name
        print(f"\nSynthesizing with '{voice}' …")
        await client.write_event(
            Synthesize(text=TEXT, voice=SynthesizeVoice(name=voice)).event()
        )

        total = 0
        rate = 24000
        while True:
            event = await client.read_event()
            if event is None:
                print("The connection was closed.")
                return
            if Error.is_type(event.type):
                print(f"ERROR: {Error.from_event(event).text}")
                return
            if AudioStart.is_type(event.type):
                rate = AudioStart.from_event(event).rate
            elif AudioChunk.is_type(event.type):
                total += len(AudioChunk.from_event(event).audio)
            elif AudioStop.is_type(event.type):
                break

        seconds = total / (rate * 2)
        print(f"OK: received {seconds:.1f} s of audio at {rate} Hz.")


asyncio.run(main())
