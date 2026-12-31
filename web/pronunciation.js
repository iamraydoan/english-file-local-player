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

const PHONEME_TIPS = {
  "θ": "Place tongue tip gently between upper and lower teeth and blow air softly (voiceless).",
  "ð": "Place tongue tip between teeth and vibrate vocal cords (voiced).",
  "æ": "Open mouth wider and spread lips slightly while lowering the tongue.",
  "iː": "Stretch lips into a light smile and hold the vowel slightly longer.",
  "ɪ": "Relax lips and keep the vowel short and crisp.",
  "ʃ": "Round lips slightly forward and push air smoothly without voice.",
  "tʃ": "Start with tongue behind upper teeth (/t/) and release into /ʃ/.",
  "r": "Curl tongue tip slightly back without touching the roof of the mouth.",
  "l": "Touch tongue tip firmly to the ridge behind your upper front teeth.",
  "ŋ": "Raise the back of the tongue to the soft palate; air flows through the nose.",
  "z": "Keep tongue near upper teeth and vibrate vocal cords clearly.",
  "v": "Touch upper front teeth lightly to lower lip and vibrate vocal cords.",
};

function levelTag(score) {
  if (score >= 85) return "Advanced";
  if (score >= 65) return "Intermediate";
  return "Beginner";
}

function speakSample(text, lang) {
  if (!text || !window.speechSynthesis) return;
  try {
    window.speechSynthesis.cancel();
    const u = new SpeechSynthesisUtterance(text);
    u.lang = lang || "en-GB";
    u.rate = 0.92;
    window.speechSynthesis.speak(u);
  } catch { /* ignore */ }
}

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
        <div class="pron-nav">
          <div class="pron-nav-top">
            <div id="pron-overall" class="pron-overall">
              <span class="val" id="pron-overall-val">0</span>
              <span class="lbl">Score</span>
            </div>
            <div>
              <div class="pron-cat-title">Score Details</div>
              <div class="pron-meta" id="pron-transcript"></div>
            </div>
          </div>
          <button type="button" class="pron-cat active" data-tab="pronunciation">
            <div>
              <div class="pron-cat-title">🎙️ Pronunciation</div>
              <div class="pron-cat-sub" id="pron-cat-acc-sub">—</div>
            </div>
            <span class="pron-cat-val" id="pron-cat-acc-val">—</span>
          </button>
          <button type="button" class="pron-cat" data-tab="fluency">
            <div>
              <div class="pron-cat-title">〰️ Fluency</div>
              <div class="pron-cat-sub" id="pron-cat-flu-sub">—</div>
            </div>
            <span class="pron-cat-val" id="pron-cat-flu-val">—</span>
          </button>
          <button type="button" class="pron-cat" data-tab="intonation">
            <div>
              <div class="pron-cat-title">🎵 Intonation</div>
              <div class="pron-cat-sub" id="pron-cat-int-sub">—</div>
            </div>
            <span class="pron-cat-val" id="pron-cat-int-val">—</span>
          </button>
        </div>

        <div class="pron-detail">
          <div class="pron-pane" id="pron-pane-pronunciation">
            <div class="pron-meta">Click any word to inspect sounds</div>
            <div class="pron-sentence" id="pron-words"></div>
            <div class="pron-word-card hidden" id="pron-word-card"></div>
          </div>
          <div class="pron-pane hidden" id="pron-pane-fluency"></div>
          <div class="pron-pane hidden" id="pron-pane-intonation"></div>
        </div>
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
  div.querySelectorAll(".pron-cat").forEach((btn) => {
    btn.addEventListener("click", () => switchResultTab(btn.dataset.tab));
  });

  return div;
}

function switchResultTab(tab) {
  if (!modalEl) return;
  modalEl.querySelectorAll(".pron-cat").forEach((b) => {
    b.classList.toggle("active", b.dataset.tab === tab);
  });
  ["pronunciation", "fluency", "intonation"].forEach((name) => {
    const pane = modalEl.querySelector(`#pron-pane-${name}`);
    if (pane) pane.classList.toggle("hidden", name !== tab);
  });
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

function buildPaceGaugeSvg(wpm, paceLabel) {
  const clamped = Math.max(50, Math.min(250, wpm || 0));
  const ratio = (clamped - 50) / 200; // 0..1 across 50..250
  const angle = Math.PI * (1 - ratio); // pi (left) -> 0 (right)
  const cx = 90, cy = 84, r = 64;
  const nx = cx + (r - 12) * Math.cos(angle);
  const ny = cy - (r - 12) * Math.sin(angle);
  const cls = paceLabel === "Natural" ? "#34d399" : "#fbbf24";
  return `
    <svg class="pron-chart" viewBox="0 0 180 105" aria-label="Pace gauge">
      <path d="M 26 84 A 64 64 0 0 1 154 84" fill="none" stroke="rgba(255,255,255,0.12)" stroke-width="12" stroke-linecap="round"/>
      <path d="M 48 39 A 64 64 0 0 1 132 39" fill="none" stroke="rgba(52,211,153,0.45)" stroke-width="12"/>
      <line x1="${cx}" y1="${cy}" x2="${nx.toFixed(1)}" y2="${ny.toFixed(1)}" stroke="#eef2ff" stroke-width="2.5" stroke-linecap="round"/>
      <circle cx="${cx}" cy="${cy}" r="4" fill="#eef2ff"/>
      <text x="${cx}" y="${cy - 14}" text-anchor="middle" fill="${cls}" font-size="16" font-weight="700">${wpm} wpm</text>
      <text x="24" y="100" text-anchor="middle" fill="#9aa4bf" font-size="10">Slow</text>
      <text x="${cx}" y="100" text-anchor="middle" fill="${cls}" font-size="11" font-weight="600">${paceLabel}</text>
      <text x="156" y="100" text-anchor="middle" fill="#9aa4bf" font-size="10">Fast</text>
    </svg>
  `;
}

function buildPitchChartSvg(intonation) {
  const pts = (intonation?.points || []).filter((p) => p.hz != null);
  if (pts.length < 2) {
    return `<div class="pron-meta">Not enough voiced speech to plot pitch variation.</div>`;
  }
  const w = 420, h = 140, padL = 34, padR = 12, padT = 12, padB = 22;
  const minHz = 60, maxHz = 320;
  const xFor = (i) => padL + (i / (pts.length - 1)) * (w - padL - padR);
  const yFor = (hz) => {
    const c = Math.max(minHz, Math.min(maxHz, hz));
    return padT + (1 - (c - minHz) / (maxHz - minHz)) * (h - padT - padB);
  };
  const mean = intonation.mean_hz || 150;
  const bandTop = yFor(Math.min(maxHz, mean + 45));
  const bandBot = yFor(Math.max(minHz, mean - 45));
  const poly = pts.map((p, i) => `${xFor(i).toFixed(1)},${yFor(p.hz).toFixed(1)}`).join(" ");
  const dots = pts
    .map((p, i) => `<circle cx="${xFor(i).toFixed(1)}" cy="${yFor(p.hz).toFixed(1)}" r="2.8" fill="#60a5fa"/>`)
    .join("");
  return `
    <svg class="pron-chart" viewBox="0 0 ${w} ${h}" aria-label="Pitch variation chart">
      <rect x="${padL}" y="${bandTop.toFixed(1)}" width="${w - padL - padR}" height="${Math.max(6, bandBot - bandTop).toFixed(1)}" fill="rgba(52,211,153,0.14)" rx="4"/>
      <text x="${w - padR - 4}" y="${(bandTop + 11).toFixed(1)}" text-anchor="end" fill="#6ee7b7" font-size="9">Target Range</text>
      <text x="${padL - 4}" y="${yFor(300).toFixed(1)}" text-anchor="end" fill="#9aa4bf" font-size="9">300Hz</text>
      <text x="${padL - 4}" y="${yFor(180).toFixed(1)}" text-anchor="end" fill="#9aa4bf" font-size="9">180Hz</text>
      <text x="${padL - 4}" y="${yFor(80).toFixed(1)}" text-anchor="end" fill="#9aa4bf" font-size="9">80Hz</text>
      <polyline fill="none" stroke="#a78bfa" stroke-width="2" points="${poly}"/>
      ${dots}
    </svg>
  `;
}

function renderWordCard(w) {
  const card = modalEl.querySelector("#pron-word-card");
  if (!w) { card.classList.add("hidden"); return; }
  card.classList.remove("hidden");

  const acc = Math.round(w.accuracy || 0);
  const cls = overallClass(acc);
  const lang = modalEl.querySelector("#pron-lang")?.value || "en-GB";
  const errNote = w.error_type && w.error_type !== "None" ? ` · ${w.error_type}` : "";
  const rows = (w.phonemes || []).map((p) => {
    const pAcc = Math.round(p.accuracy || 0);
    const pCls = overallClass(pAcc);
    const statusText = pAcc >= 80 ? "Correct" : (pAcc >= 60 ? "Warning" : "Incorrect");
    const tip = pAcc < 80 && PHONEME_TIPS[p.phoneme] ? `<div class="pron-ph-tip">${PHONEME_TIPS[p.phoneme]}</div>` : "";
    return `
      <tr>
        <td class="pron-ph-sound">/${p.phoneme}/</td>
        <td class="${pCls}">${pAcc}%</td>
        <td><span class="${pCls}">${statusText}</span>${tip}</td>
      </tr>
    `;
  }).join("");

  card.innerHTML = `
    <div class="pron-wc-head">
      <div class="pron-wc-title">${w.word}<span class="pron-meta">${errNote}</span></div>
      <button type="button" class="pron-hear-btn" id="pron-hear-word">🔊 Hear word</button>
    </div>
    <div class="pron-bar-row ${cls}">
      <div class="pron-bar-track"><div class="pron-bar-fill" style="width:${acc}%"></div></div>
      <span>${acc}%</span>
    </div>
    ${rows ? `<table class="pron-ph-table"><thead><tr><th>Sound</th><th>Score</th><th>You said</th></tr></thead><tbody>${rows}</tbody></table>` : `<div class="pron-meta">No phoneme breakdown available for this word.</div>`}
  `;
  card.querySelector("#pron-hear-word")?.addEventListener("click", () => speakSample(w.word, lang));
}

function renderResult(data) {
  const resEl = modalEl.querySelector("#pron-result");
  resEl.classList.remove("hidden");
  switchResultTab("pronunciation");

  const overall = Math.round(data.overall_score || 0);
  const acc = Math.round(data.accuracy_score || 0);
  const flu = Math.round(data.fluency_score || 0);
  const comp = Math.round(data.completeness_score || 0);
  const ovEl = modalEl.querySelector("#pron-overall");
  ovEl.className = "pron-overall " + overallClass(overall);
  modalEl.querySelector("#pron-overall-val").textContent = String(overall);

  modalEl.querySelector("#pron-transcript").textContent =
    data.transcript ? `Heard: "${data.transcript}"` : "No speech transcript";

  modalEl.querySelector("#pron-cat-acc-val").textContent = `${acc}%`;
  modalEl.querySelector("#pron-cat-acc-val").className = "pron-cat-val " + overallClass(acc);
  modalEl.querySelector("#pron-cat-acc-sub").textContent = levelTag(acc);

  modalEl.querySelector("#pron-cat-flu-val").textContent = `${flu}%`;
  modalEl.querySelector("#pron-cat-flu-val").className = "pron-cat-val " + overallClass(flu);
  modalEl.querySelector("#pron-cat-flu-sub").textContent = levelTag(flu);

  const intInfo = data.intonation_details || {};
  const prosody = data.prosody_score != null ? Math.round(data.prosody_score) : null;
  const intValEl = modalEl.querySelector("#pron-cat-int-val");
  const intSubEl = modalEl.querySelector("#pron-cat-int-sub");
  if (prosody != null) {
    intValEl.textContent = `${prosody}%`;
    intValEl.className = "pron-cat-val " + overallClass(prosody);
    intSubEl.textContent = intInfo.label && intInfo.label !== "Unknown" ? intInfo.label : levelTag(prosody);
  } else {
    intValEl.textContent = intInfo.label && intInfo.label !== "Unknown" ? intInfo.label : "—";
    intValEl.className = "pron-cat-val " + (intInfo.label === "Natural" || intInfo.label === "Expressive" ? "pron-good" : "pron-mid");
    intSubEl.textContent = intInfo.range_hz != null ? `Range ${intInfo.range_hz} Hz` : "Pitch analysis";
  }

  // Pronunciation pane
  const wordsEl = modalEl.querySelector("#pron-words");
  wordsEl.innerHTML = "";
  const words = data.words || [];
  let firstBadWord = null;
  words.forEach((w) => {
    if (w.pause_before_ms) {
      const pause = document.createElement("span");
      pause.className = "pron-pause-tag";
      pause.title = `Pause ${(w.pause_before_ms / 1000).toFixed(2)}s`;
      pause.textContent = `⏸ ${(w.pause_before_ms / 1000).toFixed(1)}s`;
      wordsEl.appendChild(pause);
    }
    const btn = document.createElement("button");
    btn.type = "button";
    const isOmitted = w.error_type === "Omission";
    const cls = isOmitted ? "omitted" : (w.error_type && w.error_type !== "None" ? "bad" : scoreClass(w.accuracy));
    btn.className = `pron-word-inline ${cls}`;
    btn.textContent = w.word;
    btn.title = `Accuracy: ${Math.round(w.accuracy)}%${w.error_type && w.error_type !== "None" ? " · " + w.error_type : ""}`;
    btn.addEventListener("click", () => {
      wordsEl.querySelectorAll(".pron-word-inline").forEach((c) => c.classList.remove("active"));
      btn.classList.add("active");
      renderWordCard(w);
    });
    wordsEl.appendChild(btn);
    if (!firstBadWord && w.accuracy < 80) firstBadWord = { w, btn };
  });
  if (firstBadWord) {
    firstBadWord.btn.classList.add("active");
    renderWordCard(firstBadWord.w);
  } else if (words.length) {
    const firstBtn = wordsEl.querySelector(".pron-word-inline");
    if (firstBtn) firstBtn.classList.add("active");
    renderWordCard(words[0]);
  } else {
    renderWordCard(null);
  }

  // Fluency pane
  const fluInfo = data.fluency_details || {};
  const wpm = fluInfo.wpm ?? 0;
  const paceLabel = fluInfo.pace_label || "—";
  const hes = fluInfo.hesitations ?? 0;
  const hesCls = hes === 0 ? "pron-good" : (hes === 1 ? "pron-mid" : "pron-bad");
  modalEl.querySelector("#pron-pane-fluency").innerHTML = `
    <div class="pron-metrics-grid">
      <div class="pron-metric-box">
        <div class="k">Pace Score</div>
        ${buildPaceGaugeSvg(wpm, paceLabel)}
      </div>
      <div class="pron-metric-box">
        <div class="k">Hesitations (≥ 0.35s)</div>
        <div class="v ${hesCls}">${hes}</div>
        <div class="pron-meta">${hes === 0 ? "Smooth flow" : `Longest pause ${(fluInfo.max_gap_ms / 1000).toFixed(2)}s`}</div>
      </div>
      <div class="pron-metric-box">
        <div class="k">Completeness</div>
        <div class="v ${overallClass(comp)}">${comp}%</div>
        <div class="pron-meta">${comp >= 90 ? "Full sentence spoken" : "Some words missed"}</div>
      </div>
    </div>
  `;

  // Intonation pane
  modalEl.querySelector("#pron-pane-intonation").innerHTML = `
    <div class="pron-wc-head">
      <div class="pron-cat-title">Pitch Variation (Hz)</div>
      <div class="pron-meta">${intInfo.mean_hz != null ? `Mean ${intInfo.mean_hz} Hz · Range ${intInfo.range_hz} Hz (${intInfo.label})` : "No pitch data"}</div>
    </div>
    ${buildPitchChartSvg(intInfo)}
    ${prosody != null ? `<div class="pron-meta">Azure Prosody Score: <strong>${prosody}%</strong></div>` : `<div class="pron-meta">Tip: Switch to <strong>English (US · en-US)</strong> for Azure Prosody scoring; pitch variation works for all accents.</div>`}
  `;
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
