"""Text-to-speech engines behind one interface.

Each engine yields audio sentence by sentence (chunked streaming): the first sentence can play
while later ones are still being synthesised. Which engine and voice speak a language comes from
mabixai/backend/languages.py (English -> Kokoro; Hindi, Malayalam, Tamil, Kannada, Telugu -> Indic Parler-TTS).

  kokoro  Kokoro-82M (Apache-2.0 weights) via kokoro-onnx, the same runtime Pipecat's KokoroTTSService
          uses. 24 kHz, fast on CPU or GPU. Natural English and Hindi. Model files (~340 MB) download
          from GitHub on first use into MABCAT_KOKORO_DIR.
  parler  AI4Bharat Indic Parler-TTS (Apache-2.0) in its own GPU service (mabixai/tts_worker,
          MABCAT_PARLER_URL). Recorded Indian speakers: natural Hindi, Malayalam, Tamil, Kannada, Telugu.
  espeak  espeak-ng (GPL-3.0 binary, run as a separate process). Robotic; development fallback.
  gtts    Google Translate TTS: needs internet and sends text to Google. Off unless listed.
"""
import importlib.util
import io
import logging
import os
import re
import shutil
import subprocess
import threading
import time
import urllib.request

import numpy as np
import requests

from ... import languages
from ...config import settings
from ..audio import preprocessing as pp

log = logging.getLogger("mabcat.tts")
SENT_RE = re.compile(r"(?<=[.!?।॥])\s+")


def sentences(text, max_len=220):
    out = []
    for s in SENT_RE.split((text or "").strip()):
        s = s.strip()
        while len(s) > max_len:  # split very long sentences on commas/spaces
            cut = s.rfind(",", 0, max_len)
            cut = cut if cut > 40 else s.rfind(" ", 0, max_len)
            cut = cut if cut > 0 else max_len
            out.append(s[:cut + 1].strip())
            s = s[cut + 1:].strip()
        if s:
            out.append(s)
    return out


FIRST_CLAUSE_MIN = int(os.environ.get("MABCAT_TTS_FIRST_CLAUSE", "70"))  # 0: off
INDIC_SMOOTH = set(os.environ.get("MABCAT_TTS_SMOOTH_LANGS", "ml,hi,ta,kn,te").split(","))
INDIC_MAX_LEN = int(os.environ.get("MABCAT_TTS_INDIC_MAX_LEN", "160"))
SENTENCE_GAP_MS = int(os.environ.get("MABCAT_TTS_GAP_MS", "160"))  # the same short pause after every Parler sentence
CLAUSE_RE = re.compile(r"[,;:]\s+|\s+[-–]\s+|،\s*")


def first_clause(parts, min_len=None):
    """Split a long FIRST sentence at its first clause break (comma, semicolon, dash) so its audio is ready
    sooner; later sentences are synthesised while the first one plays. "Last time we learned addition, and
    today we will learn subtraction." -> ["Last time we learned addition,", "and today we will ..."]."""
    min_len = FIRST_CLAUSE_MIN if min_len is None else min_len
    if not parts or not min_len or len(parts[0]) < min_len:
        return list(parts)
    first = parts[0]
    for m in CLAUSE_RE.finditer(first):
        if 18 <= m.start() <= len(first) - 18:
            return [first[:m.end()].strip(), first[m.end():].strip()] + list(parts[1:])
    return list(parts)


class TTSUnavailable(RuntimeError):
    pass


class TTSEngine:
    name = "base"
    languages = set()

    def status(self):
        raise NotImplementedError

    def supports(self, lang):
        return lang in self.languages

    def synth_sentence(self, text, lang, voice=None, speed=1.0):
        """Return (float32 mono samples, sample_rate). speed: 1.0 normal, lower is slower (where supported)."""
        raise NotImplementedError

    def stream(self, text, lang="en", voice=None):
        for s in sentences(text):
            yield self.synth_sentence(s, lang, voice)


class KokoroEngine(TTSEngine):
    name = "kokoro"
    languages = set(languages.LANGUAGES)  # ml/ta/kn only approximately (Hindi voice): languages.APPROXIMATE
    FILES = ("kokoro-v1.0.onnx", "voices-v1.0.bin")
    URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"

    def __init__(self):
        self.kokoro = None
        self.lock = threading.Lock()

    def _paths(self):
        return [os.path.join(settings.KOKORO_DIR, f) for f in self.FILES]

    def status(self):
        if importlib.util.find_spec("kokoro_onnx") is None:
            return False, "kokoro-onnx not installed (pip install kokoro-onnx)"
        missing = [p for p in self._paths() if not os.path.exists(p)]
        if missing and not settings.KOKORO_DOWNLOAD:
            return False, f"Kokoro model files missing in {settings.KOKORO_DIR}"
        return True, "Kokoro-82M via kokoro-onnx, 24 kHz" + (" (model downloads on first use)" if missing else "")

    def _model(self):
        with self.lock:
            if self.kokoro is None:
                os.makedirs(settings.KOKORO_DIR, exist_ok=True)
                for path in self._paths():
                    if not os.path.exists(path):
                        if not settings.KOKORO_DOWNLOAD:
                            raise TTSUnavailable(f"missing {path}")
                        log.info("downloading %s", os.path.basename(path))
                        urllib.request.urlretrieve(self.URL + os.path.basename(path), path + ".part")
                        os.replace(path + ".part", path)
                from kokoro_onnx import Kokoro
                self.kokoro = Kokoro(*self._paths())
            return self.kokoro

    def synth_sentence(self, text, lang, voice=None, speed=1.0):
        k = self._model()
        v = voice or languages.voice(lang, "kokoro") or settings.KOKORO_VOICE
        audio, sr = k.create(text, voice=v, lang=languages.kokoro_lang(lang), speed=settings.KOKORO_SPEED * speed)
        return np.asarray(audio, dtype=np.float32), sr


class ParlerEngine(TTSEngine):
    """Client for the Indic Parler-TTS service (mabixai/tts_worker/parler_server.py)."""
    name = "parler"

    def __init__(self):
        self.languages = set(languages.LANGUAGES)
        self._status = (False, "not checked")
        self._checked = 0.0

    @staticmethod
    def _headers():
        return {"X-Token": settings.PARLER_TOKEN} if settings.PARLER_TOKEN else {}

    def status(self):
        # cached: this is asked before every sentence
        if time.time() - self._checked < (15 if self._status[0] else 5):
            return self._status
        self._checked = time.time()
        try:
            r = requests.get(settings.PARLER_URL.rstrip("/") + "/health", timeout=1.5, headers=self._headers())
            h = r.json() if r.ok else {}
            if h.get("ok"):
                self.languages = set(h.get("languages") or languages.LANGUAGES)
                self._status = (True, f"Indic Parler-TTS at {settings.PARLER_URL} on {h.get('device', '?')}")
            else:
                self._status = (False, f"Indic Parler-TTS service not ready ({h.get('error') or r.status_code})")
        except (requests.RequestException, ValueError):
            self._status = (False, f"Indic Parler-TTS service not running at {settings.PARLER_URL}")
        return self._status

    def synth_sentence(self, text, lang, voice=None, speed=1.0):  # speed: not offered by this service
        b = languages.base(lang) or "en"
        try:
            r = requests.post(settings.PARLER_URL.rstrip("/") + "/tts", timeout=settings.PARLER_TIMEOUT, headers=self._headers(),
                              json={"text": text, "language": b, "speaker": voice or languages.voice(b, "parler")})
        except requests.RequestException as exc:
            self._checked = 0.0  # re-check before the next sentence
            raise TTSUnavailable(f"Indic Parler-TTS service: {exc}") from exc
        if r.status_code != 200:
            raise TTSUnavailable(f"Indic Parler-TTS service answered {r.status_code}: {r.text[:200]}")
        return pp.decode_wav(r.content)


class EspeakEngine(TTSEngine):
    name = "espeak"
    languages = {"en", "ml", "hi", "ta", "kn", "te", "bn", "gu", "mr", "pa", "ur", "es", "fr", "de"}
    VOICE = {"en": "en-us"}

    def status(self):
        exe = shutil.which("espeak-ng")
        return (True, "espeak-ng (robotic voice — development fallback)") if exe else (False, "espeak-ng not installed")

    def synth_sentence(self, text, lang, voice=None, speed=1.0):
        exe = shutil.which("espeak-ng")
        if not exe:
            raise TTSUnavailable("espeak-ng not installed")
        p = subprocess.run([exe, "-v", self.VOICE.get(lang, lang), "-s", str(int(150 * speed)), "--stdout", text],
                           capture_output=True, timeout=30)
        if p.returncode != 0:
            raise TTSUnavailable(p.stderr.decode(errors="ignore")[:200])
        return pp.decode_wav(p.stdout)


class GTTSEngine(TTSEngine):
    name = "gtts"
    languages = {"en", "ml", "hi", "ta", "kn", "te", "bn", "gu", "mr", "ur", "es", "fr", "de"}

    def status(self):
        if importlib.util.find_spec("gtts") is None:
            return False, "gtts not installed"
        return True, "Google TTS (internet; audio processed by Google)"

    def synth_sentence(self, text, lang, voice=None, speed=1.0):  # gTTS: one speed
        from gtts import gTTS
        buf = io.BytesIO()
        gTTS(text, lang=lang).write_to_fp(buf)
        return pp.decode_any(buf.getvalue())


ENGINES = {"kokoro": KokoroEngine, "parler": ParlerEngine, "espeak": EspeakEngine, "gtts": GTTSEngine}
_instances = {}


def engine(name):
    if name not in _instances:
        _instances[name] = ENGINES[name]()
    return _instances[name]


def register(instance):
    """Add or replace an engine instance (tests and custom engines)."""
    ENGINES.setdefault(instance.name, type(instance))
    _instances[instance.name] = instance


def status():
    out = {}
    for n in ENGINES:
        ok, detail = engine(n).status()
        out[n] = {"available": ok, "detail": detail, "enabled": n in settings.TTS_PROVIDERS,
                  "languages": sorted(engine(n).languages)}
    return out


def choose(lang, prefer=None, exclude=()):
    """First enabled + available engine for the language, in the language's own order
    (languages.py), then any other enabled engine. Returns the engine or raises TTSUnavailable."""
    base = languages.base(lang) or "en"
    order = ([prefer] if prefer else []) + languages.tts_order(base) + list(settings.TTS_PROVIDERS)
    seen = set(exclude)
    for n in order:
        if n in seen or n not in ENGINES or (n not in settings.TTS_PROVIDERS and n != prefer):
            continue
        seen.add(n)
        e = engine(n)
        ok, _ = e.status()
        if ok and e.supports(base):
            return e
    raise TTSUnavailable(f"No TTS engine available for language {base!r} (enabled: {settings.TTS_PROVIDERS})")


def sentence_language(sentence, fallback="en"):
    """The language a sentence is written in (by script), else the session language."""
    from ..language import code_switching
    sl = code_switching.analyse(sentence)["primary"]
    return (languages.base(fallback) or "en") if sl == "und" else sl


def synth(sentence, lang, prefer=None, out_rate=16000, speed=1.0):
    """One sentence -> {pcm: s16le bytes at out_rate, sample_rate, engine, voice, text, language, approximate}.
    If the chosen engine fails (e.g. the Parler service stopped), the next one speaks this sentence."""
    b = languages.base(lang) or "en"
    failed = []
    while True:
        e = choose(b, prefer if prefer not in failed else None, exclude=failed)  # raises when none is left
        v = languages.voice(b, e.name)
        try:
            x, sr = e.synth_sentence(sentence, b, v, speed=speed) if speed != 1.0 else e.synth_sentence(sentence, b, v)
            break
        except (TTSUnavailable, pp.AudioError, OSError) as exc:
            log.warning("TTS engine %s failed for %s (%s); trying the next one", e.name, b, exc)
            failed.append(e.name)
    if out_rate and sr != out_rate:
        x = pp.resample(x, sr, out_rate)
        sr = out_rate
    if e.name == "parler" and SENTENCE_GAP_MS > 0:  # the service trims its silences: one even pause per sentence
        x = np.concatenate([np.asarray(x, dtype=np.float32), np.zeros(int(sr * SENTENCE_GAP_MS / 1000), np.float32)])
    return {"pcm": pp.float_to_pcm16(x), "sample_rate": sr, "engine": e.name, "voice": v, "text": sentence,
            "language": b, "approximate": (e.name, b) in languages.APPROXIMATE}


def synthesize_stream(text, lang="en", prefer=None, out_rate=16000, speed=1.0):
    """Yield dicts {pcm: bytes (s16le @ out_rate), sample_rate, engine, voice, text, language} per sentence.
    speed: slower for a child who needs it (accessibility); Kokoro and espeak follow it, the Indic service not yet."""
    indic = languages.base(lang) in INDIC_SMOOTH
    # Indic voices (Parler): whole sentences, shorter pieces only when very long, and no early clause split. A
    # sentence cut at a comma loses its tune and sounds choppy; Parler also speaks short inputs more steadily.
    parts = sentences(text, max_len=INDIC_MAX_LEN) if indic else first_clause(sentences(text))
    for s in parts:
        yield synth(s, sentence_language(s, lang), prefer, out_rate, speed)
