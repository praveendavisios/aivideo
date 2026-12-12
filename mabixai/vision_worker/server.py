"""Mab Cat vision worker: reads attention, expression cues and hands from one camera picture.

Runs in its OWN virtualenv (MediaPipe wheels lag behind new Python releases), next to the main server, which
calls it over HTTP (MABCAT_VISION_URL, default http://127.0.0.1:8020). It imports nothing from the main server.

  uv venv --seed --python 3.12 ~/venvs/vision && . ~/venvs/vision/bin/activate
  pip install -r requirements-vision.txt
  python -m mabixai.vision_worker.download_models
  uvicorn mabixai.vision_worker.server:app --host 127.0.0.1 --port 8020

  GET  /health                                   {"ok", "models", "error"}
  POST /analyze  body: one JPEG, header X-Mode: presence | affect | sign | sign+affect (each may end in +game)
       -> {"faces", "looking", "cues", "hands", "hands_up", "fingers", "gesture", "hand_shapes", "writing",
           "face_box", "ms"} (+game: "colours", "shape")
  POST /objects  body: one JPEG (show and tell) -> {"objects": [{"name", "score", "source"}], "ms"}

The picture is decoded, read and dropped: nothing is written to disk or logged. Keep it on 127.0.0.1; if it must
listen on the network, set VISION_TOKEN here and MABCAT_VISION_TOKEN on the server.
"""
import hmac
import logging
import os

from fastapi import FastAPI, Header, HTTPException, Request

from .analyzer import Analyzer

log = logging.getLogger("mabcat.vision_worker")
TOKEN = os.environ.get("VISION_TOKEN", "")
MODES = {"presence", "affect", "sign", "sign+affect", "test"}
MODES |= {m + "+game" for m in ("presence", "affect", "sign", "sign+affect")}  # + colours and shape (games)
MAX_BYTES = 300_000

app = FastAPI(title="Mab Cat vision worker")
analyzer = Analyzer()


def _auth(authorization):
    if TOKEN and not hmac.compare_digest(authorization or "", f"Bearer {TOKEN}"):
        raise HTTPException(401, "bad token")


@app.get("/health")
def health(authorization: str | None = Header(None)):
    _auth(authorization)
    ok = analyzer.ready()
    from .analyzer import CLASSIFY_TASK, DETECT_TASK
    return {"ok": ok, "models": {"face": os.path.exists(analyzer.face_task), "hand": os.path.exists(analyzer.hand_task),
                                 "objects": os.path.exists(DETECT_TASK) and os.path.exists(CLASSIFY_TASK)},
            "error": analyzer.error}


@app.post("/analyze")
async def analyze(request: Request, x_mode: str = Header("affect"), authorization: str | None = Header(None)):
    _auth(authorization)
    if x_mode not in MODES:
        raise HTTPException(400, f"X-Mode must be one of {sorted(MODES)}")
    body = await request.body()
    if not body or len(body) > MAX_BYTES:
        raise HTTPException(413 if body else 400, "one JPEG, at most 300 KB")
    import asyncio
    try:
        return await asyncio.to_thread(analyzer.analyze, body, x_mode)
    except FileNotFoundError:
        raise HTTPException(503, "models missing: run python -m mabixai.vision_worker.download_models") from None
    except Exception as exc:  # noqa: BLE001 - a broken picture is the camera's fault, not a crash
        raise HTTPException(422, f"could not read the picture: {exc.__class__.__name__}") from None


@app.post("/objects")
async def objects(request: Request, authorization: str | None = Header(None)):
    """Show and tell: what is the child holding up? Read once, when the child asks, and dropped."""
    _auth(authorization)
    body = await request.body()
    if not body or len(body) > MAX_BYTES:
        raise HTTPException(413 if body else 400, "one JPEG, at most 300 KB")
    import asyncio
    try:
        return await asyncio.to_thread(analyzer.objects, body)
    except (FileNotFoundError, ValueError, RuntimeError) as exc:
        if "No such file" in str(exc) or isinstance(exc, FileNotFoundError) or "Unable to open" in str(exc):
            raise HTTPException(503, "object models missing: run python -m mabixai.vision_worker.download_models") from None
        raise HTTPException(422, f"could not read the picture: {exc.__class__.__name__}") from None
