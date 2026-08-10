"use strict";

const TARGET_RATE = 24000;   // pocket-tts operates at 24 kHz
const MAX_SAMPLE_SECONDS = 30;

const state = {
  status: null,
  settings: null,
  languages: [],
  voices: [],
  defaultVoice: "",
  sampleBlob: null,
  recorder: null,
};

const $ = (id) => document.getElementById(id);

// ---------------------------------------------------------------- helpers

function toast(message, isError = false) {
  const el = $("toast");
  el.textContent = message;
  el.classList.toggle("error", isError);
  el.hidden = false;
  clearTimeout(toast._timer);
  toast._timer = setTimeout(() => { el.hidden = true; }, isError ? 7000 : 3500);
}

async function api(path, options = {}) {
  const response = await fetch(path, options);
  if (!response.ok) {
    let detail = response.statusText;
    try {
      const body = await response.json();
      detail = body.detail || detail;
    } catch (_) { /* not JSON */ }
    throw new Error(detail);
  }
  return response.status === 204 ? null : response.json();
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

// ---------------------------------------------------------------- status

async function refreshStatus() {
  try {
    state.status = await api("/api/status");
  } catch (err) {
    $("status-pills").innerHTML = `<span class="pill err">unreachable</span>`;
    return;
  }

  const s = state.status;
  const pills = [];
  if (s.loading) {
    pills.push(["loading model …", "warn"]);
  } else if (s.error) {
    pills.push([`error: ${s.error}`, "err"]);
  } else if (s.ready) {
    pills.push([`model: ${s.language}${s.quantize ? " · int8" : ""}`, "ok"]);
  } else {
    pills.push(["model not loaded", "warn"]);
  }

  pills.push([`Wyoming :${s.wyoming.port}`, ""]);
  pills.push([s.voice_cloning ? "voice cloning ready" : "voice cloning locked",
              s.voice_cloning ? "ok" : "warn"]);
  if (s.last_realtime_factor) {
    pills.push([`${s.last_realtime_factor.toFixed(1)}× realtime`, ""]);
  }
  if (s.workers > 1) pills.push([`${s.workers} instances`, ""]);

  $("status-pills").innerHTML = pills
    .map(([text, cls]) => `<span class="pill ${cls}">${escapeHtml(text)}</span>`)
    .join("");

  document.querySelectorAll("#help-port, #help-port-2")
    .forEach((el) => { el.textContent = s.wyoming.port; });

  if ($("text").value.trim() === "" && s.sample_text) {
    $("text").value = s.sample_text;
  }
}

// ---------------------------------------------------------------- voices

async function refreshVoices() {
  const data = await api("/api/voices");
  state.voices = data.voices;
  state.defaultVoice = data.default;

  fillVoiceSelect($("speak-voice"), data.default);
  // An empty default_voice means "decide automatically" - show what that resolved to.
  fillVoiceSelect($("set-default-voice"),
    (state.settings && state.settings.default_voice) || data.default);
  renderVoiceList();
  renderExposed();
}

function fillVoiceSelect(select, selected) {
  const previous = select.value;
  select.innerHTML = state.voices
    .map((v) => `<option value="${escapeHtml(v.name)}">${escapeHtml(v.display_name)}` +
                `${v.kind === "custom" ? " (own)" : ""}</option>`)
    .join("");
  const wanted = previous || selected;
  if (wanted && state.voices.some((v) => v.name === wanted)) select.value = wanted;
  else if (selected) select.value = selected;
}

function renderVoiceList() {
  const filter = $("voice-filter").value.trim().toLowerCase();
  const onlyCustom = $("only-custom").checked;

  const rows = state.voices
    .filter((v) => !onlyCustom || v.kind === "custom")
    .filter((v) => !filter || v.name.includes(filter) || v.display_name.toLowerCase().includes(filter))
    .map((v) => {
      const badges = [`<span class="badge ${v.kind}">${v.kind === "custom" ? "own" : "built-in"}</span>`];
      if (v.name === state.defaultVoice) badges.push(`<span class="badge default">default</span>`);
      if (!v.exposed) badges.push(`<span class="badge">hidden from HA</span>`);
      if (v.usable === false) badges.push(`<span class="badge blocked">unavailable</span>`);

      const meta = [];
      if (v.description) meta.push(escapeHtml(v.description));
      if (v.created) meta.push(new Date(v.created * 1000).toLocaleDateString());
      if (v.blocked_reason) meta.push(escapeHtml(v.blocked_reason));
      else if (v.kind === "custom" && !v.ready) meta.push("prepared on first use");

      return `<div class="voice" data-name="${escapeHtml(v.name)}">
        <div>
          <div class="name">${escapeHtml(v.display_name)} ${badges.join(" ")}</div>
          <div class="meta">${escapeHtml(v.name)}${meta.length ? " · " + meta.join(" · ") : ""}</div>
        </div>
        <div class="actions">
          <button class="small" data-action="test">Listen</button>
          <button class="small" data-action="default">Make default</button>
          ${v.kind === "custom" ? `
            <button class="small" data-action="rename">Rename</button>
            <button class="small" data-action="source">Source</button>
            <button class="small danger" data-action="delete">Delete</button>` : ""}
        </div>
      </div>`;
    });

  $("voice-list").innerHTML = rows.join("") || `<p class="hint">No voices found.</p>`;
}

function renderExposed() {
  const allowed = state.settings ? state.settings.exposed_builtin_voices : null;
  const builtins = state.voices.filter((v) => v.kind === "builtin");
  $("exposed-list").innerHTML = builtins
    .map((v) => {
      const checked = allowed === null || allowed.includes(v.name) ? "checked" : "";
      return `<label><input type="checkbox" value="${escapeHtml(v.name)}" ${checked}> ${escapeHtml(v.display_name)}</label>`;
    })
    .join("");
}

$("voice-list").addEventListener("click", async (event) => {
  const button = event.target.closest("button[data-action]");
  if (!button) return;
  const name = button.closest(".voice").dataset.name;
  const action = button.dataset.action;

  try {
    if (action === "test") {
      const text = $("text").value.trim() || state.status.sample_text;
      await speak(text, name, button);
    } else if (action === "default") {
      await saveSettings({ default_voice: name });
      toast(`'${name}' is now the default voice.`);
      await refreshVoices();
    } else if (action === "rename") {
      const voice = state.voices.find((v) => v.name === name);
      const display = prompt("New display name:", voice.display_name);
      if (display === null) return;
      await api(`/api/voices/${encodeURIComponent(name)}`, {
        method: "PATCH",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ display_name: display }),
      });
      await refreshVoices();
    } else if (action === "source") {
      const player = $("sample-player");
      player.src = `/api/voices/${encodeURIComponent(name)}/source`;
      player.hidden = false;
      player.play();
    } else if (action === "delete") {
      if (!confirm(`Really delete the voice '${name}'?`)) return;
      await api(`/api/voices/${encodeURIComponent(name)}`, { method: "DELETE" });
      toast("Voice deleted.");
      await refreshVoices();
    }
  } catch (err) {
    toast(err.message, true);
  }
});

$("voice-filter").addEventListener("input", renderVoiceList);
$("only-custom").addEventListener("change", renderVoiceList);

// ---------------------------------------------------------------- speaking

async function speak(text, voice, button) {
  if (!text) { toast("Please enter some text.", true); return; }

  const info = $("speak-info");
  const started = performance.now();
  let firstChunk = null;
  if (button) button.disabled = true;
  info.textContent = "Generating audio …";

  try {
    const response = await fetch("/api/synthesize", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ text, voice }),
    });
    if (!response.ok) {
      const body = await response.json().catch(() => ({}));
      throw new Error(body.detail || response.statusText);
    }

    const reader = response.body.getReader();
    const parts = [];
    let total = 0;
    while (true) {
      const { done, value } = await reader.read();
      if (done) break;
      if (firstChunk === null && total > 44) firstChunk = performance.now() - started;
      parts.push(value);
      total += value.length;
    }

    const wav = patchWavHeader(concat(parts, total));
    const url = URL.createObjectURL(new Blob([wav], { type: "audio/wav" }));
    const player = $("player");
    player.src = url;
    player.hidden = false;
    player.play().catch(() => { /* autoplay may be blocked */ });

    const download = $("download");
    download.href = url;
    download.hidden = false;

    const seconds = (total - 44) / (TARGET_RATE * 2);
    const elapsed = (performance.now() - started) / 1000;
    const peak = peakDbfs(wav);
    info.textContent = `${seconds.toFixed(1)} s of audio in ${elapsed.toFixed(1)} s` +
      ` (${(seconds / elapsed).toFixed(1)}× realtime` +
      `${firstChunk ? `, first audio after ${(firstChunk / 1000).toFixed(1)} s` : ""})` +
      ` · peak ${peak <= -99 ? "silent" : `${peak.toFixed(1)} dBFS`}` +
      `${peak > -0.5 ? " ⚠️ clipping — lower the volume" : ""}`;
  } catch (err) {
    info.textContent = "";
    toast(err.message, true);
  } finally {
    if (button) button.disabled = false;
    refreshStatus();
  }
}

function concat(parts, total) {
  const out = new Uint8Array(total);
  let offset = 0;
  for (const part of parts) { out.set(part, offset); offset += part.length; }
  return out;
}

/** Loudest sample of a 16 bit WAV, in dB relative to full scale. */
function peakDbfs(bytes) {
  const samples = new Int16Array(bytes.buffer, bytes.byteOffset + 44,
                                 Math.floor((bytes.length - 44) / 2));
  let peak = 0;
  for (let i = 0; i < samples.length; i++) {
    const value = Math.abs(samples[i]);
    if (value > peak) peak = value;
  }
  return peak === 0 ? -99 : 20 * Math.log10(peak / 32767);
}

/** The server streams a header with placeholder sizes; fix them up here. */
function patchWavHeader(bytes) {
  if (bytes.length < 44) return bytes;
  const view = new DataView(bytes.buffer, bytes.byteOffset, bytes.byteLength);
  view.setUint32(4, bytes.length - 8, true);
  view.setUint32(40, bytes.length - 44, true);
  return bytes;
}

$("speak-btn").addEventListener("click", () =>
  speak($("text").value.trim(), $("speak-voice").value, $("speak-btn")));

// ---------------------------------------------------------------- cloning

async function toWavBlob(fileOrBlob) {
  const buffer = await fileOrBlob.arrayBuffer();
  const context = new (window.AudioContext || window.webkitAudioContext)();
  let decoded;
  try {
    decoded = await context.decodeAudioData(buffer);
  } finally {
    context.close();
  }

  const seconds = Math.min(decoded.duration, MAX_SAMPLE_SECONDS);
  const frames = Math.floor(seconds * TARGET_RATE);
  const offline = new OfflineAudioContext(1, frames, TARGET_RATE);
  const source = offline.createBufferSource();
  source.buffer = decoded;
  source.connect(offline.destination);
  source.start(0);
  const rendered = await offline.startRendering();

  return { blob: encodeWav(rendered.getChannelData(0), TARGET_RATE), seconds };
}

function encodeWav(samples, rate) {
  const bytes = new ArrayBuffer(44 + samples.length * 2);
  const view = new DataView(bytes);
  const ascii = (offset, text) => {
    for (let i = 0; i < text.length; i++) view.setUint8(offset + i, text.charCodeAt(i));
  };

  ascii(0, "RIFF");
  view.setUint32(4, 36 + samples.length * 2, true);
  ascii(8, "WAVEfmt ");
  view.setUint32(16, 16, true);
  view.setUint16(20, 1, true);
  view.setUint16(22, 1, true);
  view.setUint32(24, rate, true);
  view.setUint32(28, rate * 2, true);
  view.setUint16(32, 2, true);
  view.setUint16(34, 16, true);
  ascii(36, "data");
  view.setUint32(40, samples.length * 2, true);

  let offset = 44;
  for (let i = 0; i < samples.length; i++, offset += 2) {
    const value = Math.max(-1, Math.min(1, samples[i]));
    view.setInt16(offset, value * 32767, true);
  }
  return new Blob([bytes], { type: "audio/wav" });
}

async function useSample(fileOrBlob, label) {
  $("sample-info").textContent = "Converting …";
  try {
    const { blob, seconds } = await toWavBlob(fileOrBlob);
    state.sampleBlob = blob;
    $("sample-info").textContent = `${label} · ${seconds.toFixed(1)} s`;
    const player = $("sample-player");
    player.src = URL.createObjectURL(blob);
    player.hidden = false;
    $("clone-btn").disabled = false;
    if (seconds < 4) toast("Very short sample - 5 to 30 seconds gives better results.");
  } catch (err) {
    state.sampleBlob = null;
    $("clone-btn").disabled = true;
    $("sample-info").textContent = "";
    toast(`Could not read the audio: ${err.message}`, true);
  }
}

$("voice-file").addEventListener("change", (event) => {
  const file = event.target.files[0];
  if (file) useSample(file, file.name);
});

$("record-btn").addEventListener("click", async () => {
  const button = $("record-btn");

  if (state.recorder) {
    state.recorder.stop();
    return;
  }

  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    const recorder = new MediaRecorder(stream);
    const parts = [];
    recorder.ondataavailable = (event) => parts.push(event.data);
    recorder.onstop = async () => {
      stream.getTracks().forEach((track) => track.stop());
      state.recorder = null;
      button.textContent = "● Record";
      button.classList.remove("recording");
      await useSample(new Blob(parts, { type: recorder.mimeType }), "Recording");
    };
    recorder.start();
    state.recorder = recorder;
    button.textContent = "■ Stop";
    button.classList.add("recording");
    setTimeout(() => { if (state.recorder === recorder) recorder.stop(); }, MAX_SAMPLE_SECONDS * 1000);
  } catch (err) {
    toast(`Microphone unavailable: ${err.message}. Note that browsers only allow microphone `
          + `access over HTTPS or localhost.`, true);
  }
});

$("clone-btn").addEventListener("click", async () => {
  const name = $("voice-name").value.trim();
  if (!name) { toast("Please enter a name.", true); return; }
  if (!state.sampleBlob) { toast("Please record or choose a sample first.", true); return; }

  const form = new FormData();
  form.append("name", name);
  form.append("description", $("voice-desc").value.trim());
  form.append("file", state.sampleBlob, "voice.wav");

  const button = $("clone-btn");
  button.disabled = true;
  $("clone-info").textContent = "Creating the voice - this takes a few seconds …";

  try {
    const info = await api("/api/voices", { method: "POST", body: form });
    $("clone-info").textContent = "";
    $("voice-name").value = "";
    $("voice-desc").value = "";
    $("sample-info").textContent = "";
    state.sampleBlob = null;
    toast(`Voice '${info.name}' created.`);
    await refreshVoices();
  } catch (err) {
    $("clone-info").textContent = "";
    button.disabled = false;
    toast(err.message, true);
  }
});

// ---------------------------------------------------------------- settings

async function loadSettings() {
  const data = await api("/api/settings");
  state.settings = data.settings;
  state.languages = data.languages;

  $("set-language").innerHTML = data.languages
    .map((l) => `<option value="${l}">${l}</option>`).join("");
  $("set-language").value = data.settings.language;
  $("set-language-tag").value = data.settings.language_tag;
  $("set-workers").value = data.settings.workers;
  $("set-threads").value = data.settings.torch_threads;
  $("set-quantize").checked = data.settings.quantize;
  $("set-temperature").value = data.settings.temperature ?? "";
  if (state.status && state.status.effective_temperature) {
    $("set-temperature").placeholder = `model default: ${state.status.effective_temperature}`;
  }
  $("set-steps").value = data.settings.lsd_decode_steps;
  $("set-punctuation").value = data.settings.auto_punctuation;
  $("set-lead-silence").value = data.settings.leading_silence_ms;
  $("set-silence").value = data.settings.trailing_silence_ms;
  $("set-frames").value = data.settings.frames_after_eos;
  $("set-volume").value = data.settings.volume;
  $("set-streaming").checked = data.settings.streaming;
}

async function saveSettings(changes) {
  const result = await api("/api/settings", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(changes),
  });
  state.settings = result.settings;
  return result;
}

$("save-settings").addEventListener("click", async () => {
  const button = $("save-settings");
  const checked = [...$("exposed-list").querySelectorAll("input:checked")].map((i) => i.value);
  const allBuiltins = state.voices.filter((v) => v.kind === "builtin").length;

  const temperature = $("set-temperature").value.trim();
  const changes = {
    language: $("set-language").value,
    language_tag: $("set-language-tag").value.trim() || "de-DE",
    workers: Number($("set-workers").value),
    torch_threads: Number($("set-threads").value),
    quantize: $("set-quantize").checked,
    temperature: temperature === "" ? null : Number(temperature),
    lsd_decode_steps: Number($("set-steps").value),
    leading_silence_ms: Number($("set-lead-silence").value),
    trailing_silence_ms: Number($("set-silence").value),
    frames_after_eos: Number($("set-frames").value),
    volume: Number($("set-volume").value),
    auto_punctuation: $("set-punctuation").value,
    streaming: $("set-streaming").checked,
    default_voice: $("set-default-voice").value,
    exposed_builtin_voices: checked.length === allBuiltins ? null : checked,
  };

  button.disabled = true;
  $("settings-info").textContent = "Saving …";
  try {
    const result = await saveSettings(changes);
    $("settings-info").textContent = result.reloaded
      ? "Saved, model reloaded."
      : "Saved.";
    await refreshStatus();
    await refreshVoices();
    if (result.warning) toast(result.warning, true);
  } catch (err) {
    $("settings-info").textContent = "";
    toast(err.message, true);
  } finally {
    button.disabled = false;
  }
});

// ---------------------------------------------------------------- tabs & boot

document.querySelectorAll(".tab").forEach((tab) => {
  tab.addEventListener("click", () => {
    document.querySelectorAll(".tab").forEach((t) => t.classList.remove("active"));
    document.querySelectorAll(".panel").forEach((p) => p.classList.remove("active"));
    tab.classList.add("active");
    $(`tab-${tab.dataset.tab}`).classList.add("active");
  });
});

(async function boot() {
  await refreshStatus();
  try {
    await loadSettings();
    await refreshVoices();
  } catch (err) {
    toast(err.message, true);
  }

  // Keep the header honest while a model loads or a reload runs.
  setInterval(refreshStatus, 5000);
})();
