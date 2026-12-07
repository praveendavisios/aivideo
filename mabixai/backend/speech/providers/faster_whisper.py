"""faster-whisper (CTranslate2 Whisper) — local GPU with CPU fallback.

Configuration: MABCAT_WHISPER_MODEL (tiny…large-v3, large-v3-turbo, or a local path),
MABCAT_WHISPER_DEVICE (auto|cuda|cpu), MABCAT_WHISPER_COMPUTE (auto|float16|int8_float16|int8).
With auto it goes on the GPU only when enough memory is free (MABCAT_WHISPER_GPU_MB, by default from the
model size): running the GPU out of memory can crash the NVIDIA driver (see speech/gpu.py).
Confidence: Whisper's avg_logprob is not a calibrated probability, so
`confidence` is reported as None; raw values are in `details`.
"""
import importlib.util
import logging
import threading

from ...config import settings
from .. import gpu
from .base import ProviderUnavailable, STTProvider, Transcript

log = logging.getLogger("mabcat.stt.whisper")
_model = None
_model_info = {}
_lock = threading.Lock()
_gpu_failed = False  # the GPU failed while transcribing: stay on the CPU until the server restarts


def is_loaded():
    return _model is not None


# GPU memory to load each model in float16 and transcribe, with some room (MB)
GPU_MB = {"tiny": 1000, "base": 1000, "small": 1500, "medium": 3000, "large": 4500, "turbo": 3000}


def gpu_mb_needed(model=None):
    if settings.WHISPER_GPU_MB > 0:
        return settings.WHISPER_GPU_MB
    name = (model or settings.WHISPER_MODEL).lower()
    for key in ("turbo", "large", "medium", "small", "base", "tiny"):  # "large-v3-turbo" is a turbo
        if key in name:
            return GPU_MB[key]
    return GPU_MB["large"]


def _device():
    dev, compute = settings.WHISPER_DEVICE, settings.WHISPER_COMPUTE
    if _gpu_failed:
        return "cpu", "int8"
    if dev == "auto":
        try:
            import ctranslate2
            dev = "cuda" if ctranslate2.get_cuda_device_count() > 0 else "cpu"
        except Exception:
            dev = "cpu"
        if dev == "cuda" and not gpu.room_for(f"Whisper {settings.WHISPER_MODEL}", gpu_mb_needed()):
            dev = "cpu"
    if compute == "auto":
        compute = "float16" if dev == "cuda" else "int8"
    return dev, compute


def preload_cuda_libs():
    """Load the CUDA 12 cuBLAS and cuDNN 9 libraries from NVIDIA's pip packages (nvidia-cublas-cu12,
    nvidia-cudnn-cu12), so CTranslate2 finds them without LD_LIBRARY_PATH. Returns the names loaded.
    Does nothing when the packages are not installed (system CUDA libraries are then used, if any)."""
    import ctypes
    import glob
    import os
    files = []
    for pkg in ("nvidia.cublas.lib", "nvidia.cudnn.lib"):
        try:
            spec = importlib.util.find_spec(pkg)
        except (ImportError, ValueError):
            spec = None
        for folder in (spec.submodule_search_locations if spec and spec.submodule_search_locations else []):
            files += sorted(glob.glob(os.path.join(folder, "lib*.so.*[0-9]")))
    loaded, pending = [], files
    for _ in range(4):  # the cuDNN parts need each other: load in passes until nothing more loads
        failed = []
        for f in pending:
            try:
                ctypes.CDLL(f, mode=ctypes.RTLD_GLOBAL)
                loaded.append(os.path.basename(f))
            except OSError:
                failed.append(f)
        if not failed or len(failed) == len(pending):
            break
        pending = failed
    if loaded:
        log.info("CUDA libraries from pip loaded: %s", ", ".join(loaded))
    return loaded


def get_model():
    global _model
    with _lock:
        if _model is None:
            if importlib.util.find_spec("faster_whisper") is None:
                raise ProviderUnavailable("faster-whisper is not installed (pip install faster-whisper)")
            from faster_whisper import WhisperModel
            dev, compute = _device()
            if dev == "cuda":
                preload_cuda_libs()
            try:
                _model = WhisperModel(settings.WHISPER_MODEL, device=dev, compute_type=compute)
            except Exception as exc:
                if dev == "cuda":  # e.g. CUDA libs missing / unsupported GPU → CPU fallback
                    log.warning("Whisper on CUDA failed (%s) — falling back to CPU int8", exc)
                    dev, compute = "cpu", "int8"
                    try:
                        _model = WhisperModel(settings.WHISPER_MODEL, device=dev, compute_type=compute)
                    except Exception as exc2:
                        raise ProviderUnavailable(f"Whisper model could not be loaded: {exc2}") from exc2
                else:
                    raise ProviderUnavailable(f"Whisper model could not be loaded: {exc}") from exc
            _model_info.update(device=dev, compute=compute, model=settings.WHISPER_MODEL)
            log.info("faster-whisper loaded: %s", _model_info)
    return _model


def _move_to_cpu(exc):
    """The GPU failed at run time, e.g. "libcublas.so.12 is not found" (the CUDA 12 libraries are loaded
    only when the first audio is transcribed, not when the model loads). Reload on the CPU."""
    global _model, _gpu_failed
    with _lock:
        if _gpu_failed:
            return True  # another utterance already moved it: retry on the CPU
        if _model_info.get("device") != "cuda":
            return False
        log.warning("Whisper on the GPU failed (%s): moving to the CPU (int8). To use the GPU, install the "
                    "CUDA 12 libraries (docs/mabcat/DEPLOYMENT.md, 'Whisper on the GPU')", exc)
        _gpu_failed, _model = True, None
        _model_info.clear()
    return True


def _with_cpu_fallback(fn):
    try:
        return fn(get_model())
    except RuntimeError as exc:
        if not _move_to_cpu(exc):
            raise
        return fn(get_model())


def detect_language(audio, sample_rate=16000):
    return _with_cpu_fallback(lambda m: _detect(m, audio))


def _detect(m, audio):
    if hasattr(m, "detect_language"):
        lang, prob, _ = m.detect_language(audio)
        return lang, prob
    _, info = m.transcribe(audio, beam_size=1, without_timestamps=True)
    return info.language, info.language_probability


class FasterWhisperProvider(STTProvider):
    name = "faster-whisper"
    languages = None  # 99 languages incl. en, ml, hi, ta, kn, te, bn, gu, mr, pa, ur
    word_timestamps = True

    def status(self):
        if importlib.util.find_spec("faster_whisper") is None:
            return False, "faster-whisper not installed"
        if is_loaded():
            return True, f"{_model_info.get('model')} on {_model_info.get('device')} ({_model_info.get('compute')})"
        return True, f"{settings.WHISPER_MODEL} (loads on first use)"

    def load(self):
        get_model()

    def transcribe(self, audio, language=None, sample_rate=16000):
        lang = None if language in (None, "auto") else language

        def run(model):
            segments, info = model.transcribe(audio, language=lang, task="transcribe", beam_size=5,
                                              word_timestamps=True, vad_filter=False,
                                              condition_on_previous_text=False)
            segs = list(segments)  # the GPU does its work here, so a missing CUDA library fails here
            return segs, info
        (segs, info), latency = self._timed(lambda: _with_cpu_fallback(run))
        words = [{"word": w.word.strip(), "start": round(w.start, 2), "end": round(w.end, 2)}
                 for s in segs for w in (s.words or [])]
        return Transcript(text=" ".join(s.text.strip() for s in segs).strip(), language=info.language,
                          provider=self.name, model=_model_info.get("model", settings.WHISPER_MODEL),
                          confidence=None, duration=round(len(audio) / sample_rate, 2), latency=round(latency, 3),
                          words=words, details={"language_probability": round(info.language_probability, 3),
                                                "avg_logprob": [round(s.avg_logprob, 3) for s in segs],
                                                "device": _model_info.get("device")})
