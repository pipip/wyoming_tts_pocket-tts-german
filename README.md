# Pocket TTS for Home Assistant

German (and five other languages) text-to-speech powered by
[Kyutai Pocket TTS](https://github.com/kyutai-labs/pocket-tts) — packaged as a Docker
container for TrueNAS, wired into Home Assistant over the **Wyoming protocol**, with
**voice cloning** and a **web UI** to manage voices.

One container, one loaded model, two interfaces:

| Port | Service |
|------|---------|
| `10200` | Wyoming — this is what Home Assistant connects to |
| `8080` | Web UI — try text, clone voices, change settings |

The model has 100M parameters, runs on the CPU alone (no GPU required) and produces
24 kHz audio, several times faster than real time on a typical NAS CPU.

---

## Quick start on TrueNAS SCALE 25.10

1. **Create a dataset**, e.g. `/mnt/tank/apps/pocket-tts`. It holds the model weights
   (~500 MB), your cloned voices and `settings.json`.
2. **Provide the image** (see [Building the image](#building-the-image-and-pushing-to-ghcr)).
3. In TrueNAS: **Apps → Discover Apps → Custom App → ⋮ → Install via YAML**, paste the
   contents of [`truenas/pocket-tts.yaml`](truenas/pocket-tts.yaml) and adjust the dataset
   path and, if you want cloning, `HF_TOKEN`.
4. Open the web UI at `http://<truenas-ip>:8080`. The first start downloads the model,
   which takes a few minutes — the header shows the progress.

> TrueNAS 25.10 requires a `services:` key in custom app YAML. The provided file has it.

## Connecting Home Assistant

1. *Settings → Devices & Services → Add Integration → **Wyoming Protocol***
2. Host: the IP of your TrueNAS server, port: `10200`
3. *Settings → Voice assistants → Edit pipeline*: pick **pocket-tts** as text-to-speech
   and select the voice you want.

Newly cloned voices appear in Home Assistant once the Wyoming integration is reloaded
(Integration → ⋮ → *Reload*).

## Enabling voice cloning

The cloning-capable model sits behind a gate on Hugging Face. Without a token only the
built-in voices work, and the UI marks cloning as locked.

1. Open [huggingface.co/kyutai/pocket-tts](https://huggingface.co/kyutai/pocket-tts),
   sign in and accept the terms.
2. Create a read token at [Access Tokens](https://huggingface.co/settings/tokens).
3. Pass it to the container as `HF_TOKEN` and restart.

Then, on the **Voices** tab: enter a name, record 5–30 seconds of speech or upload a file,
and hit *Create voice*. For good German, use a German recording — the accent of the sample
carries over.

> Browser microphone capture only works over `localhost` or HTTPS. Reaching the UI via
> `http://<nas-ip>:8080` leaves file upload, which works everywhere — record on a phone
> and upload the file.

## Web UI

* **Speak** — try text, listen, download the WAV; shows the real-time factor and the
  time to the first audio chunk.
* **Voices** — create voices from a recording or an upload, preview, rename, delete, set
  the default; every built-in voice of the current language can be auditioned too.
* **Settings** — language model, quantization, parallel instances, temperature, decode
  steps, streaming, and which built-in voices Home Assistant should see. Model changes
  reload the model in place.

Uploads and recordings are converted **in the browser** to 24 kHz mono WAV and trimmed to
30 seconds, so the source format does not matter.

## Configuration

Everything is optional. Settings changed in the web UI live in `/data/settings.json` and
take precedence over the environment variables.

| Variable | Default | Meaning |
|---|---|---|
| `PTTS_LANGUAGE` | `german` | Model: `german`, `german_24l`, `english`, `french_24l`, `italian`, `spanish`, `portuguese`, … |
| `PTTS_LANGUAGE_TAG` | `de-DE` | Language tag advertised to Home Assistant |
| `PTTS_DEFAULT_VOICE` | *(automatic)* | Default voice, e.g. `juergen` or one of your own |
| `PTTS_QUANTIZE` | `false` | int8 quantization: about half the memory, noticeably faster |
| `PTTS_WORKERS` | `1` | Model instances for parallel requests (~0.5 GB RAM each) |
| `PTTS_TORCH_THREADS` | `0` | 0 = pocket-tts default (single thread) |
| `PTTS_TEMPERATURE` | *(model value)* | Higher is more varied, less steady |
| `PTTS_LSD_DECODE_STEPS` | `1` | More steps: slightly better quality, slower |
| `PTTS_AUTO_PUNCTUATION` | `.?!` | Punctuation appended to sentences that lack it |
| `PTTS_STREAMING` | `true` | Offer streaming TTS to Home Assistant |
| `PTTS_BUILTIN_VOICES` | *(all)* | Comma separated list to trim the voice list in HA |
| `PTTS_PRELOAD_VOICES` | *(default voice)* | Comma separated list of voices to load at startup |
| `PTTS_WYOMING_PORT` | `10200` | Wyoming port |
| `PTTS_WEB_PORT` | `8080` | Web UI port |
| `PTTS_WEB_ENABLED` | `true` | Turn the web UI off |
| `PTTS_DATA_DIR` | `/data` | Data directory inside the container |
| `PTTS_DEBUG` | `false` | Verbose logging |
| `HF_TOKEN` | — | Hugging Face token for voice cloning |

### `german` or `german_24l`?

`german` is the distilled, fast model. `german_24l` has 24 instead of 6 transformer
layers: audibly better, but much slower — possibly slower than real time on a weak NAS
CPU. Switchable in the settings; cloned voices are rebuilt for the new variant
automatically.

## Data layout

```
/data
├── huggingface/            downloaded model weights
├── settings.json           settings from the web UI
├── builtin-voices-*.json   catalogue of built-in voices per language
└── voices/
    └── benni/
        ├── voice.json      display name, description, date
        ├── source.wav      source recording (everything derives from this)
        └── states/
            └── german.safetensors   precomputed state per language model
```

The source recording is the source of truth: states are derived from it per language
model, because a state is bound to that model's architecture. Backing up `voices/` is
enough.

## Building the image and pushing to GHCR

Requires a running Docker daemon and a GHCR login with a PAT that has `write:packages`.

```powershell
$env:CR_PAT | docker login ghcr.io -u bejak1999 --password-stdin
.\scripts\build-and-push.ps1 -Owner bejak1999 -Tag 1.0.0 -AlsoLatest
```

Afterwards set the package to *public* once, otherwise TrueNAS needs registry credentials
to pull it.

Test locally:

```bash
docker compose up --build
```

Verify a running instance the way Home Assistant would:

```bash
python scripts/check-wyoming.py 192.168.1.50 10200
```

## Troubleshooting

| Symptom | Cause / fix |
|---|---|
| Web UI keeps saying “loading model” | First download in progress; check the container logs. Without internet access the download fails. |
| “Voice cloning locked” | `HF_TOKEN` missing, or the terms were never accepted. |
| Home Assistant does not find the service | Port 10200 must be reachable; the Wyoming integration is added manually with IP and port, not by autodiscovery. |
| Cloned voice has an English accent | Use a German source recording, or one of the German built-in voices. |
| Speech stutters or cuts out | CPU too slow: use `german` instead of `german_24l`, set `PTTS_QUANTIZE=true`, keep decode steps at 1. |
| Permission errors on `/data` | The container runs as root; if you set `user:`, the dataset must be owned by that user. |

## Credits & license

* [kyutai-labs/pocket-tts](https://github.com/kyutai-labs/pocket-tts) — model and
  inference, MIT licensed. The model weights are governed by their Hugging Face terms.
* [Wyoming protocol](https://github.com/rhasspy/wyoming) by Rhasspy / OHF Voice.

This project: MIT.
