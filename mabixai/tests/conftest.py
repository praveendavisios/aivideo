import os
import tempfile

_TMP = tempfile.mkdtemp(prefix="mabcat-test-")
os.environ.setdefault("MABCAT_DATA_DIR", os.path.join(_TMP, "mabcat"))
os.environ.setdefault("MABIX_DATA_DIR", os.path.join(_TMP, "studio"))
os.environ.setdefault("MABIX_DB_PATH", os.path.join(_TMP, "studio", "mabix.db"))
os.environ.setdefault("MABIX_LEGACY_VIDEO_DIR", os.path.join(_TMP, "videos"))
os.environ["MABIX_DISABLE_WORKER"] = "1"
os.environ["MABCAT_LLM_PROVIDER"] = "none"     # offline teaching unless a test fakes an LLM
os.environ["MABCAT_TTS_PROVIDERS"] = "espeak"
os.environ["MABCAT_VAD"] = "webrtc"
os.environ["MABCAT_EOU_MS"] = "600"
os.environ["MABCAT_STRICT_STAGES"] = "1"
os.environ.setdefault("MABCAT_SMALL_TALK", "0")  # straight to "a lesson or a worksheet?"; test_small_talk.py turns it on    # a stage move that is not allowed fails the test (teaching/stages.py)


def pytest_terminal_summary(terminalreporter):
    """Say it plainly when espeak-ng is missing: the speech tests use it for the child's voice and as the
    only TTS engine, so about 16 of them fail without it (with errors that do not name the cause)."""
    import shutil
    if not shutil.which("espeak-ng"):
        terminalreporter.write_line(
            "espeak-ng is NOT installed: the speech tests fail without it. "
            "Install it with: sudo apt install -y espeak-ng   (macOS: brew install espeak-ng)", red=True, bold=True)
