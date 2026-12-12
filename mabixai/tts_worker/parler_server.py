"""Indic Parler-TTS voice service for Mab Cat: natural Hindi, Malayalam, Tamil, Kannada, Telugu (and English).

Runs on the GPU PC in its OWN virtualenv, because parler-tts needs transformers==4.46.1 while the
main server (IndicConformer) and the video studio use newer versions. The main server calls it over
HTTP (MABCAT_PARLER_URL, default http://127.0.0.1:8010). It imports nothing from the main server.

  uv venv --seed --python 3.12 ~/venvs/indic-tts && . ~/venvs/indic-tts/bin/activate   # 3.12/3.13, not 3.14
  pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128   # as a pair; RTX 50xx needs CUDA 12.8
  pip install -r requirements-indic-tts.txt
  hf auth login            # the model is gated: first accept its terms on huggingface.co/ai4bharat/indic-parler-tts
  uvicorn mabixai.tts_worker.parler_server:app --host 127.0.0.1 --port 8010

  GET  /health                                         {"ok", "device", "model", "languages", "speakers"}
  POST /tts {"text", "language", "speaker"?, "style"?}  -> audio/wav, mono 16-bit (44.1 kHz)

Model: ai4bharat/indic-parler-tts (Apache-2.0), ~0.9 B parameters, about 2 GB of GPU memory in bfloat16.
Keep it on 127.0.0.1; if it must listen on the network set PARLER_TOKEN and MABCAT_PARLER_TOKEN.
It loads onto the GPU only when PARLER_GPU_MB (default 3500) are free: running the GPU out of memory
can crash the NVIDIA driver. Start it before the main server, which then fits its models around it.
"""
import io
import logging
import os
import threading
import time
import wave
from collections import OrderedDict
from contextlib import asynccontextmanager

import numpy as np
from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

log = logging.getLogger("mabcat.parler")
if not logging.getLogger().handlers:  # uvicorn only sets up its own loggers: show "ready" and errors
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
MODEL_ID = os.environ.get("PARLER_MODEL", "ai4bharat/indic-parler-tts")
TOKEN = os.environ.get("PARLER_TOKEN", "")
# Named speakers from the model card (recorded voices). The first one is the default.
SPEAKERS = {
    "en": ["Mary", "Thoma", "Swapna", "Dinesh"],
    "hi": ["Divya", "Rohit", "Aman", "Rani"],
    "ml": ["Anjali", "Anju", "Harish"],
    "ta": ["Jaya", "Kavitha"],
    "kn": ["Anu", "Suresh", "Chetan", "Vidya"],
    "te": ["Lalitha", "Prakash", "Kiran"],
}
STYLE = os.environ.get("PARLER_STYLE", (
    "{speaker} speaks in a warm, friendly and expressive voice at a moderate pace, like a kind teacher "
    "talking to a young child. The recording is very clear and close up, with no background noise."))
GPU_MB = int(os.environ.get("PARLER_GPU_MB", "3500"))   # free GPU memory needed to load and speak
# Smooth, steady speech: the same seed and a lower temperature for every sentence, so the voice does not change
# from one sentence to the next; a length limit so the model cannot ramble on (or fill the GPU) on a bad sample.
SEED = int(os.environ.get("PARLER_SEED", "42"))
TEMPERATURE = float(os.environ.get("PARLER_TEMPERATURE", "0.7"))
CHARS_PER_S = float(os.environ.get("PARLER_CHARS_PER_S", "9"))   # slowest expected speech, for the length limit
CACHE_SIZE = int(os.environ.get("PARLER_CACHE", "256"))  # repeated phrases ("Correct!") are served from memory

state = {"model": None, "error": None, "device": None}
gpu_lock = threading.Lock()
cache = OrderedDict()


def gpu_free_mb():
    """Free memory of GPU 0 from nvidia-smi (opens no CUDA context), or None."""
    import shutil
    import subprocess
    if not shutil.which("nvidia-smi"):
        return None
    try:
        out = subprocess.run(["nvidia-smi", "--id=0", "--query-gpu=memory.free", "--format=csv,noheader,nounits"],
                             capture_output=True, text=True, timeout=5).stdout
        return int(float(out.split()[0]))
    except Exception:
        return None


def load():
    try:
        import torch
        from parler_tts import ParlerTTSForConditionalGeneration
        from transformers import AutoTokenizer
        device = os.environ.get("PARLER_DEVICE") or ("cuda:0" if torch.cuda.is_available() else "cpu")
        free = gpu_free_mb() if device.startswith("cuda") and not os.environ.get("PARLER_DEVICE") else None
        if free is not None and free < GPU_MB:
            raise RuntimeError(f"only {free} MB of GPU memory free, the voice needs about {GPU_MB} MB: stop other "
                               "GPU programs (or start this service first) and restart it")
        dtype = torch.bfloat16 if device.startswith("cuda") else torch.float32
        t0 = time.time()
        model = ParlerTTSForConditionalGeneration.from_pretrained(MODEL_ID).to(device, dtype=dtype)
        model.eval()
        prompt_tok = AutoTokenizer.from_pretrained(MODEL_ID)
        desc_name = getattr(model.config.text_encoder, "_name_or_path", None) or MODEL_ID
        desc_tok = AutoTokenizer.from_pretrained(desc_name)
        state.update(model=model, prompt_tok=prompt_tok, desc_tok=desc_tok, device=device,
                     rate=model.config.sampling_rate,
                     frame_rate=getattr(getattr(model.config, "audio_encoder", None), "frame_rate", None) or 86)
        synth("Hello.", "en", None, None)  # warm-up
        log.info("Indic Parler-TTS ready on %s in %.0f s", device, time.time() - t0)
    except Exception as exc:  # reported by /health; the main server then uses its fallback voice
        log.exception("could not load %s", MODEL_ID)
        state["error"] = f"{type(exc).__name__}: {exc}"


def trim(audio, rate, floor_db=-42.0, keep_ms=40):
    """Cut the silence before and after the speech (each sentence then joins the next one evenly: the main server
    adds the same short pause after every sentence)."""
    if audio.size == 0:
        return audio
    peak = float(np.max(np.abs(audio))) or 1.0
    win = max(1, int(rate * 0.01))
    n = audio.size // win
    if n < 3:
        return audio
    level = np.sqrt(np.mean(audio[:n * win].reshape(n, win) ** 2, axis=1)) / peak
    loud = np.nonzero(level > 10 ** (floor_db / 20))[0]
    if loud.size == 0:
        return audio
    keep = int(rate * keep_ms / 1000)
    a, b = max(0, loud[0] * win - keep), min(audio.size, (loud[-1] + 1) * win + keep)
    out = audio[a:b].copy()
    fade = min(int(rate * 0.008), out.size // 2)  # no click at the cut
    if fade:
        ramp = np.linspace(0.0, 1.0, fade, dtype=out.dtype)
        out[:fade] *= ramp
        out[-fade:] *= ramp[::-1]
    return out


def synth(text, language, speaker, style):
    import torch
    names = SPEAKERS.get(language) or SPEAKERS["en"]
    speaker = speaker or names[0]
    description = (style or STYLE).format(speaker=speaker)
    key = (text, description)
    if key in cache:
        cache.move_to_end(key)
        return cache[key]
    d = state["desc_tok"](description, return_tensors="pt").to(state["device"])
    p = state["prompt_tok"](text, return_tensors="pt").to(state["device"])
    rate = state.get("frame_rate") or 86  # audio codes per second
    max_new = int(rate * (2.0 + len(text) / CHARS_PER_S)) + 16
    with gpu_lock, torch.inference_mode():
        torch.manual_seed(SEED)
        out = state["model"].generate(input_ids=d.input_ids, attention_mask=d.attention_mask,
                                      prompt_input_ids=p.input_ids, prompt_attention_mask=p.attention_mask,
                                      do_sample=True, temperature=TEMPERATURE, max_new_tokens=max_new)
    audio = trim(out.to(torch.float32).cpu().numpy().squeeze(), state["rate"])
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(state["rate"])
        w.writeframes(pcm)
    wav = buf.getvalue()
    cache[key] = wav
    while len(cache) > CACHE_SIZE:
        cache.popitem(last=False)
    return wav


@asynccontextmanager
async def lifespan(app):
    threading.Thread(target=load, daemon=True).start()  # /health answers "loading" meanwhile
    yield


app = FastAPI(title="Mab Cat Indic Parler-TTS", lifespan=lifespan)


class TTSRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=600)
    language: str = "en"
    speaker: str | None = Field(None, max_length=40)
    style: str | None = Field(None, max_length=400, description="Voice description; {speaker} is replaced")


def _auth(token):
    if TOKEN and token != TOKEN:
        raise HTTPException(401, "bad token")


@app.get("/health")
def health(x_token: str | None = Header(None)):
    _auth(x_token)
    if state["model"] is None:
        return {"ok": False, "error": state["error"] or "loading", "model": MODEL_ID}
    return {"ok": True, "device": state["device"], "model": MODEL_ID, "sample_rate": state["rate"],
            "languages": sorted(SPEAKERS), "speakers": SPEAKERS}


@app.post("/tts")
def tts(req: TTSRequest, x_token: str | None = Header(None)):
    _auth(x_token)
    if state["model"] is None:
        raise HTTPException(503, state["error"] or "model is still loading")
    lang = req.language.lower().split("-")[0]
    if lang not in SPEAKERS:
        raise HTTPException(422, f"language {lang!r} not configured")
    t0 = time.time()
    try:
        wav = synth(req.text.strip(), lang, req.speaker, req.style)
    except RuntimeError as exc:  # CUDA out of memory: free what it held and let the main server use its fallback
        if "out of memory" not in str(exc).lower():
            raise
        import torch
        torch.cuda.empty_cache()
        log.warning("GPU out of memory for a %d-character sentence: answered 503", len(req.text))
        raise HTTPException(503, "GPU busy (out of memory): try again") from exc
    return Response(wav, media_type="audio/wav", headers={"X-Synthesis-Ms": str(round((time.time() - t0) * 1000))})
