# Mabix AI

AI video creation & publishing studio: AI shorts, animations, stories, short-answer explainers,
news-feed videos, direct uploads, a central video library, job history and YouTube publishing.

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for how it is built.

## MabixAI RoboCat — AI teacher platform

An AI teacher ("Mab Cat") that learns from uploaded curricula, teaches children by voice and touch,
asks and grades questions, and tracks progress; the physical robot (Waveshare ESP32-S3 4.3") is the
child's interface. FastAPI backend in `mabixai/`, serving the video studio on the same port.

```bash
pip install -r requirements.txt -r requirements-mabcat.txt
uvicorn mabixai.backend.main:app --host 0.0.0.0 --port 8000
```

* Portal (teachers/parents/admin): `/console/portal.html` · Teaching console + robot simulator: `/console/`
  · Speech console: `/console/stt.html` · API docs: `/api/docs` · Video studio: `/dashboard`
* Docs: [architecture](docs/mabcat/ARCHITECTURE.md) · [WebSocket protocol](docs/mabcat/WEBSOCKET_PROTOCOL.md)
  · [speech (STT/TTS)](docs/mabcat/SPEECH.md) · [ESP32 hardware](docs/mabcat/HARDWARE_ESP32.md)
  · [API examples](docs/mabcat/API.md) · [installation & deployment](docs/mabcat/DEPLOYMENT.md)
  · [test report](docs/mabcat/TEST_REPORT.md)

## Setup (Windows/Linux, RTX 50-series GPU)

```bash
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install torch torchvision --index-url https://download.pytorch.org/whl/cu128
pip install -r requirements.txt
cp .env.example .env                               # then edit it
ollama pull llama3 && ollama serve                 # script writer
python app.py                                      # http://localhost:5000
```

Sign in with `admin` / `admin` (development only). For production set `MABIX_ENV=production`,
`MABIX_SECRET_KEY` and `MABIX_ADMIN_PASSWORD_HASH` — the default credentials are refused there.

### AI video engines (Settings → AI models)

| Engine | Use | Notes |
|---|---|---|
| AnimateDiff (default) | text-to-video per scene | existing model, ~2 s 512px clips — fastest, lowest quality |
| Wan 2.1 T2V 1.3B | text-to-video per scene | 480p, 16 fps, ~8 GB VRAM |
| **Wan 2.2 TI2V 5B** (best on RTX 5080) | text- and image-to-video per scene | 720p, 24 fps, clip length matched to narration |
| Wan 2.2 A14B | text- and image-to-video | highest local quality, 720p 16 fps; on 16 GB use 4-bit or offload (slow), best on 24–32 GB |
| Stable Video Diffusion | image-to-video (uploaded images / keyframes) | opt-in: set `stabilityai/stable-video-diffusion-img2vid-xt` and `huggingface-cli login` |

**Anime / cartoon styles** use a separate SD 1.5 checkpoint (Settings → *Anime / cartoon checkpoint*,
default `Lykon/dreamshaper-8`) instead of the photoreal Realistic Vision model. Set any SD 1.5 anime model
in diffusers format there for a purer anime look. *Quality* (Fast / Balanced / High / **Cinematic**) sets
diffusion steps; **Cinematic** also makes a sharp SDXL keyframe per scene, animates it with Wan 2.2
image-to-video, upscales clips with Real-ESRGAN and interpolates the final video to 48 fps. Scene prompts are
expanded into detailed video prompts (by the LLM, or a template) and Wan's official negative prompt is used.

The **System readiness** panel on the dashboard shows which of these actually work on your machine.

### Existing features kept

* Original news pipeline (Quick mode on *News Feed Videos*), and the old UI at `/classic`.
* Original endpoints: `/news`, `/generate`, `/generate-content`, `/generate-story`, `/progress`, `/video`, `/upload_youtube`, `/open_folder` (now login-protected).
* YouTube publishing with your existing `youtube_token.json`.

**Security:** the Pexels and Pixabay keys that were hardcoded in the old `app.py` are still in git
history — rotate them and put the new ones in `.env`.

## Tests

```bash
python -m pytest -q tests mabixai/tests
```
