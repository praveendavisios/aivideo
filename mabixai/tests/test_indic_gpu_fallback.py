"""IndicConformer (Malayalam, Hindi, Tamil, Kannada, Telugu speech-to-text) when the GPU fails.

A failure on the GPU (out of memory, a CUDA build that does not support the card) must not lose the
child's words: the model moves to the CPU, the same audio is transcribed again, and it stays on the CPU.
torch is replaced by a small stand-in so the test runs without it.
"""
import contextlib
import sys
import types

import numpy as np
import pytest

from mabixai.backend.speech.providers import indicconformer as ic
from mabixai.backend.speech.providers.base import ProviderUnavailable


class FakeTensor:
    def __init__(self, device="cpu"):
        self.device = device

    def float(self):
        return self

    def unsqueeze(self, _):
        return self

    def to(self, device):
        return FakeTensor(device)


class FakeModel:
    """Fails on the GPU like a CUDA out-of-memory error; works on the CPU."""

    def __init__(self, fail_to_cpu=False):
        self.device = "cuda"
        self.calls = []
        self.fail_to_cpu = fail_to_cpu

    def to(self, device):
        if self.fail_to_cpu:
            raise RuntimeError("CUDA error: an illegal memory access was encountered")
        self.device = device
        return self

    def __call__(self, wav, language, decoder):
        self.calls.append((self.device, wav.device, language))
        if self.device == "cuda":
            raise RuntimeError("CUDA out of memory. Tried to allocate 1.20 GiB")
        return "നമസ്കാരം"


@pytest.fixture
def fake_torch(monkeypatch):
    torch = types.ModuleType("torch")
    torch.from_numpy = lambda a: FakeTensor()
    torch.inference_mode = contextlib.nullcontext
    torch.cuda = types.SimpleNamespace(empty_cache=lambda: None, is_available=lambda: True)
    monkeypatch.setitem(sys.modules, "torch", torch)
    monkeypatch.setattr(ic, "_gpu_failed", False)
    yield torch


def test_gpu_failure_moves_to_cpu_and_keeps_the_words(monkeypatch, fake_torch):
    model = FakeModel()
    monkeypatch.setattr(ic, "_model", model)
    monkeypatch.setattr(ic, "_device", "cuda")
    t = ic.IndicConformerProvider().transcribe(np.zeros(16000, dtype=np.float32), language="ml")
    assert t.text == "നമസ്കാരം"
    assert model.calls == [("cuda", "cuda", "ml"), ("cpu", "cpu", "ml")]  # same audio, tried again on the CPU
    assert t.details["device"] == "cpu"
    assert ic._device == "cpu" and ic._gpu_failed
    # the next utterance goes straight to the CPU
    ic.IndicConformerProvider().transcribe(np.zeros(8000, dtype=np.float32), language="ml")
    assert model.calls[-1] == ("cpu", "cpu", "ml")


def test_broken_gpu_hands_over_to_the_next_provider(monkeypatch, fake_torch):
    """If the model cannot even leave the GPU, the router gets ProviderUnavailable and uses Whisper."""
    monkeypatch.setattr(ic, "_model", FakeModel(fail_to_cpu=True))
    monkeypatch.setattr(ic, "_device", "cuda")
    with pytest.raises(ProviderUnavailable):
        ic.IndicConformerProvider().transcribe(np.zeros(16000, dtype=np.float32), language="ml")
    assert ic._model is None and ic._device == "cpu" and ic._gpu_failed


def test_cpu_errors_are_not_retried(monkeypatch, fake_torch):
    model = FakeModel()
    model.device = "cpu"
    model.__class__ = type("Broken", (FakeModel,), {"__call__": lambda self, *a: (_ for _ in ()).throw(RuntimeError("bad audio"))})
    monkeypatch.setattr(ic, "_model", model)
    monkeypatch.setattr(ic, "_device", "cpu")
    with pytest.raises(RuntimeError, match="bad audio"):
        ic.IndicConformerProvider().transcribe(np.zeros(16000, dtype=np.float32), language="ml")


# ---------------------------------------------------------------- loading only when the GPU has room
# Running the GPU out of memory crashed the NVIDIA driver on the RTX 5080 PC ("uvm encountered global
# fatal error"), so models check free memory first and load on the CPU when there is not enough.

from mabixai.backend.config import settings  # noqa: E402
from mabixai.backend.speech import gpu  # noqa: E402
from mabixai.backend.speech.providers import faster_whisper as fw  # noqa: E402


def test_room_for(monkeypatch):
    monkeypatch.setattr(gpu, "free_mb", lambda index=0: 2000)
    assert gpu.room_for("x", 1500) and not gpu.room_for("x", 4500)
    monkeypatch.setattr(gpu, "free_mb", lambda index=0: None)  # no nvidia-smi: do not block the GPU
    assert gpu.room_for("x", 4500)


def test_whisper_needs_by_model(monkeypatch):
    monkeypatch.setattr(settings, "WHISPER_GPU_MB", 0)
    assert fw.gpu_mb_needed("large-v3") == 4500
    assert fw.gpu_mb_needed("large-v3-turbo") == 3000
    assert fw.gpu_mb_needed("small") == 1500
    monkeypatch.setattr(settings, "WHISPER_GPU_MB", 6000)
    assert fw.gpu_mb_needed("small") == 6000


def test_whisper_goes_to_cpu_when_the_gpu_is_full(monkeypatch):
    ct2 = types.ModuleType("ctranslate2")
    ct2.get_cuda_device_count = lambda: 1
    monkeypatch.setitem(sys.modules, "ctranslate2", ct2)
    monkeypatch.setattr(settings, "WHISPER_DEVICE", "auto")
    monkeypatch.setattr(settings, "WHISPER_COMPUTE", "auto")
    monkeypatch.setattr(settings, "WHISPER_MODEL", "large-v3")
    monkeypatch.setattr(settings, "WHISPER_GPU_MB", 0)
    monkeypatch.setattr(gpu, "free_mb", lambda index=0: 1200)
    assert fw._device() == ("cpu", "int8")
    monkeypatch.setattr(gpu, "free_mb", lambda index=0: 9000)
    assert fw._device() == ("cuda", "float16")
    monkeypatch.setattr(settings, "WHISPER_DEVICE", "cuda")  # asked for explicitly: no check
    monkeypatch.setattr(gpu, "free_mb", lambda index=0: 100)
    assert fw._device()[0] == "cuda"


def test_indic_auto_uses_gpu_only_when_onnxruntime_can(monkeypatch, fake_torch):
    monkeypatch.setattr(settings, "INDIC_DEVICE", "auto")
    monkeypatch.setattr(settings, "INDIC_GPU_MB", 3000)
    monkeypatch.setattr(gpu, "free_mb", lambda index=0: 9000)
    ort = types.ModuleType("onnxruntime")
    ort.get_available_providers = lambda: ["AzureExecutionProvider", "CPUExecutionProvider"]  # as on the PC
    monkeypatch.setitem(sys.modules, "onnxruntime", ort)
    assert not ic._use_gpu(fake_torch)
    ort.get_available_providers = lambda: ["CUDAExecutionProvider", "CPUExecutionProvider"]
    assert ic._use_gpu(fake_torch)
    monkeypatch.setattr(gpu, "free_mb", lambda index=0: 1000)  # onnxruntime-gpu, but no room
    assert not ic._use_gpu(fake_torch)
    monkeypatch.setattr(settings, "INDIC_DEVICE", "cpu")
    monkeypatch.setattr(gpu, "free_mb", lambda index=0: 9000)
    assert not ic._use_gpu(fake_torch)
    monkeypatch.setattr(settings, "INDIC_DEVICE", "cuda")
    assert ic._use_gpu(fake_torch)


# ---------------------------------------------------------------- Whisper when the GPU fails at run time
# On the PC the model loaded on the GPU, then the first utterance failed with "Library libcublas.so.12 is
# not found or cannot be loaded" (CTranslate2 loads the CUDA 12 libraries only when it first transcribes).

class FakeWhisperModel:
    made = []

    def __init__(self, name, device, compute_type):
        self.device = device
        FakeWhisperModel.made.append(device)

    def transcribe(self, audio, **kw):
        info = types.SimpleNamespace(language="en", language_probability=0.98)

        def segments():
            if self.device == "cuda":
                raise RuntimeError("Library libcublas.so.12 is not found or cannot be loaded")
            yield types.SimpleNamespace(text=" What is seven plus five?", words=[], avg_logprob=-0.2)
        return segments(), info


@pytest.fixture
def fake_whisper(monkeypatch):
    mod = types.ModuleType("faster_whisper")
    mod.WhisperModel = FakeWhisperModel
    monkeypatch.setitem(sys.modules, "faster_whisper", mod)
    monkeypatch.setattr(fw.importlib.util, "find_spec", lambda name: object() if name == "faster_whisper" else None)
    monkeypatch.setattr(fw, "_model", None)
    monkeypatch.setattr(fw, "_gpu_failed", False)
    monkeypatch.setattr(fw, "_model_info", {})
    monkeypatch.setattr(fw, "_device", lambda: ("cpu", "int8") if fw._gpu_failed else ("cuda", "float16"))
    FakeWhisperModel.made = []
    yield


def test_whisper_moves_to_cpu_when_cuda_libraries_are_missing(fake_whisper):
    t = fw.FasterWhisperProvider().transcribe(np.zeros(16000, dtype=np.float32), language="en")
    assert t.text == "What is seven plus five?"  # the child's words are not lost
    assert t.details["device"] == "cpu" and FakeWhisperModel.made == ["cuda", "cpu"]
    fw.FasterWhisperProvider().transcribe(np.zeros(8000, dtype=np.float32), language="en")
    assert FakeWhisperModel.made == ["cuda", "cpu"]  # stays on the CPU, no reload


def test_whisper_cpu_errors_are_not_retried(fake_whisper, monkeypatch):
    monkeypatch.setattr(fw, "_device", lambda: ("cpu", "int8"))
    bad = types.SimpleNamespace(transcribe=lambda audio, **kw: (_ for _ in ()).throw(RuntimeError("bad audio")))
    monkeypatch.setattr(fw, "_model", bad)
    fw._model_info.update(device="cpu")
    with pytest.raises(RuntimeError, match="bad audio"):
        fw.FasterWhisperProvider().transcribe(np.zeros(16000, dtype=np.float32), language="en")


def test_preloading_cuda_libraries_without_the_packages_does_nothing(monkeypatch):
    monkeypatch.setattr(fw.importlib.util, "find_spec", lambda name: None)
    assert fw.preload_cuda_libs() == []
