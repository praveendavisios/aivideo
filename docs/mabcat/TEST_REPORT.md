# Test report — MabixAI RoboCat backend (first iteration)

Build environment: cloud Linux container, Python 3.13, **no GPU, no Ollama, Hugging Face blocked**,
no Docker daemon. Real speech for tests was synthesised with espeak-ng (en, ml, hi, ta, kn).

## Automated tests — `pytest mabixai/tests tests` → **47 passed**

24 RoboCat integration tests + the 23 existing video-studio tests (studio unchanged and still mounted).

| Area | What ran for real | Result |
|---|---|---|
| Auth & roles | login, bearer tokens, admin-only user creation, 401/403 | ✅ |
| Student isolation | other parent → 404; teacher sees only class members, read-only; consent only by parent | ✅ |
| Devices | token shown once, stored hashed, auth by first message, wrong token rejected | ✅ |
| Curriculum extraction | **real** PDF (text), **scanned PDF (Tesseract OCR)**, DOCX (heading styles), PPTX (slides) | ✅ same chapter→topic tree from every format, subject "Science" and grade "5" detected |
| Structuring | objectives, definitions, examples, activities, Q&A pairs with page refs | ✅ |
| RAG | BM25 hits carry filename + page; OCR'd text is searchable; unrelated query returns nothing | ✅ |
| Upload validation | wrong extension 415, spoofed content 422, size limit | ✅ |
| Lesson plans | offline plan from document content; teacher edit + approve; robot teaches the approved version | ✅ |
| Teaching loop (WebSocket) | consent gate → session → lesson intro → question → wrong answer (hint, answer not revealed) → question instead of answer (helped, re-asked) → correct → "I don't know" ×2 (gentle reveal) → barge-in answer → completion 2/3 → summary → progress saved | ✅ |
| Grounded chat | answer cites the document; off-curriculum question → "couldn't find that", `in_curriculum:false` | ✅ |
| LLM mode | with a faked LLM: `[S#]` excerpts in the prompt, sources mapped back, language "Malayalam mixed with English" passed | ✅ (real Ollama not tested) |
| TTS streaming | espeak-ng → per-sentence PCM → binary `MC` frames → `tts_audio_start/end`, interruption | ✅ |
| Audio socket | **48 kHz stereo** PCM in binary frames → downmix/resample → WebRTC VAD → 2 utterances; duplicate frame dropped; finals forwarded to the teacher; base64 JSON chunks; voice-consent gate | ✅ STT *model* replaced by a test provider |
| Router | ml→IndicConformer, en→faster-whisper, auto never picks IndicConformer, cloud only when enabled, fallback recorded, clear error when nothing works | ✅ |
| Code-switching | all examples from the spec (ml-en, en-ml, hi, ta, kn) | ✅ |
| Benchmark tool | WER/CER maths, run on a synthetic manifest, JSON + Markdown report | ✅ |
| Usage limits, robot commands, heartbeat, erasure + audit | | ✅ |
| Video material | creates a Short-Answer job in the existing studio queue | ✅ (render needs the GPU) |

## Board (math practice) — `pytest mabixai/tests/test_board.py` → 15 passed (whole suite: 64 passed)

| Area | What ran for real | Result |
|---|---|---|
| Problems | levels 1–4 give correct sums/differences in range; level from grade or age; adaptive level up/down | ✅ |
| Mab Cat's writing | every glyph stays inside its box; the expression fits left of the answer box; hint dots never overlap each other, the box or the buttons (all problems up to 10) | ✅ |
| Handwriting reader | simulated child strokes (random slant, size, wobble, joins): single digits ≥ 95 % right, two-digit answers, back-to-front digits detected as mirrored | ✅ model: MNIST test 99.4 %, synthetic finger digits 99.9 %; about 10–17 ms per answer on CPU |
| Judging | correct / wrong → hint → answer shown / mirrored → model digit / unsure → "Did you write 7?" / unreadable | ✅ |
| Full socket round | "let's do maths" → board_show → correct answer by handwriting → wrong by text → hint → right by text → "I'm done" → summary 2/2; the answers appear in the session summary | ✅ |
| Old firmware | without `features:["board"]` the round continues by voice (next question spoken after each result) | ✅ |
| Bad input | too many strokes/points, wrong board_id, garbage points → `bad_strokes` / `board_not_open` | ✅ |
| Browser console (Playwright) | board opens over the robot, problem animates, mouse-written 18 read as 18 (99.6 %), ✓, next problem automatically after speech; wrong answer → ✗ + crossed-out dots hint; ✕ closes and the face comes back. No page errors | ✅ |

## Live tests (uvicorn on TCP)

* External Python `websockets` client (behaves like the firmware): full lesson over the network,
  2/3 correct, summary returned; TTS first audio frame ≈ 40 ms after the reply (1.1 s cold first call, espeak).
* `device_simulator.py`: greeting + grounded answer received, TTS saved to WAV.
* Real-time speech stream (100 ms frames, real-time pacing): speech detected at 0.18 s, utterance 2.64 s,
  language routed; transcription failed **as expected** with the honest error
  "Whisper model could not be loaded: 403 Forbidden" (Hugging Face blocked here).
* Browser (Chromium, Playwright): portal (teacher upload view, tree, plan generation, flashcards, RAG search;
  parent progress), teaching console (connect, chat, lesson, quiz answer, robot expression), **browser
  microphone** via a fake audio device → server VAD detected speech; speech console compare (WER/CER).
  No page errors.

## Not tested / incomplete

| Item | Status | Needs |
|---|---|---|
| faster-whisper, IndicConformer, OpenAI STT accuracy & latency | code complete, **never run against a model** | GPU PC + real recordings → run the benchmark |
| Malayalam-English mixed **speech** recognition quality | text-level code-switching verified only | benchmark with real children's recordings (with consent) |
| Kokoro TTS (kokoro-onnx) | ✅ real model, English and Hindi, on CPU | listening test on the robot speaker |
| Indic Parler-TTS (hi/ml/ta/kn) | service written; client, voices and fallback tested against a fake service; **model never run** | GPU PC with Hugging Face access → run the service, listen, measure latency |
| Pipecat voice pipeline | ✅ greeting, child speech → Silero VAD → STT (fake) → teacher → voice, interruption, classic fallback (`tests/test_voice_pipecat.py`) | test with the real robot microphone |
| Silero VAD, spectral noise reduction | optional, not installed | `pip install silero-vad noisereduce` |
| Real LLM (Ollama/OpenAI/Gemini) teaching quality | code paths tested with a fake | Ollama on the GPU PC |
| Illustration / video generation for lessons | wired to the studio GPU pipeline, not run | GPU |
| PostgreSQL | SQLAlchemy models portable, not run | run tests with `DATABASE_URL=postgresql+psycopg://…` |
| Docker image | written, not built | Docker + NVIDIA Container Toolkit |
| ESP32-S3 firmware | protocol, hardware notes and reference simulator only | Phase 6 |
| Transcript retention purge job | setting exists, job not implemented | next iteration |
| Multi-worker deployment | per-process WebSocket hub | Redis pub/sub before `--workers > 1` |
| Rate limiting beyond login | not implemented | reverse proxy limits for now |

**Not production-ready**: the speech models, LLM teaching quality, firmware and Docker image have not
been verified end to end. The backend, protocol, curriculum pipeline and consoles are ready for testing on
the GPU machine.

## Camera vision, steps 1–3 (2026-12-11) — `pytest mabixai/tests` → **384 passed, 1 skipped**

24 new tests (`test_vision_units.py` 15, `test_vision.py` 9); every earlier test still passes. Also run for
real, outside pytest: the vision worker (MediaPipe 1.3.0, Python 3.12, CPU) on MediaPipe's sample photos
(40–55 ms a picture), and a full lesson with the server pulling pictures from a local stand-in for the HiWonder
`/capture` URL through the real worker (state "engaged", no faults, camera back to `off` after the lesson).
Browser check of the portal (consents, pairing, health card, Test camera), the students page (sign language
picker) and /diagnostics (vision panel): no page errors. Not tested: a real camera module on the socket (its
firmware is not written yet), accuracy of the cues on children. Details: VISION.md §5–6.
