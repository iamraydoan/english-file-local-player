"""Pronunciation assessment providers (Azure Speech REST API & local Pronunciada)."""

from __future__ import annotations

import base64
import importlib.util
import io
import json
import os
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
import wave
from pathlib import Path


class PronunciationConfigError(Exception):
    """Raised when the selected pronunciation provider is not configured."""


class PronunciationServiceError(Exception):
    """Raised when a pronunciation provider returns an error or invalid response."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


_PRONUNCIADA_LOCK = threading.Lock()
_PRONUNCIADA_SCORERS: dict[str, object] = {}

_SILERO_LOCK = threading.Lock()
_SILERO_SESSION = None
_SILERO_URL = "https://github.com/snakers4/silero-vad/raw/master/src/silero_vad/data/silero_vad.onnx"
_SILERO_MODEL_PATH = Path(__file__).resolve().parent / "models" / "silero_vad.onnx"


def is_pronunciada_installed() -> bool:
    return importlib.util.find_spec("pronunciada") is not None


def get_azure_config() -> dict:
    key = os.environ.get("EF_AZURE_SPEECH_KEY", "").strip()
    region = os.environ.get("EF_AZURE_SPEECH_REGION", "").strip()
    language = os.environ.get("EF_AZURE_SPEECH_LANGUAGE", "en-GB").strip() or "en-GB"
    return {
        "key": key,
        "region": region,
        "language": language,
        "configured": bool(key and region),
    }


def get_provider_config() -> dict:
    raw = os.environ.get("EF_PRONUNCIATION_PROVIDER", "azure").strip().lower() or "azure"
    azure_cfg = get_azure_config()
    pron_ok = is_pronunciada_installed()

    if raw == "auto":
        active = "azure" if azure_cfg["configured"] else ("pronunciada" if pron_ok else "azure")
    elif raw in ("azure", "pronunciada"):
        active = raw
    else:
        active = "azure"

    configured = azure_cfg["configured"] if active == "azure" else pron_ok
    return {
        "provider": active,
        "configured": bool(configured),
        "azure_configured": bool(azure_cfg["configured"]),
        "pronunciada_available": bool(pron_ok),
        "region": azure_cfg["region"] if active == "azure" and azure_cfg["configured"] else "",
        "default_language": azure_cfg["language"],
    }


def is_configured() -> bool:
    return bool(get_provider_config()["configured"])


def _build_assessment_header(reference_text: str, language: str) -> str:
    payload: dict = {
        "ReferenceText": reference_text,
        "GradingSystem": "HundredMark",
        "Granularity": "Phoneme",
        "Dimension": "Comprehensive",
        "EnableMiscue": True,
    }
    if language.lower() == "en-us":
        payload["EnableProsodyAssessment"] = True
    raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return base64.b64encode(raw).decode("ascii")


def parse_azure_response(data: dict) -> dict:
    """Normalize Azure Speech Pronunciation Assessment JSON into a clean dict."""
    status = data.get("RecognitionStatus")
    if status and status not in ("Success", "InitialSilenceTimeout", "BabbleTimeout"):
        raise PronunciationServiceError(f"Azure recognition status: {status}", status_code=422)

    nbest = data.get("NBest") or []
    if not nbest:
        return {
            "transcript": data.get("DisplayText") or "",
            "overall_score": 0.0,
            "accuracy_score": 0.0,
            "fluency_score": 0.0,
            "completeness_score": 0.0,
            "prosody_score": None,
            "words": [],
        }

    best = nbest[0]
    pa = best.get("PronunciationAssessment") or {}
    words_out = []
    for w in best.get("Words") or []:
        wpa = w.get("PronunciationAssessment") or {}
        phonemes_out = []
        for p in w.get("Phonemes") or []:
            ppa = p.get("PronunciationAssessment") or {}
            phonemes_out.append({
                "phoneme": p.get("Phoneme") or "",
                "accuracy": float(ppa.get("AccuracyScore", 0.0)),
            })
        words_out.append({
            "word": w.get("Word") or "",
            "accuracy": float(wpa.get("AccuracyScore", 0.0)),
            "error_type": wpa.get("ErrorType") or "None",
            "offset_ms": round(float(w["Offset"]) / 10_000.0, 1) if w.get("Offset") is not None else None,
            "duration_ms": round(float(w["Duration"]) / 10_000.0, 1) if w.get("Duration") is not None else None,
            "phonemes": phonemes_out,
        })

    prosody = pa.get("ProsodyScore")
    return {
        "transcript": best.get("Display") or best.get("Lexical") or data.get("DisplayText") or "",
        "overall_score": float(pa.get("PronScore", 0.0)),
        "accuracy_score": float(pa.get("AccuracyScore", 0.0)),
        "fluency_score": float(pa.get("FluencyScore", 0.0)),
        "completeness_score": float(pa.get("CompletenessScore", 0.0)),
        "prosody_score": float(prosody) if prosody is not None else None,
        "words": words_out,
    }


def _to_pct(val: float | None, default: float = 0.0) -> float:
    if val is None:
        return default
    v = float(val)
    return round(v * 100.0 if v <= 1.0 else v, 1)


def parse_pronunciada_result(res) -> dict:
    """Normalize a ``pronunciada.SentenceResult`` into our standard schema."""
    scores = getattr(res, "scores", None) or {}
    overall = _to_pct(scores.get("total", getattr(res, "prob", 0.0)))
    accuracy = _to_pct(scores.get("accuracy", getattr(res, "prob", 0.0)))
    fluency = _to_pct(scores.get("fluency", getattr(res, "fluency", 0.0)))
    completeness = _to_pct(getattr(res, "completeness", None), default=100.0)
    prosody_raw = scores.get("prosodic")
    prosody = _to_pct(prosody_raw) if prosody_raw is not None else None

    words_out = []
    spoken_words = []
    for w in getattr(res, "words", None) or []:
        omitted = bool(getattr(w, "omitted", False))
        w_raw = getattr(w, "score", None)
        if w_raw is None:
            w_raw = getattr(w, "prob", 0.0)
        w_acc = 0.0 if omitted else _to_pct(w_raw)

        if omitted:
            err = "Omission"
        else:
            spoken_words.append(getattr(w, "text", "") or "")
            err = "Mispronunciation" if w_acc < 60.0 else "None"

        phones_out = []
        for p in getattr(w, "phones", None) or []:
            p_raw = getattr(p, "score", None)
            if p_raw is None:
                p_raw = getattr(p, "prob", 0.0)
            phones_out.append({
                "phoneme": getattr(p, "ipa", "") or "",
                "accuracy": _to_pct(p_raw),
            })

        words_out.append({
            "word": getattr(w, "text", "") or "",
            "accuracy": w_acc,
            "error_type": err,
            "phonemes": phones_out,
        })

    return {
        "transcript": " ".join(x for x in spoken_words if x),
        "overall_score": overall,
        "accuracy_score": accuracy,
        "fluency_score": fluency,
        "completeness_score": completeness,
        "prosody_score": prosody,
        "words": words_out,
    }


def _get_pronunciada_scorer(lang_code: str):
    from pronunciada import Scorer

    with _PRONUNCIADA_LOCK:
        scorer = _PRONUNCIADA_SCORERS.get(lang_code)
        if scorer is None:
            scorer = Scorer(lang_code)
            _PRONUNCIADA_SCORERS[lang_code] = scorer
        return scorer


def _get_silero_session():
    global _SILERO_SESSION
    with _SILERO_LOCK:
        if _SILERO_SESSION is not None:
            return _SILERO_SESSION
        import onnxruntime as ort

        model_path = _SILERO_MODEL_PATH
        if not model_path.exists():
            model_path.parent.mkdir(parents=True, exist_ok=True)
            urllib.request.urlretrieve(_SILERO_URL, str(model_path))
        _SILERO_SESSION = ort.InferenceSession(
            str(model_path),
            providers=["CPUExecutionProvider"],
        )
        return _SILERO_SESSION


def trim_wav_silence(
    wav_bytes: bytes,
    threshold: float = 0.45,
    pad_ms: int = 240,
) -> bytes:
    """Trim leading and trailing non-speech from a 16kHz mono PCM WAV using Silero VAD.

    Raises ValueError if the recording contains no detectable speech so silent
    or noise-only clips do not waste Azure Speech quota. Unrecognized or
    non-16kHz PCM WAV payloads are returned unchanged.
    """
    try:
        import numpy as np
        sess = _get_silero_session()
    except Exception:
        return wav_bytes

    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            nchannels = wf.getnchannels()
            sampwidth = wf.getsampwidth()
            framerate = wf.getframerate()
            pcm = wf.readframes(wf.getnframes())
    except (wave.Error, EOFError):
        return wav_bytes

    if nchannels != 1 or sampwidth != 2 or framerate != 16000:
        return wav_bytes

    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    chunk_size = 512
    context_size = 64
    if len(samples) < chunk_size * 2:
        return wav_bytes

    n_chunks = len(samples) // chunk_size
    state = np.zeros((2, 1, 128), dtype=np.float32)
    context = np.zeros(context_size, dtype=np.float32)
    sr = np.array(16000, dtype=np.int64)

    probs: list[float] = []
    for i in range(n_chunks):
        chunk = samples[i * chunk_size : (i + 1) * chunk_size]
        inp = np.concatenate([context, chunk])[None, :]
        out, state = sess.run(None, {"input": inp, "state": state, "sr": sr})
        probs.append(float(out[0, 0]))
        context = chunk[-context_size:]

    flags = [p >= threshold for p in probs]
    active = [
        i
        for i in range(n_chunks)
        if sum(flags[max(0, i - 1) : min(n_chunks, i + 2)]) >= 2
    ]
    if not active:
        raise ValueError("No speech detected. Check your microphone and try again.")

    pad_chunks = max(0, (pad_ms * 16) // chunk_size)
    start_sample = max(0, (active[0] - pad_chunks) * chunk_size)
    end_sample = min(len(samples), (active[-1] + 1 + pad_chunks) * chunk_size)
    trimmed_pcm = pcm[start_sample * 2 : end_sample * 2]

    out_buf = io.BytesIO()
    with wave.open(out_buf, "wb") as wf_out:
        wf_out.setnchannels(nchannels)
        wf_out.setsampwidth(sampwidth)
        wf_out.setframerate(framerate)
        wf_out.writeframes(trimmed_pcm)
    return out_buf.getvalue()


def _wav_duration_ms(wav_bytes: bytes) -> int:
    try:
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            rate = wf.getframerate()
            if rate > 0:
                return int(round((wf.getnframes() / rate) * 1000))
    except (wave.Error, EOFError):
        pass
    return 0


def compute_pitch_metrics(wav_bytes: bytes) -> dict:
    """Estimate F0 pitch contour (Hz) over voiced frames of a 16kHz mono PCM WAV."""
    empty = {
        "points": [],
        "mean_hz": None,
        "min_hz": None,
        "max_hz": None,
        "range_hz": None,
        "label": "Unknown",
    }
    try:
        import numpy as np

        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            if wf.getnchannels() != 1 or wf.getsampwidth() != 2 or wf.getframerate() != 16000:
                return empty
            pcm = wf.readframes(wf.getnframes())
    except (ImportError, wave.Error, EOFError):
        return empty

    samples = np.frombuffer(pcm, dtype=np.int16).astype(np.float32) / 32768.0
    sr = 16000
    win = int(0.04 * sr)   # 40 ms
    hop = int(0.02 * sr)   # 20 ms
    min_lag = int(sr / 350)
    max_lag = int(sr / 70)
    if len(samples) < win:
        return empty

    raw_points: list[dict] = []
    voiced_hz: list[float] = []
    for start in range(0, len(samples) - win + 1, hop):
        frame = samples[start : start + win]
        frame = frame - np.mean(frame)
        rms = float(np.sqrt(np.mean(frame * frame)))
        t_ms = int(round((start / sr) * 1000))
        if rms < 0.015:
            raw_points.append({"t_ms": t_ms, "hz": None})
            continue

        corr = np.correlate(frame, frame, mode="full")[win - 1 :]
        if corr[0] <= 0:
            raw_points.append({"t_ms": t_ms, "hz": None})
            continue
        norm_corr = corr / corr[0]
        seg = norm_corr[min_lag : max_lag + 1]
        peak_idx = int(np.argmax(seg))
        peak_val = float(seg[peak_idx])
        if peak_val < 0.45:
            raw_points.append({"t_ms": t_ms, "hz": None})
            continue

        hz = round(sr / (min_lag + peak_idx), 1)
        voiced_hz.append(hz)
        raw_points.append({"t_ms": t_ms, "hz": hz})

    if not voiced_hz:
        return empty

    step = max(1, len(raw_points) // 32)
    points = raw_points[::step]
    p10, p90 = float(np.percentile(voiced_hz, 10)), float(np.percentile(voiced_hz, 90))
    range_hz = round(max(0.0, p90 - p10), 1)
    mean_hz = round(float(np.mean(voiced_hz)), 1)
    label = "Monotone" if range_hz < 25 else ("Natural" if range_hz <= 140 else "Expressive")
    return {
        "points": points,
        "mean_hz": mean_hz,
        "min_hz": round(min(voiced_hz), 1),
        "max_hz": round(max(voiced_hz), 1),
        "range_hz": range_hz,
        "label": label,
    }


def compute_fluency_metrics(words: list[dict], wav_bytes: bytes) -> dict:
    """Compute real Pace (WPM) and Hesitation/Pause counts from word timestamps."""
    spoken = [w for w in (words or []) if w.get("error_type") != "Omission"]
    timed = [w for w in spoken if w.get("offset_ms") is not None and w.get("duration_ms") is not None]

    hesitations = 0
    max_gap_ms = 0
    if len(timed) >= 2:
        for i in range(1, len(timed)):
            prev_end = timed[i - 1]["offset_ms"] + timed[i - 1]["duration_ms"]
            gap = round(timed[i]["offset_ms"] - prev_end)
            if gap >= 350:
                hesitations += 1
                timed[i]["pause_before_ms"] = gap
            if gap > max_gap_ms:
                max_gap_ms = gap
        span_ms = max(200.0, (timed[-1]["offset_ms"] + timed[-1]["duration_ms"]) - timed[0]["offset_ms"])
    else:
        span_ms = float(max(200, _wav_duration_ms(wav_bytes)))

    wpm = int(round((len(spoken) / (span_ms / 60_000.0)))) if spoken and span_ms > 0 else 0
    pace_label = "Slow" if wpm < 110 else ("Natural" if wpm <= 170 else "Fast")
    return {
        "wpm": wpm,
        "pace_label": pace_label,
        "hesitations": hesitations,
        "max_gap_ms": max_gap_ms,
        "speech_duration_ms": int(round(span_ms)),
    }


def _assess_azure(wav_bytes: bytes, ref: str, lang: str, timeout: float = 20.0) -> dict:
    cfg = get_azure_config()
    if not cfg["configured"]:
        raise PronunciationConfigError(
            "Azure Speech is not configured. Set EF_AZURE_SPEECH_KEY and EF_AZURE_SPEECH_REGION."
        )
    wav_bytes = trim_wav_silence(wav_bytes)

    qs = urllib.parse.urlencode({"language": lang, "format": "detailed"})
    url = (
        f"https://{cfg['region']}.stt.speech.microsoft.com/"
        f"speech/recognition/conversation/cognitiveservices/v1?{qs}"
    )
    headers = {
        "Ocp-Apim-Subscription-Key": cfg["key"],
        "Content-Type": "audio/wav; codecs=audio/pcm; samplerate=16000",
        "Accept": "application/json",
        "Pronunciation-Assessment": _build_assessment_header(ref, lang),
    }

    req = urllib.request.Request(url, data=wav_bytes, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as exc:
        err_body = ""
        try:
            err_body = exc.read().decode("utf-8", errors="replace")[:300]
        except Exception:
            pass
        raise PronunciationServiceError(
            f"Azure Speech HTTP {exc.code}: {err_body or exc.reason}",
            status_code=502 if exc.code >= 500 else 400,
        ) from exc
    except (urllib.error.URLError, OSError, TimeoutError) as exc:
        raise PronunciationServiceError(f"Azure Speech request failed: {exc}", status_code=502) from exc

    try:
        parsed = json.loads(body)
    except ValueError as exc:
        raise PronunciationServiceError("Invalid JSON response from Azure Speech", status_code=502) from exc

    result = parse_azure_response(parsed)
    result["language"] = lang
    result["provider"] = "azure"
    result["fluency_details"] = compute_fluency_metrics(result.get("words") or [], wav_bytes)
    result["intonation_details"] = compute_pitch_metrics(wav_bytes)
    return result


def _assess_pronunciada(wav_bytes: bytes, ref: str, lang: str) -> dict:
    if not is_pronunciada_installed():
        raise PronunciationConfigError(
            "Pronunciada is not installed. Run `pip install pronunciada` or rebuild the Docker image."
        )
    wav_bytes = trim_wav_silence(wav_bytes)

    short_lang = (lang.split("-")[0] or "en").lower()
    tmp_path = None
    try:
        with tempfile.NamedTemporaryFile(suffix=".wav", delete=False) as tmp:
            tmp.write(wav_bytes)
            tmp_path = tmp.name
        scorer = _get_pronunciada_scorer(short_lang)
        raw_res = scorer.score(tmp_path, ref)
    except PronunciationConfigError:
        raise
    except Exception as exc:
        raise PronunciationServiceError(f"Pronunciada scoring failed: {exc}", status_code=500) from exc
    finally:
        if tmp_path:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    result = parse_pronunciada_result(raw_res)
    result["language"] = lang
    result["provider"] = "pronunciada"
    result["fluency_details"] = compute_fluency_metrics(result.get("words") or [], wav_bytes)
    result["intonation_details"] = compute_pitch_metrics(wav_bytes)
    return result


def assess_pronunciation(
    wav_bytes: bytes,
    reference_text: str,
    language: str | None = None,
    provider: str | None = None,
    timeout: float = 20.0,
) -> dict:
    """Assess 16kHz mono PCM WAV bytes using the configured provider."""
    cfg = get_provider_config()
    selected = (provider or cfg["provider"] or "azure").strip().lower()
    if selected not in ("azure", "pronunciada"):
        raise ValueError(f"Unsupported pronunciation provider: {selected}")

    lang = (language or cfg["default_language"] or "en-GB").strip()
    ref = (reference_text or "").strip()
    if not ref:
        raise ValueError("reference_text is required")
    if not wav_bytes:
        raise ValueError("audio data is empty")

    if selected == "pronunciada":
        return _assess_pronunciada(wav_bytes, ref, lang)
    return _assess_azure(wav_bytes, ref, lang, timeout=timeout)
