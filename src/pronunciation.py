"""Pronunciation assessment providers (Azure Speech REST API & local Pronunciada)."""

from __future__ import annotations

import base64
import importlib.util
import json
import os
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request


class PronunciationConfigError(Exception):
    """Raised when the selected pronunciation provider is not configured."""


class PronunciationServiceError(Exception):
    """Raised when a pronunciation provider returns an error or invalid response."""

    def __init__(self, message: str, status_code: int = 502):
        super().__init__(message)
        self.status_code = status_code


_PRONUNCIADA_LOCK = threading.Lock()
_PRONUNCIADA_SCORERS: dict[str, object] = {}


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


def _assess_azure(wav_bytes: bytes, ref: str, lang: str, timeout: float = 20.0) -> dict:
    cfg = get_azure_config()
    if not cfg["configured"]:
        raise PronunciationConfigError(
            "Azure Speech is not configured. Set EF_AZURE_SPEECH_KEY and EF_AZURE_SPEECH_REGION."
        )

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
    return result


def _assess_pronunciada(wav_bytes: bytes, ref: str, lang: str) -> dict:
    if not is_pronunciada_installed():
        raise PronunciationConfigError(
            "Pronunciada is not installed. Run `pip install pronunciada` or rebuild the Docker image."
        )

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
