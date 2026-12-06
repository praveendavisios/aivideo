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
