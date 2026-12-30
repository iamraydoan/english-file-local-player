"""Unit tests for Azure pronunciation assessment, speak pins, and attempt history."""

from __future__ import annotations

import base64
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src import db, pronunciation  # noqa: E402


class PronunciationTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self._db_path = Path(self._tmp.name) / "test_state.db"
        db.connect(self._db_path)

    def tearDown(self) -> None:
        conn = getattr(db, "_CONNECTION", None)
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass
            db._CONNECTION = None
        self._tmp.cleanup()

    def test_parse_azure_response(self) -> None:
        sample = {
            "RecognitionStatus": "Success",
            "NBest": [
                {
                    "Display": "Hello world.",
                    "PronunciationAssessment": {
                        "PronScore": 88.5,
                        "AccuracyScore": 90.0,
                        "FluencyScore": 85.0,
                        "CompletenessScore": 100.0,
                    },
                    "Words": [
                        {
                            "Word": "hello",
                            "PronunciationAssessment": {
                                "AccuracyScore": 92.0,
                                "ErrorType": "None",
                            },
                            "Phonemes": [
                                {"Phoneme": "h", "PronunciationAssessment": {"AccuracyScore": 95.0}},
                                {"Phoneme": "ə", "PronunciationAssessment": {"AccuracyScore": 89.0}},
                            ],
                        },
                        {
                            "Word": "world",
                            "PronunciationAssessment": {
                                "AccuracyScore": 72.0,
                                "ErrorType": "Mispronunciation",
                            },
                            "Phonemes": [],
                        },
                    ],
                }
            ],
        }
        parsed = pronunciation.parse_azure_response(sample)
        self.assertEqual(parsed["transcript"], "Hello world.")
        self.assertEqual(parsed["overall_score"], 88.5)
        self.assertEqual(len(parsed["words"]), 2)
        self.assertEqual(parsed["words"][0]["phonemes"][0]["phoneme"], "h")
        self.assertEqual(parsed["words"][1]["error_type"], "Mispronunciation")

    def test_db_attempts_and_speak_pin_update(self) -> None:
        pin = db.create_pin(
            "01. Beginner", "sb", 12, 0.25, 0.40,
            "speak", "How are you?", "Speak", profile_id="default",
        )
        self.assertEqual(pin["media_type"], "speak")
        self.assertEqual(pin["media_id"], "How are you?")

        updated = db.update_pin(pin["id"], media_id="Nice to meet you.", profile_id="default")
        self.assertIsNotNone(updated)
        self.assertEqual(updated["media_id"], "Nice to meet you.")
        self.assertAlmostEqual(updated["x"], 0.25)

        saved = db.create_pronunciation_attempt(
            profile_id="default",
            level_id="01. Beginner",
            book="sb",
            page=12,
            pin_id=pin["id"],
            reference_text="Nice to meet you.",
            transcript="Nice to meet you.",
            language="en-GB",
            overall_score=91.0,
            accuracy_score=93.0,
            fluency_score=89.0,
            completeness_score=100.0,
            words=[{"word": "nice", "accuracy": 95.0, "error_type": "None", "phonemes": []}],
            duration_ms=1400,
        )
        self.assertEqual(saved["overall_score"], 91.0)
        self.assertEqual(saved["pin_id"], pin["id"])

        items = db.list_pronunciation_attempts(profile_id="default", level_id="01. Beginner", book="sb", page=12)
        self.assertEqual(len(items), 1)
        self.assertEqual(items[0]["words"][0]["word"], "nice")

        other = db.list_pronunciation_attempts(profile_id="student_2")
        self.assertEqual(other, [])

    def test_parse_pronunciada_result(self) -> None:
        from types import SimpleNamespace

        fake = SimpleNamespace(
            prob=0.67,
            fluency=0.81,
            completeness=1.0,
            scores={"total": 0.74, "accuracy": 0.78, "fluency": 0.81, "prosodic": 0.72},
            words=[
                SimpleNamespace(
                    text="float",
                    prob=0.41,
                    score=0.41,
                    omitted=False,
                    phones=[SimpleNamespace(ipa="l", prob=0.64, score=0.64)],
                ),
                SimpleNamespace(
                    text="today",
                    prob=0.0,
                    score=0.0,
                    omitted=True,
                    phones=[],
                ),
            ],
        )
        parsed = pronunciation.parse_pronunciada_result(fake)
        self.assertEqual(parsed["overall_score"], 74.0)
        self.assertEqual(parsed["accuracy_score"], 78.0)
        self.assertEqual(parsed["fluency_score"], 81.0)
        self.assertEqual(parsed["prosody_score"], 72.0)
        self.assertEqual(parsed["completeness_score"], 100.0)
        self.assertEqual(parsed["transcript"], "float")
        self.assertEqual(parsed["words"][0]["error_type"], "Mispronunciation")
        self.assertEqual(parsed["words"][0]["phonemes"][0]["ipa" if False else "phoneme"], "l")
        self.assertEqual(parsed["words"][0]["phonemes"][0]["accuracy"], 64.0)
        self.assertEqual(parsed["words"][1]["error_type"], "Omission")

    def test_provider_selection(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "EF_PRONUNCIATION_PROVIDER": "auto",
                "EF_AZURE_SPEECH_KEY": "",
                "EF_AZURE_SPEECH_REGION": "",
            },
        ):
            cfg = pronunciation.get_provider_config()
            self.assertEqual(cfg["provider"], "pronunciada")
            self.assertTrue(cfg["configured"])

    def test_assess_requires_config(self) -> None:
        with mock.patch.dict(
            os.environ,
            {
                "EF_PRONUNCIATION_PROVIDER": "azure",
                "EF_AZURE_SPEECH_KEY": "",
                "EF_AZURE_SPEECH_REGION": "",
            },
        ):
            with self.assertRaises(pronunciation.PronunciationConfigError):
                pronunciation.assess_pronunciation(b"RIFF....", "Hello")

    def test_server_endpoints_if_fastapi_available(self) -> None:
        try:
            from fastapi.testclient import TestClient
            from src import server
        except (ImportError, RuntimeError):
            self.skipTest("fastapi TestClient / httpx not installed in host python")

        client = TestClient(server.app)
        st = client.get("/api/pronunciation/status")
        self.assertEqual(st.status_code, 200)
        self.assertIn("configured", st.json())

        fake_result = {
            "transcript": "Good morning",
            "overall_score": 85.0,
            "accuracy_score": 86.0,
            "fluency_score": 84.0,
            "completeness_score": 100.0,
            "prosody_score": None,
            "words": [{"word": "good", "accuracy": 85.0, "error_type": "None", "phonemes": []}],
            "language": "en-GB",
            "provider": "azure",
        }
        audio_b64 = base64.b64encode(b"RIFF0000WAVEfmt ").decode("ascii")
        with mock.patch("src.pronunciation.assess_pronunciation", return_value=fake_result):
            resp = client.post(
                "/api/pronunciation/assess",
                json={
                    "level_id": "01. Beginner",
                    "book": "sb",
                    "page": 5,
                    "reference_text": "Good morning",
                    "audio_base64": audio_b64,
                    "language": "en-GB",
                    "duration_ms": 1200,
                },
            )
        self.assertEqual(resp.status_code, 200)
        body = resp.json()
        self.assertEqual(body["overall_score"], 85.0)

        hist = client.get("/api/pronunciation/history", params={"level_id": "01. Beginner", "book": "sb", "page": 5})
        self.assertEqual(hist.status_code, 200)
        self.assertGreaterEqual(len(hist.json()["attempts"]), 1)


if __name__ == "__main__":
    unittest.main()
