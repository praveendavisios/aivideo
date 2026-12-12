# Camera vision (built: steps 1–3, and camera interactions)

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
| Modes | `off` outside a lesson or without consent (frames are dropped unread) · `presence` 3 fps (camera consent only: is a face there, fingers and gestures) · `affect` 3 fps (cues consent; the learning state is still read once a second) · `sign` 12 fps (signs consent; when the child's profile has ISL/ASL, or hands are raised for a second, back 20 s after the hands go down; with cues consent an expression reading every 12th frame) · `test` (self-test). The server tells the camera with `camera_mode`. |
| Health | Faults with a fix hint each: offline, sensor_error, capture_error, dark, overexposed, frozen, blurry, slow, power (brown-out), hot, vision_down. Shown on the portal's camera card and `/diagnostics/vision`; one notification a day per fault; `CAMERA_UNAVAILABLE` in the lesson's history once. |
| Self-test | Three pictures checked for none at all, broken, frozen, dark, bright, blurry. Portal **Test camera** button or `POST /devices/{id}/camera/test`. Test pictures are measured, never analysed. |
| Vision worker | Separate process and venv (`mabixai/vision_worker`, port 8020). MediaPipe Face Landmarker (with blendshapes) and Hand Landmarker on the CPU. Returns labels only: faces, face_box, looking (screen/down/away), cues (smile, surprise, puzzled, upset, sad, neutral), hands, hands_up, fingers, gesture, hand_shapes, writing; in game modes colours and shape. `POST /objects` (show and tell, one picture): object names and scores. |
| Learning state | `engaged`, `present`, `writing`, `confused`, `frustrated`, `distracted`, `away`, from a 10 s window. **A face never decides alone**: frustrated needs the upset cue and 2+ wrong answers or "I don't know"s in two minutes; confused needs the puzzled cue and at least one. A new state must hold two readings in a row. Older than 10 s → no state. |
| Teacher | Confused or frustrated: the bare hint is skipped (the same gentler path as "I don't know"); frustrated also starts with "That's okay! Let's go slowly…". It never changes what is right, the curriculum, or the answer. The decision log records only `camera_gentler: true/false`, never the state's name. |
| Debug | Start T1 with `MABCAT_VISION_DEBUG=1` to print one line per reading in the terminal: mode, faces, looking, writing, the puzzled and upset scores, face width, recent wrong answers and the state. No picture, nothing stored. |
| Live reading | The Teaching console shows a **Camera** badge in its header during a lesson (engaged, here, writing, confused, struggling, distracted, away, or the camera fault), from `vision_state`. Admins see the same in Diagnostics → Camera vision (Reading column). Never on the robot, never said to the child, not kept in history. |
| Reactions | Out of the picture 10 s: `SESSION_PAUSED` (reason child_away) and "{name}, please come a little closer so I can see you!". Back: "Welcome back!" and `SESSION_RESUMED`. Too far (face narrower than 8% of the picture, about 1.1 m with the 80° lens) for 4 s: "{name}, please come a little closer so I can see you!", at most once a minute. Looking away or doing something else for 10 s, during the lesson or a question: "{name}, please concentrate. Let's look at this together!", at most once a minute. A camera fault while the child is signing: once, "I can't see your signs right now, so please tap your answer on the screen." All in six languages. |
| Fingers | A question whose answer is a whole number 1–10 is waiting (a lesson question, a step's sum, the maths board): the same number of fingers held up to the camera (wrist in the upper ¾ of the picture), hand still, for 1.5 s is the answer, exactly as if typed (input `fingers`). Fingers counted on the desk while working it out are not an answer. Two hands count up to 10. After 8 s on such a question, twice a session at most: "You can also show me the answer with your fingers!" |
| Gestures | Thumbs up / down held 0.6 s: "yes" / "no" when Mab Cat asked something (an offer, "Are you ready?", the board's "Did you write 7?"); otherwise a thumbs up gets "Thumbs up to you too!" (once in 45 s). **Raised hand**: a hand above the chin (any number of fingers), held still for 1 s: Mab Cat stops talking, says "Yes, {name}? What would you like to ask?" and listens (once in 15 s). While a number is waited for, only a hand above the head is a question (fingers at face height are the answer). It works in sign mode too, except for a child whose profile signs (ISL/ASL). A wave (open hand, two turns in 2.5 s): "Hello, {name}! I see you waving!", or "bye" on the lesson's done screen. |
| Notebook | "Check my notebook" / "look at my homework": "Hold your notebook up to my camera…", one picture 3.5 s later (a pushing camera is asked for 640 px for it), the digit reader on the middle of the page (dark ink on light paper, one line, up to 3 digits). Sure enough (≥ 0.5): the answer to the waiting question, or "I can see 12 in your notebook!". Otherwise: "I could not read that…". The picture is read in memory and dropped. |
| Show and tell | "What is this?" (not while a question waits, only with the camera): "Show me! Hold it up…", one picture, the object detector (COCO, 80 things) and the image classifier (ImageNet, 1000) on the worker: "That is an apple!" (sure) or "I think that is…" (0.3–0.5), else "Can you tell me?". When today's lesson has a sentence naming it, she says that sentence too. Classifier guesses that are really a hand (Band Aid, mitten…) are ignored. Names are in English. |
| Games | **Free time only, syllabus first**: in a lesson she says "Let's finish our lesson first, then we can play!"; with a syllabus assigned and no lesson finished in this session, "Lessons first, then games!". Then "Let's play a colour game" / "shape game" / "finger game": five rounds. Colour: something red, blue, green, yellow, orange, purple or pink filling at least 10% of the middle of the picture (skin colours never count). Shape: a circle, square, triangle or rectangle held up or drawn on paper. Fingers: "Show me 3 fingers!". Two readings in a row count; a hint at 15 s, the next one at 30 s; "You got 4 out of 5!". "Stop" ends it; a lesson starting ends it. A colour-blind child gets the shape game instead. The worker is asked for colours and shapes (`+game` modes) only during a game. |
| Light and distance | A dark picture for 5 s: "It is a bit dark. Can you switch on the light, please?" (once in 3 minutes). A face wider than 42% of the picture for 4 s (sitting too close): "{name}, please sit back a little. It is better for your eyes!" (once in 2 minutes). |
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
mabixai/backend/vision/manager.py    one Camera per robot: sources, modes, lesson loop, reactions, snapshot
mabixai/backend/vision/interact.py   fingers, thumbs, raised hand, wave, too close, the games, show-and-tell names (pure)
mabixai/backend/board/handwriting.py read_image: a number on a notebook page
mabixai/backend/api/camera.py        camera socket, health card, self-test, diagnostics, hooks
mabixai/vision_worker/               cues.py (pure: + fingers, gestures), looks.py (colours, shapes; numpy), analyzer.py
                                     (MediaPipe: face, hands, object detector, image classifier), server.py, download_models.py
```

Hooks from the teaching socket (`websocket.py`) start and stop the camera in the background and cannot raise.

## 5. Tests (run, not assumed)

- `mabixai/tests/test_vision_units.py` (15): quality on generated pictures, breaker, worker down, every fault with a fake clock, self-test, learning state (hysteresis, freshness, away, distracted, writing, presence only), cue functions, a pull source served by a local HTTP server, the teacher skipping the bare hint.
- `mabixai/tests/test_vision.py` (9): pairing rules, a camera cannot teach, consents (default off, who, audit, dependencies), modes follow consent (no frame read without it), sign mode from raised hands, away → welcome back with history events, the worker down mid-lesson (lesson goes on, `CAMERA_UNAVAILABLE`, one notification), no camera at all, self-test over the socket, health card, diagnostics, sensor fault, a wrong frame kind, the browser webcam for the owner only.
- `mabixai/tests/test_camera_interact.py` (23): fingers (held, moving, on the desk, not asked, hints), thumbs, a raised hand, a wave, too close, the three games (rounds, hint, skip, score, stop), show-and-tell names, the voice commands in English and Malayalam, finger counting and gestures on synthetic hand landmarks, colours and shapes on drawn pictures, numbers on simulated notebook pages.
- `test_vision.py` also (6): fingers answer the maths board, "check my notebook" answers it from a page picture, notebook without the camera, show and tell ("That is an apple!"), the colour game by voice found and stopped, too dark.
- The vision worker was run for real (MediaPipe 1.3.0, Python 3.12, CPU) on MediaPipe's sample pictures: a smiling portrait → 1 face, looking at the screen, smile 0.95; hand pictures → 1 hand; pointing up → 1 finger, "point"; an open hand → 5, "open"; a thumbs-up photo → "thumbs_up"; a burger photo → detector "sandwich" 0.70, classifier "cheeseburger" 0.99 (said: burger); a cat photo → detector "dog" 0.67 (wrong), classifier "Egyptian cat" 0.25. 40–55 ms a picture, objects about 190 ms. A broken JPEG → 422, an unknown mode → 400.
- Not tested: real children's fingers at the robot's camera angle, real handwriting on a real notebook, real objects held up, a real camera module on the socket (the camera firmware is not written yet: it waits for the pin list), a child, and accuracy of any cue.

## 6. Known limitations (read before relying on it)

- **The cue weights are a first guess.** They have not been checked against children's faces, Indian children in
  particular, or the camera's angle in the cat's head. Until they are, treat cues as weak; the answer-based rule is
  what keeps them from doing harm. Calibrate with consenting adults first.
- **Sign language is not recognised yet.** Sign mode switches on, raises the frame rate and finds the hands; the
  ISL/ASL vocabulary classifier is a later phase (VISION_PLAN.md §4.6). Children who sign still answer by tapping.
- Head direction comes from landmark ratios, not a calibrated head pose; a camera mounted well above the screen
  reads "looking at the screen" as slightly down.
- Show and tell knows the 80 COCO things and 1000 ImageNet classes: common toys, fruit and animals, but not most
  school objects (an eraser, a leaf, a protractor) and it guessed a cat as a dog in testing. It says "I think" below
  0.5 and asks the child below 0.3. Object names are English in every language.
- The notebook reader reads digits only (no letters, no working-out), one line, from the middle of the page.
- The shape reading can see a shape in a busy background (a cat's ear read as a triangle in testing); a game needs two
  readings in a row.
- Legal: emotion recognition in education is prohibited in the EU (AI Act, Art. 5(1)(f)); in India the DPDP Act
  §9 covers children's data. Get legal advice before use outside your own home, and keep the cues consent off where
  it is not allowed.
- Model licences: the MediaPipe models are Apache-2.0. Emotion datasets such as AffectNet and FER are research-only;
  none is used here.
