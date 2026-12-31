"""Readable-text helpers for answer keys and audio transcripts.

The English File PDFs embed several private-use-area (PUA) glyphs and stray
control characters that have no Unicode meaning outside their original font,
so a browser renders them as ``□`` boxes.  Gate 4B diagnosed *all four*
manifests (05..08) and found exactly these offenders:

    U+0007  x455   BEL control char left over from the PDF text layer
                   (e.g. 07_advanced 1A wb_answer_key: "1\\t \\x07VOCABULARY FROM")
    U+E100  x232   tick / "correct as is"
    U+E101  x144   tick / "this is the answer"
    U+E073  x10    decorative pointer before "CAN YOU ...?" headings

No U+25A1 / U+FFFD are present, but they are handled defensively anyway.

After :func:`clean_readable_text` not a single PUA glyph, box, replacement or
control character survives in any manifest.
"""

from __future__ import annotations

import re

# PUA glyphs that stand for a check mark -> rendered as a real tick.
_TICK_GLYPHS = (
    "\ue100",  # EFL tick ("correct as is")
    "\ue101",  # EFL tick ("this is the answer")
    "\uf0fc",  # Font Awesome check (square)
    "\uf00c",  # Font Awesome check (solid)
    "\uf00d",  # Font Awesome cross
    "\uf046",  # Font Awesome circle-o
    "\uf058",  # Font Awesome check-circle
    "\u2713",
    "\u2714",
)

# Any remaining private-use glyph is meaningless -> neutral bullet.
_PUA_RE = re.compile(r"[\ue000-\uf8ff]")
# Zero-width helpers: drop them entirely.
_ZWS_RE = re.compile(r"[\u200b\u200c\u200d\ufeff]")
# Box / replacement characters that would render as "□" -> a plain space.
_BOX_RE = re.compile(r"[\u25a1\u25a0\u25fb\u25fc\u2610\u2612\ufffd]")
# Stray C0/C1 control characters (BEL, VT, FF, ESC, ...) except newline.
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")
# Runs of spacing characters (tab, unicode spaces, nbsp, plain space) -> one space.
_WS_RE = re.compile(r"[\t\u2000-\u200a\u2028\u2029\u202f\u205f\u3000\xa0 ]+")


def clean_readable_text(text):
    """Return ``text`` with broken glyphs and spacing noise cleaned up.

    * PUA tick glyphs become ``✓``; any other PUA glyph becomes ``•``.
    * Box / replacement characters and stray control chars become a space.
    * Tabs, unicode/NBSP spaces and runs of 2+ spaces collapse to one space.
    * Line breaks are preserved; leading/trailing spaces on each line are
      stripped so there are no dangling spaces at line ends.
    """
    if text is None:
        return None
    s = str(text)

    s = s.replace("\r\n", "\n").replace("\r", "\n")

    for glyph in _TICK_GLYPHS:
        if glyph in s:
            s = s.replace(glyph, "\u2713")

    s = _ZWS_RE.sub("", s)
    s = _PUA_RE.sub("\u2022", s)
    s = _BOX_RE.sub(" ", s)
    s = _CTRL_RE.sub(" ", s)

    lines = s.split("\n")
    cleaned = [_WS_RE.sub(" ", line).strip() for line in lines]
    return "\n".join(cleaned)


# Hardcoded fixes for known publisher PDF/VTT layout glitches (applied first).
_SPEAKER_TEXT_FIXES = (
    # ef5e_int_pe1_2_video: Izzy's turn glued onto Carla's line in source PDF/VTT.
    (re.compile(r"(?<=\S)\s+(Izzy:)"), r"\n\1"),
)

_SPEAKER_WORDS = {
    "interviewer", "presenter", "woman", "man", "narrator", "announcer",
    "host", "hostess", "teacher", "student", "guide", "customer", "waiter",
    "waitress", "receptionist", "doctor", "passenger", "driver", "officer",
    "speaker", "voice", "shop", "assistant", "reporter", "journalist",
    "male", "female", "barista",
}
_LEGEND_PAIR_RE = re.compile(r"([A-Za-z][A-Za-z0-9]{0,9})\s*=")
_SEP_SPEAKER_RE = re.compile(
    r"^(\d{1,2}[\.\)]?(?:\t|\s+))?"
    r"([A-Za-z][A-Za-z0-9'’-]*(?:\s*(?:&|and)\s*[A-Za-z][A-Za-z0-9'’-]*|\s+[A-Za-z][A-Za-z0-9'’-]*){0,1})"
    r"(?:[\t\u2000-\u200a\u202f\u205f\u3000]+|\s{2,})(.+)$"
)
_LEGEND_ONLY_RE = re.compile(
    r"^(\d{1,2}[\.\)]?\s+)?([A-Za-z][A-Za-z0-9]{0,9})\s+(.+)$"
)
_SENTENCE_END_RE = re.compile(r"[.?!…\"”\u2019]$")


def _is_valid_speaker_token(spk, legend_speakers):
    return (
        spk in legend_speakers
        or "&" in spk
        or spk == "Js"
        or (len(spk) == 1 and "A" <= spk <= "Z" and spk not in ("G", "V", "P", "I"))
        or bool(re.fullmatch(r"[A-Z][0-9]", spk))
        or bool(re.fullmatch(r"Speaker\s+(?:\d{1,2}|[A-Z])", spk))
        or spk.lower() in _SPEAKER_WORDS
    )


def normalize_speaker_ensp(text):
    """Convert PDF speaker separators (en-space/tab/2+ spaces) to ``Speaker: text``.

    Handles optional leading exercise numbers (``1 A ...``), standalone speaker
    lines (``P\\nOur first caller...``), and guards against misclassifying the
    English pronoun ``I`` on wrapped dialogue lines.
    """
    if not text:
        return text

    s_all = str(text)
    for pat, repl in _SPEAKER_TEXT_FIXES:
        s_all = pat.sub(repl, s_all)

    legend_speakers = set()
    out = []
    pending_speaker = None
    prev_ended_sentence = True

    for raw in s_all.splitlines():
        s = raw.strip()
        if not s:
            if pending_speaker:
                out.append(pending_speaker)
                pending_speaker = None
            out.append(raw)
            prev_ended_sentence = True
            continue

        if "=" in s and re.match(r"^[A-Za-z][A-Za-z0-9]{0,9}\s*=", s):
            if pending_speaker:
                out.append(pending_speaker)
                pending_speaker = None
            for tok in _LEGEND_PAIR_RE.findall(s):
                legend_speakers.add(tok)
            out.append(raw)
            prev_ended_sentence = True
            continue

        if pending_speaker:
            out.append(f"{pending_speaker}: {s}")
            pending_speaker = None
            prev_ended_sentence = bool(_SENTENCE_END_RE.search(s))
            continue

        # Standalone speaker token on its own line (e.g. "P\nOur first caller...")
        if s in legend_speakers and ":" not in s:
            pending_speaker = s
            continue

        m = _SEP_SPEAKER_RE.match(s)
        if m:
            prefix = m.group(1) or ""
            spk, rest = m.group(2).strip(), m.group(3).lstrip()
            # Guard matching-answer lists ("1 A 2 E ...", "1 B ...", "2 D ...")
            # and lowercase stress items ("A the"). When a leading number is present
            # with a single-letter token, require an explicit legend speaker.
            if len(spk) == 1 and (
                (prefix and spk not in legend_speakers)
                or re.match(r"^\d+\s+[A-Z]\b", rest)
                or (rest and rest[0].islower() and " " not in rest)
            ):
                out.append(raw)
                prev_ended_sentence = bool(_SENTENCE_END_RE.search(s))
                continue
            if _is_valid_speaker_token(spk, legend_speakers):
                if prefix:
                    prefix = re.sub(r"\s+", " ", prefix)
                out.append(f"{prefix}{spk}: {rest}")
                prev_ended_sentence = bool(_SENTENCE_END_RE.search(rest))
                continue

        if legend_speakers:
            m2 = _LEGEND_ONLY_RE.match(s)
            if m2:
                prefix = m2.group(1) or ""
                spk, rest = m2.group(2), m2.group(3).lstrip()
                if spk in legend_speakers:
                    # Guard pronoun "I" when wrapped mid-sentence with a single space.
                    if spk == "I" and not (rest and rest[0].isupper() and prev_ended_sentence):
                        out.append(raw)
                        prev_ended_sentence = bool(_SENTENCE_END_RE.search(s))
                        continue
                    if prefix:
                        prefix = re.sub(r"\s+", " ", prefix)
                    out.append(f"{prefix}{spk}: {rest}")
                    prev_ended_sentence = bool(_SENTENCE_END_RE.search(rest))
                    continue

        out.append(raw)
        prev_ended_sentence = bool(_SENTENCE_END_RE.search(s))

    if pending_speaker:
        out.append(pending_speaker)
    return "\n".join(out)


def find_bad_chars(text):
    """Return the sorted set of offending code points left in ``text``.

    Used by the audit script to prove that a cleaned string is completely
    free of PUA / box / control characters.
    """
    bad = set()
    for ch in text or "":
        o = ord(ch)
        if 0xE000 <= o <= 0xF8FF:
            bad.add(o)
        elif o in (0x25A1, 0x25A0, 0x25FB, 0x25FC, 0x2610, 0x2612, 0xFFFD):
            bad.add(o)
        elif o < 0x20 and o != 0x0A:
            bad.add(o)
        elif 0x7F <= o <= 0x9F:
            bad.add(o)
    return sorted(bad)
