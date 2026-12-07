# Installation & deployment

## A. Ubuntu development machine (RTX 5080)

```bash
sudo apt install -y python3.12 python3.12-venv ffmpeg espeak-ng tesseract-ocr \
     tesseract-ocr-mal tesseract-ocr-hin tesseract-ocr-tam tesseract-ocr-kan
cd ~/Projects/Videos/ai\ video          # your clone
python3.12 -m venv .venv && . .venv/bin/activate   # Python 3.11–3.14 all work (Pipecat needs >= 3.11)
pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu128
pip install -r requirements.txt -r requirements-mabcat.txt
# requirements-mabcat.txt includes Pipecat (+ Silero VAD) and kokoro-onnx (English voice)
# only for IndicConformer — must match torch exactly, from the same index:
# pip install "torchaudio==$(python -c 'import torch;print(torch.__version__.split("+")[0])')" --index-url https://download.pytorch.org/whl/cu128
cp -n .env.example .env                           # edit it
ollama pull llama3                                # teaching LLM (or set MABCAT_LLM_PROVIDER=openai|gemini)
uvicorn mabixai.backend.main:app --host 0.0.0.0 --port 8000
```

Open `http://localhost:8000/console/portal.html` (sign in `admin@mabix.local` / `admin` in development),
the teaching console at `/console/`, the speech console at `/console/stt.html`, API docs at `/api/docs`.
`/mabcat/console` is the studio's page (studio menu, teacher or parent sign-in) that shows the same
console inside the studio.
The existing video studio is still at `/dashboard` on the same port (`python app.py` still runs the
studio alone on :5000).

First-use model downloads (to `~/.cache/huggingface`): faster-whisper large-v3 ≈ 3 GB,
IndicConformer 600M ≈ 2.5 GB (may require accepting terms on its Hugging Face page and
`huggingface-cli login`). Kokoro ≈ 340 MB downloads from GitHub into `storage/mabcat/models/kokoro`.
Pre-download with `MABCAT_WARMUP=stt,tts`. For natural Hindi, Malayalam, Tamil, Kannada and Telugu voices also
start the Indic Parler-TTS service (next section); without it those languages fall back to Kokoro/espeak.

GPU check: `python -c "import torch; print(torch.cuda.get_device_name(0), torch.cuda.get_arch_list())"`
must list `sm_120`. faster-whisper uses CTranslate2; if it cannot use the GPU it falls back to CPU int8 and
says so (`device: cpu`) in every transcript.

### Whisper on the GPU

faster-whisper needs NVIDIA's CUDA 12 cuBLAS and cuDNN 9 libraries. They are loaded only when the first
audio is transcribed, so a missing library shows up then:
`RuntimeError: Library libcublas.so.12 is not found or cannot be loaded`. Whisper then moves to the CPU
by itself (log: `Whisper on the GPU failed ... moving to the CPU`), so no words are lost, but it is slower.

To use the GPU, the server loads the libraries from NVIDIA's pip packages when they are in `.venv`
(log: `CUDA libraries from pip loaded: ...`); no `LD_LIBRARY_PATH` is needed. Check:

```bash
pip list 2>/dev/null | grep -E "nvidia-(cublas|cudnn)-cu12"
```

If both are listed (PyTorch with CUDA 12 installs them), restart the server. If not:

```bash
pip install nvidia-cublas-cu12 "nvidia-cudnn-cu12==9.*"
```

## A2. Indian-language voices: Indic Parler-TTS service (RTX 5080)

AI4Bharat Indic Parler-TTS (Apache-2.0) speaks Hindi, Malayalam, Tamil, Kannada and Telugu with recorded
Indian speakers. It needs `transformers==4.46.1`, so it runs as its own small service in its own venv
and the main server calls it on `http://127.0.0.1:8010`.

1. Sign in on huggingface.co, open `ai4bharat/indic-parler-tts` and accept its terms (the model is gated).
2. Create the venv and install (from the repository root). It must be Python 3.12 or 3.13: its
   `tokenizers` version has no Python 3.14 build. If `python3.12` isn't installed, `uv` downloads one
   just for this venv (your system Python stays as it is):

```bash
pip install uv                     # inside the main server's .venv
uv venv --seed --python 3.12 ~/venvs/indic-tts
deactivate; . ~/venvs/indic-tts/bin/activate
pip install torch torchaudio --index-url https://download.pytorch.org/whl/cu128   # as a pair
pip install -r requirements-indic-tts.txt
hf auth login                      # or: huggingface-cli login (read token)
```
   Install `torch` and `torchaudio` together from the cu128 index, before the requirements. Otherwise
   the requirements bring a `torchaudio` from PyPI built for another `torch`, and loading fails with
   `libtorchaudio.so: undefined symbol: torch_exception_get_what_without_backtrace`. To repair:
   `pip install --force-reinstall --no-deps "torchaudio==<your torch version>" --index-url https://download.pytorch.org/whl/cu128`.

3. Start it (first start downloads ≈ 3.5 GB; `/health` says `ok: true` once loaded):

```bash
uvicorn mabixai.tts_worker.parler_server:app --host 127.0.0.1 --port 8010
```

```bash
curl -s localhost:8010/health
curl -s -X POST localhost:8010/tts -H 'Content-Type: application/json' -d '{"text":"നമസ്കാരം! ഞാൻ മാബ് ക്യാറ്റ് ആണ്.","language":"ml"}' -o ml.wav
```

4. Keep `MABCAT_TTS_PROVIDERS=kokoro,parler,espeak` in the main server's `.env`. In the teaching console the
   Language box shows which voice will speak (for example "Indic Parler-TTS · Anjali"), and 🔊 Test voice
   says a sentence in that language.

Keep the service on 127.0.0.1. If it must run on another machine, set the same secret in `PARLER_TOKEN`
(service) and `MABCAT_PARLER_TOKEN` (main server) and put it behind TLS.

## B. macOS development machine

```bash
brew install python@3.12 ffmpeg espeak-ng tesseract tesseract-lang
python3.12 -m venv .venv && . .venv/bin/activate
pip install torch torchvision torchaudio            # CPU/MPS build
pip install -r requirements.txt -r requirements-mabcat.txt
MABCAT_WHISPER_DEVICE=cpu MABCAT_WHISPER_COMPUTE=int8 MABCAT_WHISPER_MODEL=small \
  uvicorn mabixai.backend.main:app --port 8000
```
No CUDA on macOS: use a smaller Whisper model, or point `OLLAMA_HOST` / STT at the GPU PC.

**GPU memory (one 16 GB card for everything).** Whisper, the Indic Parler voice service, Ollama's
language model and the desktop share the GPU. When its memory runs out, the NVIDIA driver can hit a fatal
error (`NVRM: ... uvm encountered global fatal error ..., requiring os reboot to recover` in
`sudo journalctl -k`): the desktop crashes and the PC must be restarted. So nothing fills it on purpose:
* Start the Parler voice service first. It loads only when `PARLER_GPU_MB` (3500) are free, otherwise
  `/health` says why and the server speaks with its fallback voice.
* Whisper (`MABCAT_WHISPER_DEVICE=auto`) loads on the GPU only when enough is free for its model
  (large-v3 about 4.5 GB, turbo 3 GB, small 1.5 GB; `MABCAT_WHISPER_GPU_MB` overrides), else on the CPU.
* IndicConformer (Malayalam, Hindi, Tamil, Kannada, Telugu speech) is ONNX models run by onnxruntime,
  which uses the GPU only with `onnxruntime-gpu`. `MABCAT_INDIC_DEVICE=auto` keeps it on the CPU unless
  onnxruntime can use the GPU and `MABCAT_INDIC_GPU_MB` (3000) are free. If it fails on the GPU it moves
  to the CPU and transcribes the same audio again.
* Check what uses the memory: `nvidia-smi --query-compute-apps=pid,process_name,used_memory --format=csv`
  and `ollama ps` (Ollama frees its model after 5 idle minutes; `OLLAMA_KEEP_ALIVE` changes that).

## C. Docker (GPU)

Requires the NVIDIA Container Toolkit. `docker compose up -d --build` starts the app (port 8000) and
Ollama; `--profile postgres` adds PostgreSQL (set `DATABASE_URL` and `pip install psycopg[binary]`).
Models are cached in the `models` volume. **The Dockerfile has not been built yet** (no Docker daemon in
the build environment) — build and smoke-test it once before relying on it.

## D. Making the WebSocket reachable from the robot / outside

* Same Wi-Fi: run with `--host 0.0.0.0` and use `ws://<PC-LAN-IP>:8000/ws/mabcat/<device>`;
  allow the port in the firewall (`sudo ufw allow 8000/tcp`).
* Outside the LAN / production: put a TLS reverse proxy in front and use `wss://`. Caddy example:
  ```
  mabcat.example.com {
      reverse_proxy 127.0.0.1:8000
  }
  ```
  Caddy obtains certificates automatically and proxies WebSockets without extra config.
  A quick test tunnel: `cloudflared tunnel --url http://localhost:8000` (gives a public https URL;
  use `wss://…/ws/mabcat/<device>`). Never expose the development defaults this way.

## E. Production checklist

* `MABIX_ENV=production`, strong `MABCAT_SECRET_KEY`, `MABIX_SECRET_KEY`, `MABCAT_ADMIN_PASSWORD`
  (the admin/admin default is refused), `MABIX_ADMIN_PASSWORD_HASH` for the studio.
* PostgreSQL via `DATABASE_URL` (SQLite is fine for a single robot / prototype) — **untested with
  PostgreSQL so far**; run the test suite against it first (`DATABASE_URL=… pytest mabixai/tests`).
* TLS everywhere (`wss://`), firewall the app port to the proxy only.
* Data retention: `MABCAT_STORE_AUDIO=0` (default), `MABCAT_AUDIO_RETENTION_HOURS`,
  `MABCAT_TRANSCRIPT_RETENTION_DAYS` (transcript purge job: not implemented yet — see TEST_REPORT).
* Backups of `storage/` (documents, media, SQLite) or PostgreSQL dumps.
* Monitoring: `GET /healthz` (liveness), `GET /api/v1/health` (LLM/STT/TTS availability, connected devices);
  logs go to stdout (`mabcat.*` loggers) — ship them with your log collector. Cloud STT spend:
  `GET /api/v1/analytics/overview` (`cloud_cost_usd`).
* Run with several uvicorn workers only after moving the device hub to Redis pub/sub — today live
  WebSocket state is per process, so use **one worker** (`--workers 1`).

## Troubleshooting

* **`Could not load this library: …/torchaudio/lib/libtorchaudio.so`** when generating video — torchaudio
  does not match torch (e.g. torch `2.11.0+cu128` with a PyPI torchaudio `2.11.1`). Uninstall it
  (`pip uninstall -y torchaudio`; video generation does not need it) or reinstall the matching cu128 build.

## Video quality add-ons (studio)

| Feature | Install | Notes |
|---|---|---|
| Keyframes (SDXL) | downloads `stabilityai/stable-diffusion-xl-base-1.0` (~7 GB) on first Cinematic / keyframe render | change or clear in Settings → AI models |
| Wan 2.2 image-to-video (5B) | same checkpoint as text-to-video | needs diffusers ≥ 0.35 (`pip install -U diffusers`) |
| Wan 2.2 A14B | downloads `Wan-AI/Wan2.2-T2V-A14B-Diffusers` / `…-I2V-A14B-Diffusers` (~60 GB+ each) | on 16 GB: memory mode **4-bit** (`pip install bitsandbytes`, recent version for RTX 50) or **Sequential offload** (needs 64 GB+ system RAM, very slow) |
| AI upscaling | `pip install spandrel` | Real-ESRGAN compact weights (~5 MB) download from GitHub on first use; without it, lanczos + sharpen is used |
| Motion smoothing | ffmpeg (already required) | motion-compensated interpolation to 48 fps, CPU |

Every step logs what actually ran (Generation History → job log), including any fallback.
