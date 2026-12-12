# Camera vision (built: steps 1–3)

What is built and tested. The plan and the later phases are in [VISION_PLAN.md](VISION_PLAN.md); the hardware and
firmware side is in the mabcat repository, `docs/CAMERA_ARCHITECTURE.md`.

**The rule that everything here follows: the teacher never waits for the camera.** No camera, a broken camera,
a dark room, or the vision worker switched off: Mab Cat teaches exactly as before, from answers, voice and taps.

## 1. What it does

| | |
|---|---|
| Camera devices | A camera module is registered like a robot (`kind: "camera"`) and paired with one of the parent's own robots. It signs in on its own socket and can never teach. |
| Consents | Three, separate, off by default, parent (or admin) only, audited: **camera** (used during lessons), **cues** (attention and expression cues), **signs** (ISL/ASL). Cues and signs need the camera; the camera needs consent to tutoring. Withdrawing tutoring consent turns all three off. |
| Frame sources | The paired camera module (websocket, MC frames kind 3), the parent's browser webcam (same socket, signed in as the parent, for their own robot only), or for development the HiWonder module's `/capture` URL (`MABCAT_CAMERA_PULL`). |
| Modes | `off` outside a lesson or without consent (frames are dropped unread) · `presence` 1 fps (camera consent only: is a face there) · `affect` 1 fps (cues consent) · `sign` 12 fps (signs consent; when the child's profile has ISL/ASL, or hands are raised for a second, back 20 s after the hands go down; with cues consent an expression reading every 12th frame) · `test` (self-test). The server tells the camera with `camera_mode`. |
| Health | Faults with a fix hint each: offline, sensor_error, capture_error, dark, overexposed, frozen, blurry, slow, power (brown-out), hot, vision_down. Shown on the portal's camera card and `/diagnostics/vision`; one notification a day per fault; `CAMERA_UNAVAILABLE` in the lesson's history once. |
| Self-test | Three pictures checked for none at all, broken, frozen, dark, bright, blurry. Portal **Test camera** button or `POST /devices/{id}/camera/test`. Test pictures are measured, never analysed. |
| Vision worker | Separate process and venv (`mabixai/vision_worker`, port 8020). MediaPipe Face Landmarker (with blendshapes) and Hand Landmarker on the CPU. Returns labels only: faces, looking (screen/down/away), cues (smile, surprise, puzzled, upset, sad, neutral), hands, hands_up, writing. |
| Learning state | `engaged`, `present`, `writing`, `confused`, `frustrated`, `distracted`, `away`, from a 10 s window. **A face never decides alone**: frustrated needs the upset cue and 2+ wrong answers or "I don't know"s in two minutes; confused needs the puzzled cue and at least one. A new state must hold two readings in a row. Older than 10 s → no state. |
| Teacher | Confused or frustrated: the bare hint is skipped (the same gentler path as "I don't know"); frustrated also starts with "That's okay! Let's go slowly…". It never changes what is right, the curriculum, or the answer. The decision log records only `camera_gentler: true/false`, never the state's name. |
| Debug | Start T1 with `MABCAT_VISION_DEBUG=1` to print one line per reading in the terminal: mode, faces, looking, writing, the puzzled and upset scores, face width, recent wrong answers and the state. No picture, nothing stored. |
| Live reading | The Teaching console shows a **Camera** badge in its header during a lesson (engaged, here, writing, confused, struggling, distracted, away, or the camera fault), from `vision_state`. Admins see the same in Diagnostics → Camera vision (Reading column). Never on the robot, never said to the child, not kept in history. |
| Reactions | Out of the picture 10 s: `SESSION_PAUSED` (reason child_away) and "{name}, please come a little closer so I can see you!". Back: "Welcome back!" and `SESSION_RESUMED`. Too far (face narrower than 8% of the picture, about 1.1 m with the 80° lens) for 4 s: "{name}, please come a little closer so I can see you!", at most once a minute. Looking away or doing something else for 10 s, during the lesson or a question: "{name}, please concentrate. Let's look at this together!", at most once a minute. A camera fault while the child is signing: once, "I can't see your signs right now, so please tap your answer on the screen." All in six languages. |
| Never | No picture is stored, logged or sent anywhere but the worker on the same PC. No face recognition (nobody is identified). Mab Cat never says what she read ("you look sad"). The robot's screen never shows a state; consoles get `vision_state`. States are not kept in history. Nothing is trained on children's video. |

## 2. Run it

The server needs nothing new. The vision worker (optional — without it, `vision_down` is shown and teaching goes on):

```bash
uv venv --seed --python 3.12 ~/venvs/vision && . ~/venvs/vision/bin/activate
pip install -r requirements-vision.txt
python -m mabixai.vision_worker.download_models
uvicorn mabixai.vision_worker.server:app --host 127.0.0.1 --port 8020
```

On a minimal Linux without a desktop MediaPipe also needs `sudo apt install -y libegl1 libgles2`.

Settings (server): `MABCAT_VISION_URL` (default `http://127.0.0.1:8020`), `MABCAT_VISION_TOKEN` (when the worker
listens beyond 127.0.0.1; set `VISION_TOKEN` on the worker), `MABCAT_VISION_TIMEOUT_S` (1.0),
`MABCAT_DISTRACTED_S` (10), `MABCAT_NUDGE_EVERY_S` (60), `MABCAT_FAR_FACE_W` (0.08), `MABCAT_FAR_S` (4),
`MABCAT_CLOSER_EVERY_S` (60) — when Mab Cat asks the child to concentrate or come closer,
`MABCAT_CAMERA_PULL` (development only: `mabcat-001=http://192.168.5.1/capture`, or just the URL for every robot).

Development with the HiWonder module and its factory firmware: join its open Wi-Fi `HW_ESP32S3CAM_xx` from the PC,
check `curl -o t.jpg http://192.168.5.1/capture`, start the server with `MABCAT_CAMERA_PULL=...`, give the camera
consent, start a lesson. The HiWonder access point is open: home development only.

## 3. Endpoints and messages

- `PUT /api/v1/students/{id}/camera-consent` `{camera, affect, sign}` → the student (`consent_camera`, `consent_affect`, `consent_sign`). 400 when the camera is asked for without consent to tutoring.
- `POST /api/v1/devices` `{device_id, name, kind: "camera", paired_device_id}` → the camera's token, once.
- `GET /api/v1/devices/{id}/camera` (robot or camera id; owner or admin) → health card: connected, sensor, faults with hints, last self-test, mode, consents. No learning state.
- `POST /api/v1/devices/{id}/camera/test` → `{ok, fault, hint, frames:[{brightness, sharpness, issue}], at}`.
- `GET /api/v1/diagnostics/vision` (developer, admin) → the worker (breaker, last ms, health) and every camera (source, mode, fps, read/dropped, quality, state, faults).
- `/ws/mabcat/camera/{device_id}`: see [WEBSOCKET_PROTOCOL.md](WEBSOCKET_PROTOCOL.md) §10.
- Accessibility setting `sign_language`: `none` | `isl` | `asl`.

## 4. Code

```
mabixai/backend/vision/quality.py    brightness, sharpness (Laplacian variance), frozen hash — Pillow
mabixai/backend/vision/client.py     worker client: 1 s timeout, breaker (3 failures → 60 s open → 1 trial)
mabixai/backend/vision/health.py     faults, hints, self-test
mabixai/backend/vision/state.py      learning state, hysteresis, freshness
mabixai/backend/vision/manager.py    one Camera per robot: sources, modes, lesson loop, reactions
mabixai/backend/api/camera.py        camera socket, health card, self-test, diagnostics, hooks
mabixai/vision_worker/               cues.py (pure), analyzer.py (MediaPipe), server.py, download_models.py
```

Hooks from the teaching socket (`websocket.py`) start and stop the camera in the background and cannot raise.

## 5. Tests (run, not assumed)

- `mabixai/tests/test_vision_units.py` (15): quality on generated pictures, breaker, worker down, every fault with a fake clock, self-test, learning state (hysteresis, freshness, away, distracted, writing, presence only), cue functions, a pull source served by a local HTTP server, the teacher skipping the bare hint.
- `mabixai/tests/test_vision.py` (9): pairing rules, a camera cannot teach, consents (default off, who, audit, dependencies), modes follow consent (no frame read without it), sign mode from raised hands, away → welcome back with history events, the worker down mid-lesson (lesson goes on, `CAMERA_UNAVAILABLE`, one notification), no camera at all, self-test over the socket, health card, diagnostics, sensor fault, a wrong frame kind, the browser webcam for the owner only.
- The vision worker was run for real (MediaPipe 1.3.0, Python 3.12, CPU) on MediaPipe's sample pictures: a smiling portrait → 1 face, looking at the screen, smile 0.95; hand pictures → 1 hand. 40–55 ms a picture. A broken JPEG → 422, an unknown mode → 400.
- Not tested: a real camera module on the socket (the camera firmware is not written yet: it waits for the pin list), a child, and accuracy of any cue.

## 6. Known limitations (read before relying on it)

- **The cue weights are a first guess.** They have not been checked against children's faces, Indian children in
  particular, or the camera's angle in the cat's head. Until they are, treat cues as weak; the answer-based rule is
  what keeps them from doing harm. Calibrate with consenting adults first.
- **Sign language is not recognised yet.** Sign mode switches on, raises the frame rate and finds the hands; the
  ISL/ASL vocabulary classifier is a later phase (VISION_PLAN.md §4.6). Children who sign still answer by tapping.
- Head direction comes from landmark ratios, not a calibrated head pose; a camera mounted well above the screen
  reads "looking at the screen" as slightly down.
- The notebook snapshot ("show me your work") is not built.
- Legal: emotion recognition in education is prohibited in the EU (AI Act, Art. 5(1)(f)); in India the DPDP Act
  §9 covers children's data. Get legal advice before use outside your own home, and keep the cues consent off where
  it is not allowed.
- Model licences: the MediaPipe models are Apache-2.0. Emotion datasets such as AffectNet and FER are research-only;
  none is used here.
