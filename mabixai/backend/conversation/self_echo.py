"""Recognise Mab Cat's own voice coming back as a "student" transcript.

The robot stops sending the microphone while she talks, but a false barge-in (her own echo taken for
the child) stops her and sends the last second of microphone audio: her own words. Without this check
the server transcribed them and answered herself. Whatever the robot sends, a transcript that is
mostly what she has just said, in the same order, is dropped.

A child who answers using her words is not dropped: "seven plus five is twelve" after "What is seven
plus five?" has a new word ("twelve"), and one or two words ("cat", "yes") are never checked.
"""
import time
import unicodedata
from collections import deque
from difflib import SequenceMatcher

MIN_WORDS = 3        # shorter transcripts are always the child's
COVERAGE = 0.85      # share of the transcript's words she said
IN_ORDER = 0.75      # share of the transcript's words found in the same order as she said them
AFTER_S = 4.0        # how long after she (probably) finished an echo can still arrive
SECONDS_PER_WORD = 0.5


def words(text):
    """Lower-case words without punctuation; works for every script (Malayalam vowel signs stay in the word)."""
    cleaned = "".join(" " if unicodedata.category(ch).startswith(("P", "S")) else ch for ch in (text or "").casefold())
    return cleaned.split()


class SelfEcho:
    def __init__(self, keep=8):
        self.said = deque(maxlen=keep)  # (until, words)

    def spoke(self, text, now=None):
        w = words(text)
        if w:
            now = time.time() if now is None else now
            self.said.append((now + len(w) * SECONDS_PER_WORD + AFTER_S, w))

    def is_echo(self, transcript, now=None):
        heard = words(transcript)
        if len(heard) < MIN_WORDS:
            return False
        now = time.time() if now is None else now
        recent = [w for until, w in self.said if until >= now]
        if not recent:
            return False
        mine = [x for w in recent for x in w]
        vocab = set(mine)
        coverage = sum(x in vocab for x in heard) / len(heard)
        if coverage < COVERAGE:
            return False
        # in the same order, allowing a few words heard differently ("1" heard as "one")
        blocks = SequenceMatcher(None, heard, mine, autojunk=False).get_matching_blocks()
        return sum(b.size for b in blocks) / len(heard) >= IN_ORDER
