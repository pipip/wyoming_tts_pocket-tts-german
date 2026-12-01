<div align="center">

# 🗣️ Pocket TTS for Home Assistant

**Fast, private, CPU-only text-to-speech with voice cloning — in one container.**

[![Docker Image](https://img.shields.io/badge/ghcr.io-pocket--tts--wyoming-2496ED?logo=docker&logoColor=white)](https://github.com/bejak1999/pocket-tts-wyoming/pkgs/container/pocket-tts-wyoming)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Home Assistant](https://img.shields.io/badge/Home%20Assistant-Wyoming-41BDF5?logo=homeassistant&logoColor=white)](https://www.home-assistant.io/integrations/wyoming/)
[![Platform](https://img.shields.io/badge/platform-linux%2Famd64-lightgrey)](https://github.com/bejak1999/pocket-tts-wyoming/pkgs/container/pocket-tts-wyoming)
[![No GPU](https://img.shields.io/badge/GPU-not%20required-success)](#-requirements)

</div>

---

[Kyutai Pocket TTS](https://github.com/kyutai-labs/pocket-tts) is a 100M-parameter speech
model small enough to run on a NAS CPU in real time. This project wraps it into a single
Docker container that speaks **Wyoming**, so Home Assistant can use it as its voice — plus a
web UI to clone voices and tune the model without touching a config file.

Built for TrueNAS SCALE, but it is a plain container: anything that runs Docker will do.

| | |
|---|---|
| 🇩🇪 **Six languages** | German, English, French, Italian, Spanish, Portuguese — 26 built-in German voices out of the box |
| 🎙️ **Voice cloning** | 5–30 seconds of audio is all it takes. Record in the browser or upload a file |
| ⚡ **Fast on CPU** | ~2× real time on a modest CPU, first audio in ~0.2 s. No GPU, no cloud, no API key |
| 🔌 **Wyoming native** | Shows up in Home Assistant like Piper, including streaming TTS |
| 🖥️ **Web UI** | Try voices, clone new ones, switch models — everything applies to Home Assistant immediately |
| 🔒 **Fully local** | Weights are downloaded once, then nothing leaves your network |

Added Features in this Repo:
- Normalizer for all languages
- Special German normalizer

<div align="center">

**Ports:** `10200` Wyoming (Home Assistant) · `8080` Web UI

</div>

---

## 📋 Table of contents

- [Requirements](#-requirements)
- [Quick start on TrueNAS SCALE](#-quick-start-on-truenas-scale-2510)
- [Quick start with Docker Compose](#-quick-start-with-docker-compose)
- [Connecting Home Assistant](#-connecting-home-assistant)
- [Voice cloning](#-voice-cloning)
- [The web UI](#-the-web-ui)
- [Configuration](#-configuration)
- [Which model should I use?](#-which-model-should-i-use)
- [How it works](#-how-it-works)
- [Data layout & backups](#-data-layout--backups)
- [Building it yourself](#-building-it-yourself)
- [Troubleshooting](#-troubleshooting)
- [Credits](#-credits)

---

## 💻 Requirements

| | |
|---|---|
| **CPU** | x86-64. Two cores per instance is plenty — a modern quad-core NAS handles it comfortably |
| **RAM** | ~1 GB for the container, ~0.5 GB per additional parallel instance |
| **Disk** | ~1.5 GB (image ~370 MB, model weights ~500 MB, plus your voices) |
| **Network** | Internet on first start to download the weights; offline afterwards |
| **GPU** | ❌ none needed |

---

## 🚀 Quick start on TrueNAS SCALE 25.10

**1. Create a dataset** for the app data, e.g. `/mnt/<pool>/apps/pocket-tts`. It stores the
model weights, your cloned voices and the settings.

**2. Install the app:** *Apps → Discover Apps → Custom App → ⋮ → Install via YAML*, then paste
[`truenas/pocket-tts.yaml`](truenas/pocket-tts.yaml) and adjust the dataset path.

> [!IMPORTANT]
> TrueNAS 25.10 requires a `services:` key in custom app YAML — the provided file has it.
> Also make sure ports `8080` and `10200` are free on your NAS; a port that is already taken
> is the most common reason the app refuses to start.

**3. Open the web UI** at `http://<truenas-ip>:8080`. The first start downloads the model,
which takes a few minutes — the header shows what it is doing.

---

## 🐳 Quick start with Docker Compose

```yaml
services:
  pocket-tts:
    image: ghcr.io/bejak1999/pocket-tts-wyoming:latest
    container_name: pocket-tts
    restart: unless-stopped
    ports:
      - "10200:10200"
      - "8080:8080"
    environment:
      PTTS_LANGUAGE: german
      PTTS_LANGUAGE_TAG: de-DE
      HF_TOKEN: ""          # only needed for voice cloning
    volumes:
      - ./data:/data
```

```bash
docker compose up -d
```

---

## 🏠 Connecting Home Assistant

1. *Settings → Devices & Services → **Add Integration** → **Wyoming Protocol***
2. **Host:** the IP of your server — **Port:** `10200`
3. *Settings → Voice assistants → Edit pipeline* → set **Text-to-speech** to `pocket-tts`
   and pick a voice.

> [!TIP]
> New voices appear after reloading the Wyoming integration (Integration → ⋮ → *Reload*).
> There is no autodiscovery; the integration is always added by hand.

Verify a running instance the way Home Assistant would:

```bash
python scripts/check-wyoming.py 192.168.1.50 10200
```

---

## 🎙️ Voice cloning

The cloning-capable model is gated on Hugging Face. Without a token the 26 built-in voices
work fine — only cloning is unavailable, and the UI says so.

**1.** Accept the terms at [huggingface.co/kyutai/pocket-tts](https://huggingface.co/kyutai/pocket-tts)
**2.** Create a read token at [Access Tokens](https://huggingface.co/settings/tokens)
**3.** Pass it to the container as `HF_TOKEN` and restart

Then open the **Voices** tab, enter a name, record or upload 5–30 seconds of speech, and hit
*Create voice*. Cloning takes about three seconds.

> [!NOTE]
> Use a sample in the language of the model. The accent carries over, so an English recording
> with the German model gives you German with an English accent.

> [!WARNING]
> Browser microphone capture only works over **HTTPS or localhost** — a browser rule, not a
> limitation of this app. Over `http://<nas-ip>:8080` use the upload button; record on your
> phone and upload the file.

---

## 🖥️ The web UI

| Tab | What it does |
|---|---|
| **Speak** | Type text, pick a voice, listen, download the WAV. Shows the real-time factor and time to first audio |
| **Voices** | Clone from a recording or file; preview, rename, delete, set the default. Every built-in voice can be auditioned |
| **Settings** | Language model, quantization, parallel instances, temperature, decode steps, streaming, and which voices Home Assistant sees |
| **Home Assistant** | Setup instructions with your actual port filled in |

Every field carries a short explanation of what it changes and what it costs. Uploads and
recordings are converted to 24 kHz mono WAV **in your browser** and trimmed to 30 seconds, so
the source format never matters.

---

## ⚙️ Configuration

Everything is optional. Changes made in the web UI are written to `/data/settings.json` and
**take precedence over the environment variables** — so once you have changed a value in the
browser, editing the compose file no longer moves it. The container logs which variables are
being overridden at startup; delete `settings.json` to go back to the environment.

### Model

| Variable | Default | What it does |
|---|---|---|
| `PTTS_LANGUAGE` | `german` | Which model to load — see [below](#-which-model-should-i-use) |
| `PTTS_LANGUAGE_TAG` | `de-DE` | Language tag advertised to Home Assistant. Cosmetic + pipeline matching |
| `PTTS_QUANTIZE` | `false` | int8 weights: about half the RAM, ~20–25 % faster, no audible loss |
| `PTTS_WORKERS` | `1` | Parallel model instances (~0.5 GB RAM, ~2 cores each) |
| `PTTS_TORCH_THREADS` | `0` | 0 keeps the pocket-tts default of one thread; more rarely helps |
| `POCKET_TTS_NORMALIZE` | `true` | Hauptschalter. Bei false geht der Text unverändert ans Modell. |
| `POCKET_TTS_NORMALIZER` | `safe` |Nur für Deutsch. Wählt das Profil (siehe unten). Erlaubt sind safe, plain und rewrites, alles andere bricht den Start mit einem Fehler ab. |
| `POCKET_TTS_REWRITES` | `default` | Regelsatz der generischen Wort-Regeln: default, all, none oder eine Liste wie numbers,currency,times. Gilt für alle Sprachen außer Deutsch im Modus safe oder plain. |
| `POCKET_TTS_SPELL_ALL` | `true` | Nur für Deutsch. Schreibt nach dem Normalizer alle noch übrigen Ziffern aus (IPs, Versionen, Telefonnummern, IDs, "007"). Bei false bleiben diese technischen Tokens unverändert. |

### Speech

| Variable | Default | What it does |
|---|---|---|
| `PTTS_DEFAULT_VOICE` | *(auto)* | Voice used when Home Assistant does not name one |
| `PTTS_TEMPERATURE` | *(model value)* | Lower is flatter and steadier, higher is livelier but can slur |
| `PTTS_LSD_DECODE_STEPS` | `1` | Refinement passes per frame. More steps cost CPU for a small gain |
| `PTTS_AUTO_PUNCTUATION` | `.?!` | Appended to text that ends without punctuation, so sentences do not trail off |
| `PTTS_VOLUME` | `1.0` | Output gain. The model is quiet and its voices differ by >10 dB; 2.0 is a good start |
| `PTTS_LEADING_SILENCE_MS` | `150` | Silence in front of every response so players cannot swallow the first consonant |
| `PTTS_TRAILING_SILENCE_MS` | `300` | Silence appended to every response so players cannot swallow the last word |
| `PTTS_FRAMES_AFTER_EOS` | `0` | Extra 80 ms frames after the model ends a sentence. 0 = its own estimate; above 8 it invents noise |
| `PTTS_STREAMING` | `true` | Speak sentence by sentence as the assistant produces them |
| `PTTS_BUILTIN_VOICES` | *(all)* | Comma separated allowlist to shorten the voice list in Home Assistant |
| `PTTS_PRELOAD_VOICES` | *(default voice)* | Voices to prepare at startup instead of on first use |

### Service

| Variable | Default | What it does |
|---|---|---|
| `PTTS_WYOMING_PORT` | `10200` | Wyoming port |
| `PTTS_WEB_PORT` | `8080` | Web UI port |
| `PTTS_WEB_ENABLED` | `true` | Turn the web UI off entirely |
| `PTTS_DATA_DIR` | `/data` | Data directory inside the container |
| `PTTS_DEBUG` | `false` | Verbose logging |
| `HF_TOKEN` | — | Hugging Face token, required for voice cloning |

---

## 🎚️ Which model should I use?

| Model | Layers | Speed | Use it when |
|---|---|---|---|
| `german` | 6 | ⚡⚡⚡ | Default. Distilled and fast — the right choice for a NAS |
| `german_24l` | 24 | ⚡ | Audibly better, several times slower. Only with CPU headroom |

The same pairing exists for `english`, `french_24l`, `italian`, `spanish` and `portuguese`.
Switching models in the UI reloads in place, and your cloned voices are automatically rebuilt
for the new model.

---

## 🔍 How it works

```
Home Assistant ──Wyoming/10200──┐
                                ├──► one loaded pocket-tts model ──► 24 kHz PCM
Browser ──────────HTTP/8080─────┘
```

Both interfaces share a single model instance, so the settings you change in the browser are
the settings Home Assistant gets. Synthesis is single-threaded per model, so requests take
turns — raise `PTTS_WORKERS` if several satellites talk at once.

A cloned voice is stored as its **source recording**, not as a model state. States are
architecture-specific, so they are derived from the recording per model and cached. That is
why switching from `german` to `german_24l` does not invalidate your voices.

---

## 💾 Data layout & backups

```
/data
├── huggingface/            downloaded model weights
├── settings.json           settings from the web UI
├── builtin-voices-*.json   catalogue of built-in voices per language
└── voices/
    └── benni/
        ├── voice.json      display name, description, date
        ├── source.wav      source recording — the source of truth
        └── states/
            └── german.safetensors   cached state per model
```

**Backing up `voices/` is enough.** Everything else is re-downloaded or regenerated.

---

## 🔨 Building it yourself

```bash
docker compose up --build
```

Push to your own registry:

```powershell
$env:CR_PAT | docker login ghcr.io -u <user> --password-stdin
.\scripts\build-and-push.ps1 -Owner <user> -Tag 1.0.0 -AlsoLatest
```

Remember to set the package to **public** afterwards, otherwise your NAS needs registry
credentials to pull it.

---

## 🩺 Troubleshooting

<details>
<summary><b>The app will not start (TrueNAS: “Failed 'up' action”)</b></summary>

Almost always a **port that is already in use** or a **dataset path that does not exist**.
Check the log and the ports:

```bash
sudo tail -n 60 /var/log/app_lifecycle.log
sudo ss -tlnp | grep -E ':8080|:10200'
```

To move the web UI, change the left-hand side only: `"8081:8080"`.
</details>

<details>
<summary><b>The UI keeps saying “loading model”</b></summary>

The first start downloads ~500 MB. Watch `docker logs pocket-tts`. Without internet access
the download fails and the service stays up but cannot synthesize.
</details>

<details>
<summary><b>“voice cloning locked”</b></summary>

`HF_TOKEN` is missing, or the terms at
[huggingface.co/kyutai/pocket-tts](https://huggingface.co/kyutai/pocket-tts) were never
accepted with that account. The token is valid but unauthorized until you accept.
</details>

<details>
<summary><b>Home Assistant does not find the service</b></summary>

Port `10200` must be reachable from Home Assistant. The Wyoming integration is added by hand
with IP and port — there is no autodiscovery. Test it with
`python scripts/check-wyoming.py <ip> 10200`.
</details>

<details>
<summary><b>A cloned voice went silent after I switched the model</b></summary>

A cloned voice is stored as its recording and gets a fresh state built for whichever model is
loaded — and that rebuild needs the **cloning model**. If `HF_TOKEN` is missing or its weights
for the new model were never downloaded, the rebuild fails: built-in voices keep working while
every cloned voice goes quiet.

Since v1.3.0 this is reported instead of failing silently — the voice is marked *unavailable*
with the reason, the API answers `409`, and Home Assistant shows the actual message.

**Fix:** set `HF_TOKEN` on the container and restart, or switch back to the model the voice was
already prepared for. Which models a voice is ready for is listed on the Voices tab.

> [!IMPORTANT]
> `HF_TOKEN` is the one setting that **cannot** be changed in the web UI — it is read from the
> environment only, so it has to be in your compose file or TrueNAS app config.
</details>

<details>
<summary><b>Home Assistant only says “Error playing audio”</b></summary>

That is what Home Assistant reports when it receives an empty audio stream, and it hides the
real cause. Up to v1.2.0 a failed synthesis announced an empty stream before sending the error,
so every failure looked like this.

From v1.3.0 the error event is sent first and no empty stream is announced, so Home Assistant
shows the actual reason. If you are on an older version, `docker logs pocket-tts` has it.
</details>

<details>
<summary><b>Changing an environment variable has no effect</b></summary>

Anything you save in the web UI is written to `/data/settings.json`, which takes precedence
over the environment. Editing `PTTS_LANGUAGE` in your compose file then appears to do nothing.

The container logs exactly which variables are being overridden at startup. Either change the
value in the web UI, or delete `/data/settings.json` to fall back to the environment.
</details>

<details>
<summary><b>TrueNAS does not offer an update</b></summary>

TrueNAS does not reliably notice that a floating tag like `:latest` has moved. The app YAML
therefore sets `pull_policy: always`, so *Edit → Save* redeploys with a fresh pull.

Alternatively pin an explicit version (`:1.2.0`) and bump it when you want to update — that
also gives you a way back if a release misbehaves.
</details>

<details>
<summary><b>My cloned voice has the wrong accent</b></summary>

The accent of the source recording carries over. Record in the language the model speaks, or
use one of the built-in voices for that language.
</details>

<details>
<summary><b>Responses are cut off at the start or the end</b></summary>

Media players routinely drop the first and last few milliseconds of a stream. Short sentences
are the worst case: measured on “Licht an aktiviert”, the audio starts at full amplitude on
sample zero with no lead-in at all, so the opening *L* is exactly what a ramping player eats.

Every response is therefore padded with `PTTS_LEADING_SILENCE_MS` (150 ms) and
`PTTS_TRAILING_SILENCE_MS` (300 ms) of silence, which take the hit instead of the speech. Both
are on the Settings tab — raise them if beginnings or endings still sound clipped.

There is a second knob, *frames after end of speech*, which lets the model generate longer
before stopping. Measured across repeated runs it does not reliably rescue a clipped word, and
beyond ~8 frames the model starts inventing noise after the sentence — so raise it in small
steps, if at all.
</details>

<details>
<summary><b>The voice is too quiet, or one voice is much quieter than another</b></summary>

The model leaves a lot of headroom, and its built-in voices are not level-matched — measured
across five of them the spread is over 10 dB, with `juergen` among the quietest and `alba` and
`vera` among the loudest.

Set **Volume** on the Settings tab (or `PTTS_VOLUME`). It is a gain applied to everything the
service sends, so Home Assistant benefits too. 2.0 is a good starting point for the quieter
voices.

Loudness varies by more than 10 dB between generations of the *same* sentence, so a fixed gain
will occasionally overshoot. Peaks above −2 dBFS are bent smoothly instead of being chopped
flat — even at 8× no sample sits at the rail — and the log notes when a lot of audio is going
through that limiter. The Speak tab reports the peak level of each preview.
</details>

<details>
<summary><b>Speech stutters or cuts out</b></summary>

The CPU cannot keep up. Use `german` instead of `german_24l`, enable `PTTS_QUANTIZE`, and keep
decode steps at 1. The header in the web UI shows the real-time factor after each request —
below 1× means slower than real time.
</details>

<details>
<summary><b>Permission errors on /data</b></summary>

The container runs as root by default. If you set `user:` in compose, the dataset must be
owned by that user.
</details>

---

## 🙏 Credits

- **[kyutai-labs/pocket-tts](https://github.com/kyutai-labs/pocket-tts)** — the model and
  inference code, MIT licensed. Model weights are governed by their Hugging Face terms.
- **[Wyoming protocol](https://github.com/rhasspy/wyoming)** — Rhasspy / OHF Voice.

This project is MIT licensed. See [LICENSE](LICENSE).
