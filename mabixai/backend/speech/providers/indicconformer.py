"""AI4Bharat IndicConformer (600M multilingual) via Hugging Face transformers.

Model: ai4bharat/indic-conformer-600m-multilingual (MABCAT_INDIC_MODEL), loaded with
trust_remote_code=True. Decoders: "ctc" (faster) or "rnnt" (usually more accurate),
MABCAT_INDIC_DECODER. Device: MABCAT_INDIC_DEVICE (auto | cuda | cpu). Its encoder and decoders are ONNX
models run by onnxruntime, which uses the GPU only when onnxruntime-gpu is installed; so auto puts it on
the GPU only then, and only when MABCAT_INDIC_GPU_MB are free. Otherwise the GPU copy would only take
memory from the other models (running the GPU out of memory can crash the NVIDIA driver). If it fails on the GPU
(out of memory, or a CUDA build that does not support the card), it moves to the CPU and the
same audio is transcribed again there, so one GPU problem does not lose the child's words.

Important properties (from the model card — verify against your benchmark):
  * Covers the 22 scheduled Indian languages; English is NOT one of them.
  * It needs the language code — it does not auto-detect — so the router only
    picks it when a language is known (session setting, audio LID or profile).
  * Output is in the native script; English words inside Malayalam speech
    come out transliterated in Malayalam script.
  * Licence: MIT on the model card at the time of writing; check before shipping.
No confidence score is exposed, so confidence is None.
"""
import importlib.util
import logging
import threading

from ...config import settings
from .. import gpu
from .base import ProviderUnavailable, STTProvider, Transcript

log = logging.getLogger("mabcat.stt.indic")
LANGS = {"as", "bn", "brx", "doi", "gu", "hi", "kn", "kok", "ks", "mai", "ml", "mni", "mr", "ne", "or", "pa", "sa",
         "sat", "sd", "ta", "te", "ur"}
_model = None
_device = "cpu"
_gpu_failed = False  # after a GPU failure it stays on the CPU until the server restarts
_lock = threading.Lock()


def _get():
    global _model, _device
    with _lock:
        if _model is None:
            for mod in ("torch", "transformers"):
                if importlib.util.find_spec(mod) is None:
                    raise ProviderUnavailable(f"IndicConformer needs {mod} (pip install torch transformers torchaudio)")
            import torch
            from transformers import AutoModel
            try:
                _model = AutoModel.from_pretrained(settings.INDIC_MODEL, trust_remote_code=True)
            except Exception as exc:
                raise ProviderUnavailable(f"IndicConformer model could not be loaded ({settings.INDIC_MODEL}): {exc}") from exc
            if not _gpu_failed and _use_gpu(torch):
                try:
                    _model = _model.to("cuda")
                    _device = "cuda"
                except Exception as exc:  # remote-code models may not support .to()
                    log.warning("IndicConformer stays on CPU: %s", exc)
            log.info("IndicConformer loaded on %s", _device)
    return _model


def _onnx_has_cuda():
    try:
        import onnxruntime
        return "CUDAExecutionProvider" in onnxruntime.get_available_providers()
    except Exception:
        return False


def _use_gpu(torch):
    """cuda: when asked. auto: when onnxruntime can use the GPU and there is room. cpu: never."""
    if settings.INDIC_DEVICE == "cpu" or not torch.cuda.is_available():
        return False
    if settings.INDIC_DEVICE == "cuda":
        return True
    if not _onnx_has_cuda():
        log.info("IndicConformer stays on the CPU: onnxruntime has no CUDA provider (pip install onnxruntime-gpu "
                 "and set MABCAT_INDIC_DEVICE=cuda to run it on the GPU)")
        return False
    return gpu.room_for("IndicConformer", settings.INDIC_GPU_MB)


def _move_to_cpu(reason):
    """After a GPU failure: carry on on the CPU (slower, but the child is still heard)."""
    global _model, _device, _gpu_failed
    import torch
    with _lock:
        if _device != "cuda":
            return
        _gpu_failed = True
        log.error("IndicConformer failed on the GPU (%s): moving it to the CPU. "
                  "Set MABCAT_INDIC_DEVICE=cpu to start it there.", reason)
        try:
            _model = _model.to("cpu")
        except Exception as exc:  # the CUDA context may be broken: unload, the router falls back to Whisper
            _model = None
            raise ProviderUnavailable(f"IndicConformer could not leave the GPU: {exc}") from exc
        finally:
            _device = "cpu"
            try:
                torch.cuda.empty_cache()
            except Exception:
                pass


class IndicConformerProvider(STTProvider):
    name = "indicconformer"
    languages = LANGS
    needs_language = True

    def status(self):
        missing = [m for m in ("torch", "transformers") if importlib.util.find_spec(m) is None]
        if missing:
            return False, f"needs {', '.join(missing)}"
        return True, f"{settings.INDIC_MODEL} [{settings.INDIC_DECODER}]" + (" (loaded)" if _model is not None else " (loads on first use)")

    def load(self):
        _get()

    def transcribe(self, audio, language=None, sample_rate=16000):
        if language not in LANGS:
            raise ProviderUnavailable(f"IndicConformer needs one of its languages, got {language!r}")
        import torch
        cpu_wav = torch.from_numpy(audio).float().unsqueeze(0)

        def run():
            model = _get()
            wav = cpu_wav.to("cuda") if _device == "cuda" else cpu_wav
            with torch.inference_mode():
                return model(wav, language, settings.INDIC_DECODER)
        try:
            text, latency = self._timed(run)
        except RuntimeError as exc:  # torch.OutOfMemoryError and CUDA errors are RuntimeErrors
            if _device != "cuda":
                raise
            _move_to_cpu(f"{type(exc).__name__}: {exc}")
            text, latency = self._timed(run)
        if isinstance(text, (list, tuple)):
            text = text[0] if text else ""
        return Transcript(text=str(text).strip(), language=language, provider=self.name, model=settings.INDIC_MODEL,
                          confidence=None, duration=round(len(audio) / sample_rate, 2), latency=round(latency, 3),
                          details={"decoder": settings.INDIC_DECODER, "device": _device})
