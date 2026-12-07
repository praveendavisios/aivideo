"""Conversation language manager: which of the six launch languages Mab Cat listens and speaks in.

The child changes it by asking ("Can we speak in Malayalam?", "നമുക്ക് മലയാളത്തിൽ സംസാരിക്കാമോ?",
"हिंदी में बात करो", "தமிழில் பேசு", ...). Every session starts in English (MABCAT_DEFAULT_LANGUAGE), and by
default the language changes ONLY when the child asks: speaking Malayalam to her does not switch her (she
still understands it, see stt_language). With the policy "auto" it also changes after the child has spoken
two sentences in a row clearly in another language (most words in that language's script, three words or
more, or faster-whisper's language ID at 0.8 or more). One foreign word never changes it.

    MABCAT_LANGUAGE_SWITCH=explicit   only when the child asks (default)
    MABCAT_LANGUAGE_SWITCH=auto       explicit requests, or two clear sentences in a row
    MABCAT_LANGUAGE_AUTO_AFTER=2      clear sentences needed for "auto"
    MABCAT_LID_MIN=0.75               language ID needed to transcribe a sentence in another language

What changes with the language (all at once, see websocket.py `_switch_language`): speech-to-text routing,
the language the teacher replies in, the voice, and the lesson's explanation language. The curriculum and
the learning objectives never change.
"""
import os
import re

from .. import languages
from ..speech.language import code_switching

LAUNCH = tuple(languages.LANGUAGES)  # en, hi, ml, ta, kn, te

# The language names as children say them, in every launch language's script.
NAMES = {
    "en": ["english", "ഇംഗ്ലീഷ", "ഇംഗ്ലിഷ", "अंग्रेज़ी", "अंग्रेजी", "इंग्लिश", "ஆங்கில", "இங்கிலீஷ", "ಇಂಗ್ಲಿಷ", "ಇಂಗ್ಲೀಷ",
           "ఇంగ్లీష", "ఇంగ్లిష", "ఆంగ్ల"],
    "ml": ["malayalam", "മലയാള", "मलयालम", "மலையாள", "ಮಲಯಾಳ", "మలయాళ"],
    "hi": ["hindi", "ഹിന്ദി", "हिंदी", "हिन्दी", "இந்தி", "ஹிந்தி", "ಹಿಂದಿ", "హిందీ", "హింది"],
    "ta": ["tamil", "തമിഴ", "तमिल", "தமிழ", "ತಮಿಳ", "తమిళ"],
    "kn": ["kannada", "കന്നട", "കന്നഡ", "कन्नड़", "कन्नड", "கன்னட", "ಕನ್ನಡ", "కన్నడ"],
    "te": ["telugu", "തെലുങ്ക", "तेलुगु", "तेलगू", "தெலுங்கு", "ತೆಲುಗು", "తెలుగు"],
}
# Verbs of speaking / switching / teaching, in every launch language.
SPEAK = re.compile(
    r"\b(speak|speaking|talk|talking|switch|change|reply|respond|answer|teach|explain|continue|use)\b"
    r"|സംസാരിക്ക|പറയ|പറഞ്ഞ|പഠിപ്പിക്ക|മാറ്റ|മാറാ|വിശദീകരിക്ക"
    r"|बात|बोल|पढ़ा|पढा|समझा|बदल|सिखा"
    r"|பேசு|பேச|சொல்|மாற்று|மாத்து|கற்றுக்கொடு|விளக்கு"
    r"|ಮಾತಾಡ|ಮಾತನಾಡ|ಹೇಳ|ಬದಲಿಸ|ಕಲಿಸ|ವಿವರಿಸ"
    r"|మాట్లాడ|చెప్ప|మార్చ|నేర్పించ|వివరించ", re.I)
NEGATED = re.compile(r"\b(don'?t|do not|stop|no more)\s+(speak|speaking|talk|talking|use)\b", re.I)
# Words that may stand next to a bare language name ("Malayalam please", "हिंदी में", "మలయాళం చాలు").
FILLER = {"please", "pls", "plz", "now", "ok", "okay", "only", "language", "in", "yes", "mab", "cat", "hey", "hi",
          "മതി", "ഭാഷ", "ഇനി", "ഭാഷയിൽ", "भाषा", "में", "अब", "ही", "மொழி", "இனி", "ಭಾಷೆ", "ಈಗ", "భాష", "ఇక", "చాలు",
          "ఇప్పుడు"}
WORD = re.compile(r"[\wऀ-෿]+", re.UNICODE)


def _mentions(text):
    """Launch languages named in the text, in the order named."""
    t = (text or "").lower()
    found = []
    for code, names in NAMES.items():
        for n in names:
            pos = t.find(n) if not n.isascii() else (re.search(rf"\b{n}", t).start() if re.search(rf"\b{n}", t) else -1)
            if pos >= 0:
                found.append((pos, code))
                break
    return [c for _, c in sorted(found)]


def requested_language(text):
    """The language the child asks Mab Cat to speak in, else None.

    "Can we speak in Malayalam?", "Teach me in Hindi", "മലയാളത്തിൽ പറയൂ", "Tamil please" -> a language.
    "What is rain in Malayalam?" or "the Hindi lesson" -> None (a question about words, not a request)."""
    t = (text or "").strip()
    if not t:
        return None
    named = _mentions(t)
    if not named or NEGATED.search(t):
        return None
    target = named[-1]  # "switch from English to Malayalam" -> the last one named
    if SPEAK.search(t):
        return target
    words = WORD.findall(t.lower())
    rest = [w for w in words if not any(n in w for n in NAMES[target]) and w not in FILLER]
    return target if len(words) <= 4 and not rest else None


def evidence(text, lid=None, lid_prob=None):
    """The launch language a sentence is clearly in, or None ("Photosynthesis എന്താണ്?" is Malayalam;
    "What is മഴ?" is English; two words prove nothing)."""
    a = code_switching.analyse(text or "")
    prim = a["primary"]
    words = sum(len(s["text"].split()) for s in a["segments"])
    if lid in LAUNCH and lid_prob is not None and lid_prob >= 0.8 and (prim in (lid, "und") or words < 3):
        return lid
    if prim in LAUNCH and words >= 3 and a["languages"].get(prim, 0) >= 0.6:
        return prim
    return None


class LanguageManager:
    """One per teaching connection. `active` is the language Mab Cat listens for and speaks."""

    def __init__(self, active="en", policy=None, after=None, lid_min=None):
        self.active = languages.base(active) if languages.base(active) in LAUNCH else "en"
        self.policy = policy or os.environ.get("MABCAT_LANGUAGE_SWITCH", "explicit")
        self.after = int(after or os.environ.get("MABCAT_LANGUAGE_AUTO_AFTER", "2"))
        self.lid_min = float(lid_min or os.environ.get("MABCAT_LID_MIN", "0.75"))
        self.streak = (None, 0)  # (language, clear sentences in a row)

    def stt_language(self, lid=None, lid_prob=None):
        """The language to transcribe a sentence in: the active one, unless the audio's language ID is sure
        it is another launch language (so a request in Malayalam is understood while English is active)."""
        if lid in LAUNCH and lid != self.active and lid_prob is not None and lid_prob >= self.lid_min:
            return lid
        return self.active

    def observe(self, text, lid=None, lid_prob=None):
        """Look at what the child said. Returns {"language", "reason", "explicit"} when the language changes,
        else None."""
        asked = requested_language(text)
        if asked:
            self.streak = (None, 0)
            if asked == self.active:
                return {"language": asked, "reason": "explicit", "explicit": True, "same": True}
            self.active = asked
            return {"language": asked, "reason": "explicit", "explicit": True}
        if self.policy != "auto":
            return None
        ev = evidence(text, lid, lid_prob)
        if not ev or ev == self.active:
            self.streak = (None, 0)
            return None
        n = self.streak[1] + 1 if self.streak[0] == ev else 1
        self.streak = (ev, n)
        if n < self.after:
            return None
        self.streak = (None, 0)
        self.active = ev
        return {"language": ev, "reason": f"spoken {n} sentences in a row", "explicit": False}

    def to_state(self):
        return {"active": self.active, "streak": list(self.streak)}

    @classmethod
    def from_state(cls, data, default="en"):
        m = cls((data or {}).get("active") or default)
        s = (data or {}).get("streak") or [None, 0]
        m.streak = (s[0], int(s[1] or 0))
        return m


def describe(code):
    info = languages.LANGUAGES.get(code) or {}
    return {"language": code, "name": info.get("name", code), "native": info.get("native", code)}
