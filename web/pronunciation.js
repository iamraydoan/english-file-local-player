"use strict";

import { apiFetch } from "./api.js";

let modalEl = null;
let currentCtx = null;
let mediaRecorder = null;
let mediaStream = null;
let audioChunks = [];
let recordStartMs = 0;
let recordTimer = null;
let lastAudioUrl = null;

function scoreClass(score) {
  if (score >= 80) return "good";
  if (score >= 60) return "mid";
  return "bad";
}

function overallClass(score) {
  if (score >= 80) return "pron-good";
  if (score >= 60) return "pron-mid";
  return "pron-bad";
}

function encodeWav16kMono(audioBuffer) {
  const numSamples = audioBuffer.length;
  const channel = audioBuffer.getChannelData(0);
  const buffer = new ArrayBuffer(44 + numSamples * 2);
  const view = new DataView(buffer);

  const writeStr = (offset, str) => {
    for (let i = 0; i < str.length; i++) view.setUint8(offset + i, str.charCodeAt(i));
  };

  writeStr(0, "RIFF");
  view.setUint32(4, 36 + numSamples * 2, true);
  writeStr(8, "WAVE");
  writeStr(12, "fmt ");
  view.setUint32(16, 16, true); // PCM
  view.setUint16(20, 1, true); // linear PCM
  view.setUint16(22, 1, true); // mono
  view.setUint32(24, 16000, true); // sample rate
  view.setUint32(28, 16000 * 2, true); // byte rate
  view.setUint16(32, 2, true); // block align
  view.setUint16(34, 16, true); // bits per sample
  writeStr(36, "data");
  view.setUint32(40, numSamples * 2, true);

  let offset = 44;
  for (let i = 0; i < numSamples; i++) {
    const s = Math.max(-1, Math.min(1, channel[i]));
    view.setInt16(offset, s < 0 ? s * 0x8000 : s * 0x7fff, true);
    offset += 2;
  }
  return new Uint8Array(buffer);
}

async function blobToWav16kBase64(blob) {
  const arrayBuf = await blob.arrayBuffer();
  const AudioCtx = window.AudioContext || window.webkitAudioContext;
  const ctx = new AudioCtx();
  let decoded;
  try {
    decoded = await ctx.decodeAudioData(arrayBuf);
  } finally {
    try { await ctx.close(); } catch { /* ignore */ }
  }

  const targetRate = 16000;
  const length = Math.max(1, Math.ceil(decoded.duration * targetRate));
  const offline = new OfflineAudioContext(1, length, targetRate);
  const src = offline.createBufferSource();
  src.buffer = decoded;
  src.connect(offline.destination);
  src.start(0);
  const rendered = await offline.startRendering();
  const wavBytes = encodeWav16kMono(rendered);

  let binary = "";
  const chunkSize = 0x8000;
  for (let i = 0; i < wavBytes.length; i += chunkSize) {
    binary += String.fromCharCode.apply(null, wavBytes.subarray(i, i + chunkSize));
  }
  return btoa(binary);
}

function ensureModal() {
  if (modalEl) return modalEl;
  const div = document.createElement("div");
  div.id = "pronunciation-modal";
  div.className = "pron-modal hidden";
  div.setAttribute("role", "dialog");
  div.setAttribute("aria-modal", "true");
  div.innerHTML = `
    <div class="pron-dialog">
      <div class="pron-head">
        <div>
          <h3>🎙️ Pronunciation Practice</h3>
          <div class="pron-meta" id="pron-meta"></div>
        </div>
        <button type="button" class="pron-close" id="pron-close" title="Close">×</button>
      </div>

      <div class="pron-banner hidden" id="pron-banner"></div>

      <div class="pron-field">
        <div class="pron-field-row">
          <label for="pron-ref-text">Reference sentence / phrase from book</label>
          <button type="button" class="pron-save-btn hidden" id="pron-save-pin">Save text to pin</button>
        </div>
        <textarea id="pron-ref-text" class="pron-textarea" placeholder="Type or paste the sentence you want to practice..."></textarea>
      </div>

      <div class="pron-controls">
        <select id="pron-lang" class="pron-select" title="Accent / Language">
          <option value="en-GB">English (UK · en-GB)</option>
          <option value="en-US">English (US · en-US)</option>
        </select>
        <button type="button" id="pron-rec-btn" class="pron-rec-btn">🎙️ Start Recording</button>
        <span class="pron-meta" id="pron-rec-status"></span>
      </div>

      <audio id="pron-playback" class="pron-playback hidden" controls></audio>

      <div id="pron-result" class="pron-result hidden">
        <div class="pron-scores">
          <div id="pron-overall" class="pron-overall">
            <span class="val" id="pron-overall-val">0</span>
            <span class="lbl">Score</span>
          </div>
          <div class="pron-subscores" id="pron-subscores"></div>
        </div>
        <div class="pron-meta" id="pron-transcript"></div>
        <div class="pron-words" id="pron-words"></div>
        <div class="pron-phonemes hidden" id="pron-phonemes"></div>
      </div>

      <div class="pron-history">
        <div class="pron-history-title">Recent attempts on this page</div>
        <div class="pron-history-list" id="pron-history-list">
          <div class="pron-meta">No attempts yet.</div>
        </div>
      </div>
    </div>
  `;
  document.body.appendChild(div);
  modalEl = div;

  div.addEventListener("click", (e) => {
    if (e.target === div) closeModal();
  });
  div.querySelector("#pron-close").addEventListener("click", closeModal);
  div.querySelector("#pron-rec-btn").addEventListener("click", toggleRecording);
  div.querySelector("#pron-save-pin").addEventListener("click", saveTextToPin);

  return div;
}

function showBanner(msg, isError = false) {
  const b = modalEl.querySelector("#pron-banner");
  if (!msg) {
    b.classList.add("hidden");
    b.classList.remove("error");
    b.textContent = "";
    return;
  }
  b.textContent = msg;
  b.classList.remove("hidden");
  b.classList.toggle("error", Boolean(isError));
}

function stopMediaTracks() {
  if (recordTimer) {
    clearInterval(recordTimer);
    recordTimer = null;
  }
  if (mediaStream) {
    for (const t of mediaStream.getTracks()) t.stop();
    mediaStream = null;
  }
}

function closeModal() {
  if (mediaRecorder && mediaRecorder.state === "recording") {
    try { mediaRecorder.stop(); } catch { /* ignore */ }
  }
  stopMediaTracks();
  if (modalEl) modalEl.classList.add("hidden");
}

async function saveTextToPin() {
  if (!currentCtx?.pin?.id) return;
  const text = modalEl.querySelector("#pron-ref-text").value.trim();
  const btn = modalEl.querySelector("#pron-save-pin");
  btn.disabled = true;
  try {
    const res = await apiFetch(`/api/pins/${currentCtx.pin.id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ media_id: text }),
    });
    if (!res.ok) throw new Error();
    const updated = await res.json();
    currentCtx.pin.media_id = updated.media_id;
    if (typeof currentCtx.onPinUpdated === "function") currentCtx.onPinUpdated(updated);
    showBanner("Saved sentence to this pin.");
    setTimeout(() => showBanner(""), 2000);
  } catch {
    showBanner("Could not save text to pin.", true);
  } finally {
    btn.disabled = false;
  }
}

async function loadHistory() {
  if (!currentCtx) return;
  const list = modalEl.querySelector("#pron-history-list");
  try {
    const qs = new URLSearchParams({
      level_id: currentCtx.levelId,
      book: currentCtx.book,
      page: String(currentCtx.page),
      limit: "10",
    });
    const res = await apiFetch(`/api/pronunciation/history?${qs}`);
    if (!res.ok) return;
    const data = await res.json();
    const attempts = data.attempts || [];
    if (!attempts.length) {
      list.innerHTML = `<div class="pron-meta">No attempts on this page yet.</div>`;
      return;
    }
    list.innerHTML = "";
    for (const a of attempts) {
      const row = document.createElement("div");
      row.className = "pron-history-item";
      const txt = document.createElement("span");
      txt.className = "txt";
      txt.textContent = a.reference_text;
      txt.title = a.reference_text;
      const sc = document.createElement("span");
      sc.className = overallClass(a.overall_score);
      sc.textContent = `${Math.round(a.overall_score)}/100`;
      row.append(txt, sc);
      list.appendChild(row);
    }
  } catch { /* ignore */ }
}

function renderResult(data) {
  const resEl = modalEl.querySelector("#pron-result");
  resEl.classList.remove("hidden");

  const overall = Math.round(data.overall_score || 0);
  const ovEl = modalEl.querySelector("#pron-overall");
  ovEl.className = "pron-overall " + overallClass(overall);
  modalEl.querySelector("#pron-overall-val").textContent = String(overall);

  const sub = modalEl.querySelector("#pron-subscores");
  const stats = [
    ["Accuracy", Math.round(data.accuracy_score || 0)],
    ["Fluency", Math.round(data.fluency_score || 0)],
    ["Completeness", Math.round(data.completeness_score || 0)],
  ];
  if (data.prosody_score != null) {
    stats.push(["Prosody", Math.round(data.prosody_score)]);
  }
  sub.innerHTML = stats
    .map(([k, v]) => `<div class="pron-stat"><div class="k">${k}</div><div class="v ${overallClass(v)}">${v}</div></div>`)
    .join("");

  modalEl.querySelector("#pron-transcript").textContent =
    data.transcript ? `Heard: "${data.transcript}"` : "";

  const wordsEl = modalEl.querySelector("#pron-words");
  const phEl = modalEl.querySelector("#pron-phonemes");
  wordsEl.innerHTML = "";
  phEl.classList.add("hidden");
  phEl.innerHTML = "";

  for (const w of data.words || []) {
    const btn = document.createElement("button");
    btn.type = "button";
    const cls = w.error_type && w.error_type !== "None" ? "bad" : scoreClass(w.accuracy);
    btn.className = `pron-word ${cls}`;
    btn.textContent = w.word;
    btn.title = `Accuracy: ${Math.round(w.accuracy)}${w.error_type && w.error_type !== "None" ? " · " + w.error_type : ""}`;
    btn.addEventListener("click", () => {
      for (const child of wordsEl.children) child.classList.remove("active");
      btn.classList.add("active");
      phEl.classList.remove("hidden");
      const phs = (w.phonemes || [])
        .map((p) => `<span class="pron-ph ${overallClass(p.accuracy)}">/${p.phoneme}/ ${Math.round(p.accuracy)}</span>`)
        .join("");
      const errNote = w.error_type && w.error_type !== "None" ? ` (${w.error_type})` : "";
      phEl.innerHTML = `<strong>${w.word}</strong>: ${Math.round(w.accuracy)}/100${errNote} ${phs}`;
    });
    wordsEl.appendChild(btn);
  }
}

async function toggleRecording() {
  const btn = modalEl.querySelector("#pron-rec-btn");
  const statusEl = modalEl.querySelector("#pron-rec-status");
  const refText = modalEl.querySelector("#pron-ref-text").value.trim();

  if (mediaRecorder && mediaRecorder.state === "recording") {
    btn.disabled = true;
    statusEl.textContent = "Processing & scoring...";
    mediaRecorder.stop();
    return;
  }

  if (!refText) {
    showBanner("Please enter or paste a sentence first.", true);
    return;
  }
  showBanner("");

  if (!navigator.mediaDevices?.getUserMedia) {
    showBanner("Microphone recording is not supported in this browser.", true);
    return;
  }

  try {
    mediaStream = await navigator.mediaDevices.getUserMedia({ audio: true });
  } catch {
    showBanner("Microphone permission denied.", true);
    return;
  }

  audioChunks = [];
  mediaRecorder = new MediaRecorder(mediaStream);
  mediaRecorder.ondataavailable = (e) => {
    if (e.data && e.data.size > 0) audioChunks.push(e.data);
  };
  mediaRecorder.onstop = async () => {
    const durationMs = Date.now() - recordStartMs;
    stopMediaTracks();
    btn.classList.remove("recording");
    btn.textContent = "🎙️ Start Recording";

    const blob = new Blob(audioChunks, { type: mediaRecorder.mimeType || "audio/webm" });
    const pb = modalEl.querySelector("#pron-playback");
    if (lastAudioUrl) URL.revokeObjectURL(lastAudioUrl);
    lastAudioUrl = URL.createObjectURL(blob);
    pb.src = lastAudioUrl;
    pb.classList.remove("hidden");

    try {
      const audioBase64 = await blobToWav16kBase64(blob);
      const language = modalEl.querySelector("#pron-lang").value;
      const res = await apiFetch("/api/pronunciation/assess", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          level_id: currentCtx.levelId,
          book: currentCtx.book,
          page: currentCtx.page,
          pin_id: currentCtx.pin?.id ?? null,
          reference_text: refText,
          audio_base64: audioBase64,
          language,
          duration_ms: durationMs,
        }),
      });
      const payload = await res.json();
      if (!res.ok) {
        showBanner(payload.detail || "Pronunciation assessment failed.", true);
      } else {
        renderResult(payload);
        loadHistory();
      }
    } catch (err) {
      showBanner("Failed to assess audio: " + (err?.message || "network error"), true);
    } finally {
      btn.disabled = false;
      statusEl.textContent = "";
    }
  };

  recordStartMs = Date.now();
  mediaRecorder.start();
  btn.classList.add("recording");
  btn.textContent = "⏹ Stop & Score";
  statusEl.textContent = "0.0s";
  recordTimer = setInterval(() => {
    const sec = ((Date.now() - recordStartMs) / 1000).toFixed(1);
    statusEl.textContent = `Recording ${sec}s...`;
  }, 100);
}

export async function openPronunciationModal(ctx) {
  ensureModal();
  currentCtx = ctx;

  modalEl.querySelector("#pron-meta").textContent =
    `${ctx.levelId} · ${String(ctx.book || "").toUpperCase()} p.${ctx.page}`;
  modalEl.querySelector("#pron-ref-text").value = ctx.pin?.media_id || ctx.initialText || "";
  modalEl.querySelector("#pron-save-pin").classList.toggle("hidden", !ctx.pin?.id);
  modalEl.querySelector("#pron-result").classList.add("hidden");
  modalEl.querySelector("#pron-playback").classList.add("hidden");
  modalEl.querySelector("#pron-rec-status").textContent = "";
  showBanner("");

  modalEl.classList.remove("hidden");

  try {
    const res = await apiFetch("/api/pronunciation/status");
    if (res.ok) {
      const st = await res.json();
      if (st.default_language) {
        modalEl.querySelector("#pron-lang").value = st.default_language;
      }
      const meta = modalEl.querySelector("#pron-meta");
      const provLabel = st.provider === "pronunciada" ? "Pronunciada (offline)" : "Azure Speech";
      meta.textContent = `${ctx.levelId} · ${String(ctx.book || "").toUpperCase()} p.${ctx.page} · ${provLabel}`;
      if (!st.configured) {
        showBanner(
          "Provider is not configured. Set EF_AZURE_SPEECH_KEY & EF_AZURE_SPEECH_REGION, or set EF_PRONUNCIATION_PROVIDER=pronunciada in .env."
        );
      }
    }
  } catch { /* ignore */ }

  loadHistory();
}
