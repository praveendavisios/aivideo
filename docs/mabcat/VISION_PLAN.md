# Camera vision for Mab Cat: plan

Status: **V0a, V0, V1 and V2 are built and tested on the server** (camera devices, consents, frame sources,
health and fallback, the vision worker, learning state and teacher reactions). What was built, how it was tested
and its limits: [VISION.md](VISION.md). Not built yet: the camera simulator script, V3 (notebook), V4 (sign
recognition), V5 (camera firmware, waiting for the pin list), V6. Each phase is reported done only once its tests
have run.

Changes from this plan while building: the camera has its own socket `/ws/mabcat/camera/{device_id}` (not a
role on the teaching socket), so a camera token can never be used to teach; the worker runs on the CPU
(MediaPipe, 40–55 ms a picture), not the GPU; the decision log records only `camera_gentler`, never the state.

## 1. Goal

Mab Cat gets a camera, the HiWonder ESP32-S3-Cam module in its head. The server uses the pictures to
notice how the child is doing and to read more kinds of answer:

| Feature | What it gives the teacher |
|---|---|
| Presence and attention | child there or away; looking at Mab Cat, at the notebook, or elsewhere |
| Learning state from the face | engaged · confused · frustrated · bored/distracted, smoothed over ~10 s and combined with the answers |
| Activity | writing, holding up the notebook, playing with something else, gone |
| Notebook answer | one photo, read by the existing handwriting reader (`board/handwriting.py`) |
| Sign language, **ISL and ASL** | numbers 0–20, finger-spelling and about 40 classroom signs first, then a larger vocabulary; a signed answer counts like a spoken or tapped one |

The main board (Waveshare 4.3C) and its firmware do not change. The camera module is a second device with its own
Wi-Fi connection and its own device token.

## 2. What already exists and is reused

| Existing piece | File | Used for |
|---|---|---|
| Device registry and tokens | `models.Device`, `api/websocket.py` `_authenticate` | the camera module is registered like the robot |
| Consent fields | `models.Student.consent_*` | new camera, emotion and sign consents sit beside them |
| Automatic column migration | `db.py` (ALTER TABLE ADD COLUMN) | new columns need no manual migration |
| Binary frame format | `api/protocol.py` (`MC` header, kind 1 = mic, 2 = TTS) | new kind 3 = camera JPEG |
| Teacher decisions with context | `teaching/teacher.py`, `models.TeachingDecision` | the learning state goes into the decision context and the decision log |
| Help ladder, accessibility profile | `teaching/teacher.py`, `teaching/accessibility.py` | what Mab Cat does about confusion; the "deaf or hard of hearing" need switches on sign input |
| Misconceptions, history, privacy | `history/*` | sign answers stored like other answers; no images; delete and export cover the new data |
| GPU service pattern | `tts_worker/parler_server.py`, `config.PARLER_*`, `speech/gpu.py` | the vision worker is a 4th service on the same GPU, with the same token rule |
| Real-time diagnostics | `realtime.py`, `/diagnostics` page | vision timings and frame rate |
| Device simulator | `esp32-firmware/device_simulator.py` | a camera simulator that sends a webcam or video file |

## 3. How it fits together

```
Camera module ──(Wi-Fi, ws, device token, role "camera")──▶ FastAPI /ws  (api/websocket.py)
   JPEG frames, binary kind 3                                  │ paired with the robot's connection
                                                               ▼
                                               backend/vision/  (new)
                                               ├ router: drops frames unless consent + lesson running
                                               ├ client → vision worker (127.0.0.1:8020, GPU)
                                               ├ state: smooths results into learning states
                                               └ signs: sign sequences → answers
                                                               │
                         ┌─────────────────────────────────────┼────────────────────────┐
                         ▼                                     ▼                        ▼
                 teacher.py decision context        robot: "You signed 7 ✔"     history: sign answers,
                 (hint, break, wait, pause)         eyes follow the child          optional coarse notes
```

The vision worker (`mabixai/vision_worker/server.py`, new) runs on the RTX 5080. It keeps frames in memory only,
never writes them to disk, and answers with labels and numbers, never images.

## 4. The pieces

### 4.0 Development shortcut: HiWonder's own firmware as the camera (tested on the hardware)
Tested 2026-12-11 on the owner's module: ESP32-S3 (QFN56 rev 0.2), 8 MB embedded PSRAM, 8 MB flash, OV3660 fitted.
The factory firmware starts an open access point `HW_ESP32S3CAM_<id>` at `192.168.5.1` and serves
`GET /capture` (one JPEG, `200 image/jpeg`) and `/stream` (MJPEG). Its strings list drivers for OV2640, OV3660,
OV5640 and GC2145, and `sta.ssid` settings. The factory image is backed up (`hiwonder_factory.bin`).

So phases V1–V4 can run **before our own camera firmware exists**: the PC joins the camera's access point
with its Wi-Fi card (the server stays on Ethernet) and `backend/vision/sources.py` pulls frames from
`http://192.168.5.1/capture` (1 fps) or `/stream` (sign mode). This source is **development only**:
the factory firmware has no password, no device token and no consent gate, so anyone near it can see the
picture. Production uses our firmware (§4.9), which pushes frames to the server with its device token.

### 4.1 Camera as a device (server)
- `Device.kind` (`"robot"` default, `"camera"`) and `Device.paired_device_id`: the camera belongs to one robot.
  The portal's RoboCat devices section gets "Add camera to this robot", which issues a token the same way.
- (Built differently: the camera has its own socket `/ws/mabcat/camera/{id}`; see VISION.md.)
  Its frames go to the session of its paired robot. A camera whose robot isn't connected gets
  `camera_mode {mode:"off"}`.
- New messages, server → camera: `camera_mode {mode: off|presence|affect|sign|snapshot, fps, width, height}`, `snapshot_request {id}`.
  Camera → server: `camera_hello {firmware, sensor}`, binary kind 3 JPEG frames, `snapshot {id}` + one frame.
- The robot firmware is unchanged: it never sees camera messages. Two optional new messages for later are
  `vision_hint {look:x,y}` (eyes follow the child) and `sign_seen {text}`.

### 4.2 Consent and settings
- `Student.consent_camera`, `consent_affect` (emotion and activity), `consent_sign`: all **off** by default.
  They're set by the parent in the portal, audited like `curiosity_mode`, and shown on the child's page.
- Camera off → nothing is sent. Camera on, emotion off → presence, notebook and signs only.
- `Student.accessibility.settings.sign_language`: `"isl"` or `"asl"` (default from the "deaf or hard of
  hearing" need: ISL, changeable by hand). The two languages use different hand shapes: ISL finger-spelling is
  mostly two-handed, ASL one-handed. So each child gets exactly one model vocabulary.
- The router drops every frame unless: camera consent, a lesson running, and the mode needs it.

### 4.3 Vision worker (GPU), models
All models run locally. Licences must be checked before any commercial use (see §7).

| Task | Model (first choice) | Rate |
|---|---|---|
| Face box + 5 points | YuNet (OpenCV) | every frame |
| Face, hand and body landmarks | MediaPipe Holistic / Face, Hand and Pose Landmarker | every frame |
| Head direction (attention) | from the face landmarks (solvePnP) | every frame |
| Expression | small ONNX expression classifier on the face crop (e.g. HSEmotion EfficientNet-B0) | 1 fps |
| Activity | rules on hand and pose landmarks (pen-grip near the table = writing; paper raised = notebook) + optional small vision-language model every ~5 s | 0.2–1 fps |
| Signs | small sequence model (GRU/transformer) on hand and pose landmarks, 1–2 s window, one per language | 10–15 fps |
| Notebook | existing `board/handwriting.py` on the cropped page | on request |

The VRAM budget is checked with `speech/gpu.room_for` next to Whisper and Parler. Landmark models plus the
classifiers need well under 1 GB; the optional VLM is loaded only if there's room.

### 4.4 From numbers to a learning state (`backend/vision/state.py`)
- Per frame: `present`, `looking` (robot/notebook/away), `expression` probabilities, `activity`.
- Over a 10 s window with hysteresis: `engaged`, `confused`, `frustrated`, `distracted`, `away`, `writing`,
  `showing_notebook`, each with a confidence. A state changes only when it's held for a few seconds.
- The face alone never decides. "Frustrated" needs the face **and** two or more wrong answers or giving up;
  "confused" needs the face **and** a wrong answer, "I don't know" or a long pause.
  The answer-based signals already exist in `teacher.py` and the misconception tracker.

### 4.5 What the teacher does (`teacher.py`)
- `affect` (state, confidence, seconds) is added to the decision context and logged in `TeachingDecision`.
- Confused: re-explain differently, or the next smaller help step.
- Frustrated: easier problem first, encouragement, offer a break.
- Distracted: a picture, scene or fun-corner item.
- Writing: don't start talking.
- Away: pause the lesson, then "Welcome back!" (same path as the voice pause/resume).
- Showing the notebook: take a snapshot and read the answer.
- Mab Cat never says what it thinks the child feels ("you look sad"); it only changes how it teaches.

### 4.6 Sign language (`backend/vision/signs.py`)
- **Vocabulary v1, ISL and ASL:** numbers 0–20, finger-spelling A–Z, and about 40 classroom signs: yes, no,
  help, I don't know, again, more, finished, stop, slow, bathroom, …
- A sign above the confidence threshold becomes `student_answer` / `student_message` with `input:"sign"`, so
  every existing answer path works. Below the threshold: "Did you sign 7?" with Yes/No buttons.
- Training data: public datasets plus clips recorded by consenting adults, **never children's clips**. Candidates:
  ISL INCLUDE (AI4Bharat, 263 words), ASL Google Isolated Signs (250 signs) and ASL Fingerspelling
  (Kaggle/Google), WLASL. Licences checked first.
- Evaluation: a held-out signer split (people not seen in training), accuracy per sign, and a confusion list.
  The results go in `docs/mabcat/SIGN_EVAL.md`.
- Later: Mab Cat shows signs back (short clips or an animated hand); larger vocabularies.

### 4.7 History and privacy
- No images anywhere: not in the database, logs, datasets or exports. The worker has no write path for frames.
- Sign answers are stored like other answers (`Attempt`, input `sign`).
- Learning states are **not** stored by default. With `consent_affect` and a parent setting "include in
  history", only a coarse note per topic is kept ("needed help with carrying; looked frustrated"). It's covered
  by retention, export and delete in `history/privacy.py`.
- No face recognition. The child is known from the robot's login, never from the face.
- Camera light on whenever frames are sent; the camera is off outside lessons.
- Datasets (`history/datasets.py`) exclude all vision results.

### 4.8 Test without the hardware
- **Console:** "Use this computer's camera", via `getUserMedia`, sends the same kind-3 frames from the browser,
  so everything can be tested with a laptop webcam or phone before the camera firmware exists.
- `esp32-firmware/camera_simulator.py`: sends a video file or a webcam over the camera protocol (for CI and
  repeatable tests).
- `/diagnostics/vision` (developer): frames per second, worker time per stage, current state and confidence,
  and signs seen. **Labels only, no live picture.**

### 4.9 Camera firmware (mabcat repo, `camera/`)
- ESP-IDF + esp32-camera: Wi-Fi STA, the same console setup as the robot (`wifi`, `server`, `device`), ws
  client, `camera_mode` handling, JPEG frames at the requested size and fps, fill light as the "camera on" light.
- **Blocked:** it needs HiWonder's camera pin list or schematic, which we don't guess. HiWonder's factory firmware is
  backed up before the first flash.
- Power: from the 4.3C's 5V/GND terminals after a load test (≥ 4.75 V with screen + speaker + camera
  streaming), otherwise from the MT3608 off the battery.

### 4.10 When the camera fails, the robot keeps teaching

**Rule:** the camera is an extra. With no camera, a broken camera or a crashed vision worker, every lesson runs
exactly as it does today, with the same latency. The fault is detected, named and reported to the adults with a fix
hint.

**How it stays out of the way**
- Frames are handled off the lesson path. The teacher never waits for vision: it reads the latest state if one
  arrived in the last 10 s, otherwise `unknown`.
- `unknown` means the teacher uses the answer-based signals it already has: wrong attempts, "I don't know",
  pauses and misconceptions. Decisions with the camera off match today's.
- The vision client has a 1 s timeout and a circuit breaker. After 3 failures in a row it stops sending for 60 s and
  then tries one frame. A slow or crashed worker can't slow the lesson.
- The camera reconnects by itself (like the robot); the server never blocks on it.

**Faults and how each is detected**

| Fault | Detected by | Reported as | Fix hint shown to the adult |
|---|---|---|---|
| Camera module off, unplugged or not on Wi-Fi | no `camera_hello` within 30 s of lesson start, or no frame or heartbeat for 10 s | `offline` | Check the camera's power and Wi-Fi |
| Sensor not found (ribbon loose, wrong way, broken) | firmware: `esp_camera_init` / probe error (e.g. `0x105`, `0x20004`), retried every 30 s | `sensor_error` + code | Unplug, reseat the camera ribbon (latch down, contacts the right way) |
| Capture keeps failing | firmware: more than 5 failed frame grabs in a row, then re-init | `capture_error` | Restart the camera; if it repeats, reseat or replace the camera |
| Black picture (shutter closed, lens covered, dark room) | server: frame brightness below a floor for 5 s | `dark` | Open the shutter, uncover the lens, turn on a light |
| Washed-out picture | server: brightness near maximum for 5 s | `overexposed` | Turn the robot away from the window or lamp |
| Frozen picture | server: identical frames for 5 s | `frozen` | Restart the camera |
| Blurry picture | server: sharpness score low for 10 s | `blurry` | Clean the lens; check the lens isn't loose |
| Too few frames (weak Wi-Fi) | server: below half the requested fps for 15 s; camera reports Wi-Fi signal | `slow` + signal | Move the robot nearer the router |
| Power dips | firmware: reset reason "brownout" in `camera_hello` | `power` | The 5V supply sags: use the MT3608 or a shorter, thicker wire |
| Too hot | firmware: chip temperature above 75 °C | `hot` | Add air slots; the camera pauses until it cools |
| Vision worker down or out of GPU memory | server: worker health check, timeouts, breaker open | `vision_down` | Start T4; check GPU memory on the diagnostics page |

The child seeing nothing, or a face out of view, is **not** a fault: it's `away` or `no face`.

**Self-test**
- At camera start-up, and on the `camera test` console command or the portal's **Test camera** button:
  probe the sensor, take 3 frames, and check brightness, sharpness and that the frames change.
- The result is shown with the sensor name (e.g. OV3660) and firmware version.

**Who is told, and how**
- **Portal device page:** a camera health card with status, the last error, its fix hint and when it started.
  Parents and admins get one notification per fault per day, not a stream.
- **`/diagnostics/vision`:** live health, fps, worker timings and breaker state.
- **Robot screen (later firmware):** a small "camera off" icon. Mab Cat doesn't announce faults in the middle of a
  lesson, with one exception: for a child who answers by signs, Mab Cat says once "I can't see your signs right now,
  so please tap your answer", and the tap buttons and captions take over (already part of the accessibility profile).
- **Notebook:** if a snapshot fails, Mab Cat asks the child to say, tap or draw the answer on the board instead.
- **Session history:** a `CAMERA_UNAVAILABLE` event (no images), so reports don't read a camera-less lesson as a
  disengaged child.

**Tests (when built)**
- Every existing test passes with no camera configured.
- A full lesson with the camera unplugged has the same decisions and latency as today.
- The camera simulator injects each fault above (no hello, probe error, black, frozen, slow, worker down, timeout).
  For each: the lesson continues, the right status and hint appear, and only one notification is sent.
- A sign-language child with the camera failing gets the tap fallback.

## 5. Phases

| Phase | Deliverable | Tests / acceptance |
|---|---|---|
| V0a | pull source for the HiWonder factory firmware (`/capture`, `/stream`) and the browser webcam, behind a developer setting; **health monitor, circuit breaker and fallback (§4.10)** | unit test with a fake HTTP camera; every fault in §4.10 injected: lesson continues with the same decisions and latency, right status and hint, one notification |
| V0 | camera device + pairing, consents, kind-3 frames, router that drops frames without consent, camera simulator | unit tests: auth, pairing, consent gate, no frame reaches the worker without consent, nothing written to disk |
| V1 | vision worker: face, landmarks, attention, presence; `/diagnostics/vision`; browser webcam mode | worker tests on sample images; latency p95 < 150 ms per frame on the 5080 |
| V2 | expression + activity → learning state (with hysteresis), teacher actions, decision log | scripted sessions: wrong answers + "frustrated" frames → easier step; "away" → pause/resume; writing → no interruption |
| V3 | notebook snapshot → handwriting reader | photos of written digits; existing reader accuracy reported |
| V4 | signs v1, ISL and ASL: numbers, finger-spelling, ~40 classroom signs, `input:"sign"` answers | held-out signer accuracy per sign written to SIGN_EVAL.md; confirmation path below threshold |
| V5 | camera firmware on the HiWonder module (after the pin list) | on hardware: fps and latency, power test, light on only when sending |
| V6 | larger sign vocabularies, signs shown back, eyes follow the child | per-sign evaluation; firmware messages optional |

V0–V4 need no camera hardware; V5 is the only phase blocked on HiWonder.

## 6. Files (planned; for what was actually built see VISION.md §4)

```
mabixai/vision_worker/server.py          GPU service (FastAPI, 127.0.0.1:8020, optional token)
mabixai/vision_worker/models/            loaders for face, landmarks, expression, signs
mabixai/backend/vision/{router,client,state,signs,notebook}.py
mabixai/backend/api/websocket.py         camera role, kind-3 frames, camera_mode / snapshot
mabixai/backend/api/protocol.py          KIND_IMAGE = 3
mabixai/backend/models.py                Device.kind, Device.paired_device_id, Student.consent_camera/affect/sign
mabixai/backend/teaching/teacher.py      affect in the decision context; sign answers
mabixai/backend/teaching/accessibility.py  sign_language setting
mabixai/web-console/                     browser webcam mode, consent switches, vision diagnostics page
mabixai/esp32-firmware/camera_simulator.py
mabixai/tests/test_vision_*.py
docs/mabcat/VISION.md, SIGN_EVAL.md, WEBSOCKET_PROTOCOL.md, API.md
```

## 7. Risks and decisions to make

- **Law.** India's DPDP Act 2023 §9 requires verifiable parental consent for children's data and does not allow
  "tracking or behavioural monitoring of children" except where the rules exempt it. Inferring a child's
  emotions from the face is likely to count. The EU AI Act bans emotion recognition in education. **Get legal advice
  before selling emotion features;** presence, notebook reading and signs are much lower risk.
- **Dataset and model licences.** Many expression datasets (e.g. AffectNet, FER-2013) and some sign datasets are
  research-only. Each model's training data licence must allow commercial use, or the model must be retrained on
  licensed data.
- **Accuracy and fairness.** Expression models are less accurate for children and vary with skin tone and
  lighting. This is why the face never decides alone, results are smoothed, and the diagnostics page exists to measure it.
- **Bandwidth.** Sign mode at 15 fps QVGA JPEG is about 1–2 Mbit/s over home Wi-Fi: fine for one robot.
- **Camera placement.** Signs need hands and upper body in view: an 80° lens about 50–80 cm from the child.

## 8. Needed from the owner

1. HiWonder's pin list or schematic (for V5 only).
2. Agreement to the defaults in §4.2 and §4.7 (all off by default, no images stored, no mood labels in history by
   default).
3. A legal opinion on emotion features before they are offered to customers.
