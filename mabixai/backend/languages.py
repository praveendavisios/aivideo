"""Mab Cat's launch languages (English, Malayalam, Hindi, Tamil, Kannada, Telugu): one table for names,
speech-to-text and voices.

Every part of the system asks this module about a language instead of keeping its own list:
the STT router default, the TTS engine order and voice, the consoles' language pickers
(GET /api/v1/tts/languages) and the teacher's language instruction.

Voices (all free, run locally):
  kokoro   Kokoro-82M (Apache-2.0) through kokoro-onnx, the engine Pipecat uses. Natural English.
           It has Hindi voices but none for Malayalam, Tamil, Kannada or Telugu; for those it is only a
           last-resort fallback (it reads the sounds with its Hindi voice).
  parler   AI4Bharat Indic Parler-TTS (Apache-2.0), trained on recorded Indian speakers.
           Runs as a separate GPU service (mabixai/tts_worker) because it needs its own
           `transformers` version. Natural Hindi, Malayalam, Tamil, Kannada and Telugu.
  espeak   espeak-ng: robotic, development fallback only.

Change a voice without code: MABCAT_VOICES="ml=parler:Harish,en=kokoro:am_michael,hi=parler:Rohit"
"""
import os

LANGUAGES = {
    "en": {
        "name": "English", "native": "English",
        "stt": "faster-whisper",
        "tts": ["kokoro", "parler", "espeak"],
        "voices": {"kokoro": "af_heart", "parler": "Mary"},
        "kokoro_lang": "en-us",
    },
    "hi": {
        "name": "Hindi", "native": "हिन्दी",
        "stt": "indicconformer",
        "tts": ["parler", "kokoro", "espeak"],
        "voices": {"parler": "Divya", "kokoro": "hf_alpha"},
        "kokoro_lang": "hi",
    },
    "ml": {
        "name": "Malayalam", "native": "മലയാളം",
        "stt": "indicconformer",
        "tts": ["parler", "kokoro", "espeak"],
        "voices": {"parler": "Anjali", "kokoro": "hf_alpha"},
        "kokoro_lang": "ml",
    },
    "ta": {
        "name": "Tamil", "native": "தமிழ்",
        "stt": "indicconformer",
        "tts": ["parler", "kokoro", "espeak"],
        "voices": {"parler": "Jaya", "kokoro": "hf_alpha"},
        "kokoro_lang": "ta",
    },
    "kn": {
        "name": "Kannada", "native": "ಕನ್ನಡ",
        "stt": "indicconformer",
        "tts": ["parler", "kokoro", "espeak"],
        "voices": {"parler": "Anu", "kokoro": "hf_alpha"},
        "kokoro_lang": "kn",
    },
    "te": {
        "name": "Telugu", "native": "తెలుగు",
        "stt": "indicconformer",
        "tts": ["parler", "kokoro", "espeak"],
        "voices": {"parler": "Lalitha", "kokoro": "hf_alpha"},
        "kokoro_lang": "te",
    },
}
DEFAULT = "en"

# Engines that only approximate a language (a borrowed voice): used when nothing better is running.
APPROXIMATE = {("kokoro", "ml"), ("kokoro", "ta"), ("kokoro", "kn"), ("kokoro", "te")}


def _overrides():
    out = {}
    for part in os.environ.get("MABCAT_VOICES", "").split(","):
        if "=" in part and ":" in part:
            lang, spec = part.split("=", 1)
            engine, voice = spec.split(":", 1)
            out[(lang.strip(), engine.strip())] = voice.strip()
    return out


def base(code):
    """"ml-en" / "ml_IN" / "ML" -> "ml"; None/"auto" -> None."""
    if not code or code == "auto":
        return None
    return code.lower().replace("_", "-").split("-")[0]


def get(code):
    """The entry for a language code (any form), or None if it is not a launch language."""
    return LANGUAGES.get(base(code) or "")


def codes():
    return list(LANGUAGES)


def name(code):
    entry = get(code)
    return entry["name"] if entry else (code or "unknown")


def tts_order(code):
    """Engine names to try for this language, best first."""
    entry = get(code) or LANGUAGES[DEFAULT]
    return list(entry["tts"])


def voice(code, engine):
    """The voice/speaker an engine uses for this language (None: the engine's default)."""
    b = base(code) or DEFAULT
    ov = _overrides().get((b, engine))
    if ov:
        return ov
    entry = LANGUAGES.get(b)
    return entry["voices"].get(engine) if entry else None


def kokoro_lang(code):
    entry = get(code)
    return entry["kokoro_lang"] if entry else "en-us"


def public_list(tts_status=None):
    """For the consoles: each language with the engine that will actually speak it right now."""
    out = []
    for code, entry in LANGUAGES.items():
        speaks_with = None
        if tts_status is not None:
            for eng in entry["tts"]:
                st = tts_status.get(eng) or {}
                if st.get("enabled") and st.get("available"):
                    speaks_with = eng
                    break
        out.append({"code": code, "name": entry["name"], "native": entry["native"], "stt": entry["stt"],
                    "tts": entry["tts"], "voice": voice(code, speaks_with) if speaks_with else None,
                    "speaks_with": speaks_with,
                    "approximate": bool(speaks_with) and (speaks_with, code) in APPROXIMATE})
    return out
