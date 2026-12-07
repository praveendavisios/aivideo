# Mab Cat voice-first audit

Audit of the voice path before the "voice-first conversational teacher" work, on branch
`claude/friendly-bardeen-44kfct` (aivideo `32ab8fc`, mabcat `b670a95`), 6 December 2026. Each line says what
the code really does today, with the file it lives in. "Measured" results are listed separately at the end
(server, browser, PC simulator, robot); nothing here was measured on the physical robot.

## 1. What exists and works

| Area | What the code does | Where |
|---|---|---|
| Hands-free listening (robot) | `autolisten always` is the default: the microphone opens after every reply and stays open; after 2 minutes with nobody talking the robot rests and needs a **tap** to wake | `firmware/main/mc_app.c` (`LISTEN_IDLE_MS`, `utterance_done`, `go_ready("Resting - tap me to talk")`) |
| Audio capture | 16 kHz, two microphones averaged to mono, 100 ms frames, 8-frame queue, frames dropped (and counted) when the network is slow | `mc_audio.c` `mic_task`, `mic_tx_task` |
| Voice activity / end of turn | Server-side Silero VAD in Pipecat; the turn ends after 1.2 s of silence (`MABCAT_VAD_STOP_SECS`) | `voice/pipecat_session.py`, `config.py` |
| Speech-to-text routing | Per language: faster-whisper (en), IndicConformer (ml, hi, ta, kn, te); the language comes from the client's hint, else faster-whisper's audio language ID if loaded, else the profile | `speech/router.py`, `speech/session_manager.py`, `speech/language/detection.py` |
| Text-to-speech | Sentence by sentence; each sentence's language from its script; Kokoro (en), Indic Parler-TTS (Indian languages), espeak-ng fallback; synthesis runs ahead of playback because frames are sent as soon as they are made | `speech/tts/engines.py`, `MabCatTTS` |
| Playback on the robot | 1 MB PSRAM buffer, 300 ms pre-buffer, frames of an older `stream_id` dropped, flush on stop | `mc_audio.c` `play_task`, `mc_audio_play_push` |
| Barge-in by touch | Tapping Mab Cat (or an answer) while she speaks stops playback, sends `interrupt` and listens | `mc_app.c` `on_tap` |
| Barge-in on the server | If the client streams the microphone while she speaks, Silero VAD speech start sends `stop_speaking` and a Pipecat `InterruptionFrame`, which ends the TTS stream with `interrupted: true` | `TeacherBridge`, `ClientAudioOut` |
| Teaching from assigned curricula only | Lessons, chat answers and the lesson library use only assigned, in-force curricula | `teaching/teacher.py`, `teaching/student_engine.py` |
| Spoken lesson control | Short commands in six languages: next, back, repeat, stop; "teach me about …", "next lesson"; "let's do maths" | `teaching/lesson_board.py` (`intent`, `wants_lesson`), `board/math_practice.py` |

## 2. Gaps found

| # | Requirement | What is missing or wrong today |
|---|---|---|
| G1 | No buttons for normal use | After 2 idle minutes the robot needs a tap. No wake phrase. |
| G2 | Full-duplex barge-in on the robot | The robot is half duplex: the microphone stream is off while she speaks. Voice barge-in (`bargein on`, off by default) only compares loudness with a learned echo ratio; there is no echo canceller, so loud speech or a near child is needed and false stops are possible. |
| G3 | TTS cancellation | Pipecat cancels the remaining sentences, but the sentence being synthesised finishes in its thread (output dropped). Acceptable; noted. |
| G4 | Resume after an interruption | Nothing records what was interrupted. After the question is answered the robot's lesson timer moves to the **next** step, so the rest of the interrupted step is lost. A false interruption (a cough) loses the rest of her sentence. |
| G5 | Language switching by voice | None. The session language is fixed at `session_start` (robot `lang` setting or the profile). A Malayalam request while the session is English is transcribed by faster-whisper as English. There is no `language_changed` message. |
| G6 | One foreign word must not switch | Replies follow the script of each sentence and the model is told "reply in the language the child used", so the reply language can flip from one utterance to the next. |
| G7 | Conversation intents | Missing: greeting, select subject ("can we start mathematics?"), pause / resume, hint, explain again, change language, end session, and yes/no confirmation of an offer ("Shall we learn subtraction?" "Okay"). |
| G8 | Greeting and memory | The greeting is fixed ("Hi Asha! I'm Mab Cat. What would you like to learn today?"): no time of day, no last lesson, no offer of the next one. |
| G9 | Answer policy | A wrong second answer (or a second "I don't know") reveals the answer, in lessons and on the math board. |
| G10 | Curiosity mode | Not built. Off-curriculum questions get "not in your lessons" (correct for curriculum mode). |
| G11 | Lesson recovery after a disconnect | A reconnect starts a new session: the lesson and its step are lost; only the "next unfinished lesson" survives. |
| G12 | Repetitive phrases | Praise is picked at random from a short list; "Hi Asha!" opens every lesson. |
| G13 | Latency numbers | No measurement of first-audio latency or end-of-turn delay exists. |

## 3. Wake word on the ESP32-S3 (G1)

- **ESP-SR WakeNet** runs on the ESP32-S3 with PSRAM, but it only ships Espressif's own wake words. A custom
  "Hey Mab Cat" model has to be made by Espressif's wake-word customisation service; it cannot be trained
  in this repository.
- **MultiNet** (speech commands defined as text) could recognise "hey mab cat" as a command, but it is meant to
  run after a wake word, and running it all the time costs CPU on the core that also feeds Wi-Fi and audio.
- This board drives an 800×480 RGB panel from PSRAM; ESP-SR's front end also uses PSRAM. Whether both fit in
  PSRAM bandwidth without screen flicker can only be measured on the board.
- Flash has room: the 3.9 MB `storage` partition is unused and could hold an ESP-SR model partition.

**Chosen for now (works without new models):** the robot keeps a cheap on-device voice gate in standby
(level against a learned noise floor, 300 ms of pre-roll). Only while someone is talking does it send audio, and
the server only checks that audio for the wake phrase ("Mab Cat", "hey Mab Cat", in the six languages'
scripts). Standby audio is never stored, never shown and never sent to the teacher. ESP-SR stays the next
step once a custom wake word exists; the gate then simply runs after WakeNet.

## 4. Plan (incremental, existing components kept)

1. Server: `ConversationLanguageManager` (explicit switch phrases in six languages; switching on reliable
   evidence only; STT route, reply language, voice and lesson language change together; `language_changed`).
2. Server: `ConversationOrchestrator` in front of `TeacherEngine` (intents, greeting by name with the last
   lesson, subject and lesson selection with confirmation, pause / resume, end session). The model may label
   an unclear sentence; it never changes lesson state.
3. Server: answer scaffolding (hint, explain again on the board, simpler question, solve together),
   curiosity mode (off by default, switched by a parent or teacher, announced, separate context).
4. Server: interruption controller (what was interrupted, false-interruption recovery, resume the step after
   a question), first-clause TTS for a faster first sound, latency measurements.
5. Server: lesson resume after a reconnect.
6. Robot: standby with the voice gate and server wake phrase; an adaptive echo canceller (NLMS on the
   playback signal, which shares the I2S clock with the microphones) in front of the barge-in detector; voice
   barge-in on by default; `language_changed` on screen.
7. Tests on the server, in the browser console and in the PC simulator; the robot list for the physical test.

## 5. Status after the work (details and test results in `VOICE_FIRST.md`)

| # | Status |
|---|---|
| G1 | Built: standby with an on-robot voice gate and the server-side wake phrase ("Hey Mab Cat"); a tap still works. Not tested on the robot. No wake-word model on the robot (needs an ESP-SR custom model). |
| G2 | Built: echo canceller (bulk delay + 256-tap NLMS, double-talk freeze) in front of the barge-in detector; voice barge-in on by default. Host-tested with simulated voices; not tested on the robot. The microphone stream to the server stays half duplex. |
| G3 | Unchanged (acceptable): the sentence being synthesised finishes, its audio is dropped. |
| G4 | Built and tested (server): unheard sentences kept from `played_ms`; false interruption repeats them; the lesson step waits for "continue". |
| G5 | Built and tested (server, browser): `language_changed`; STT route, replies, voice and lesson language change together. |
| G6 | Built and tested: one foreign word never switches; automatic switching needs two utterances with confident audio language ID. |
| G7 | Built and tested: all listed intents in six languages, offers answered with yes/no. |
| G8 | Built and tested: greeting by name, time of day, last lesson and the next one; phrase variants never repeat back to back. |
| G9 | Built and tested: hint → explain another way + easier question → solve together → the child says it back (lessons and math board). |
| G10 | Built and tested: curiosity mode, off by default, per student, by parent / teacher / admin, announced, separate context. |
| G11 | Built and tested: a lesson dropped by a disconnect is offered again with its step for 12 hours. |
| G12 | Built: varied phrases; native-speaker review of the Indian-language phrases still needed. |
| G13 | Built: TTS latency benchmark and live latency on each reply. Parler (Malayalam) not measured here. |
