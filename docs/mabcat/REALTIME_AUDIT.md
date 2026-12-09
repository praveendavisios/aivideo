# Real-time teaching: audit and optimisation

Scope: the spec "Existing architecture optimisation for smooth real-time AI teaching" (phases 1–12).
Rule followed: keep what works, fix only real gaps, keep the robot firmware compatible.

## 1. What already existed (audited, kept)

| Spec phase | Already in place | Where |
|---|---|---|
| Conversation state machine | 15 stages (GREETING … LESSON_COMPLETED, INTERRUPTED, PAUSED); every move checked against `TRANSITIONS`, illegal moves logged and counted, strict mode in tests; the stage history is kept in the session | `teaching/stages.py`, CONVERSATION_CONTROLLER.md |
| Listening without a button | Robot: continuous listening with VAD, wake phrase in standby ("Hey Mab Cat"); server: Pipecat pipeline with Silero VAD and end-of-turn wait | firmware `mc_audio.c`, `voice/pipecat_session.py`, VOICE_FIRST.md |
| Echo-aware listening | Robot: acoustic echo canceller while she speaks; server: `SelfEcho` drops transcripts that are her own words | firmware `mc_aec.c`, `conversation/self_echo.py` |
| Barge-in | Voice or touch interrupt stops TTS at once, the unsaid sentences are remembered; a false interruption (no words within 2.5 s) resumes where she stopped | `api/websocket.py` `_note_interrupt`, `_on_no_speech` |
| Stale audio | Every TTS stream has its own `stream_id`; frames carry stream id and sequence; a cancelled stream ends with `tts_audio_end {interrupted: true}`; the robot plays only frames of the current stream | `api/protocol.py`, firmware `mc_audio.c` (`mc_audio_play_push`) |
| Fast first audio | Reply split at the first clause; TTS streams sentence by sentence; first-audio latency already reported per reply | `voice/pipecat_session.py` |
| Heartbeat / reconnect / resume | `heartbeat` → `heartbeat_ack`, server closes after 3 missed beats; robot reconnects automatically (3 s, ping timeout 25 s); a lesson resumes at the same step (quick rejoin: no new greeting; after `MABCAT_REJOIN_MINUTES`: offers to continue) | `api/websocket.py`, `conversation/orchestrator.py` |
| Curriculum-correct answers | Structured-first hybrid RAG, topic-bound context package, answers checked by `math_eval`, never revealed before the child tries | CURRICULUM_TEACHING.md, LEARNING_HISTORY.md |

## 2. Gaps found and fixed now

| Gap | Fix | Code | Test |
|---|---|---|---|
| No turn id: replies could not be tied to the child's turn | Each child message / final transcript starts a turn (`t_…`); every reply carries `turn_id` | `realtime.Tracker.begin`, `websocket.py` | `test_realtime.py::test_every_message_has_an_envelope…` |
| No message id / sequence on JSON messages | Envelope added to **every** JSON message: `seq`, `message_id`, `ts`, `turn_id` (additive: old clients and the firmware ignore unknown keys) | `Conn.send` → `realtime.stamp` | same; `test_mabcat.py::test_robot_commands_and_heartbeat` |
| A resent message (after a reconnect) was answered twice | Client `message_id` deduplicated (last 256 per connection) | `realtime.Tracker.duplicate` | same |
| Latency only for voice first audio, not per stage | Per turn: `stt_ms` (speech end → transcript), `first_text_ms`, `first_audio_ms`, `total_ms`; barge-in time; p50/p95/max | `realtime.py` | `test_turn_latency_and_barge_in_are_measured` |
| No diagnostics view | `GET /api/v1/diagnostics/realtime` (developer, admin): stage latencies, barge-in, curriculum search time (from `rag_retrieval_logs`), live robots/sessions/pipelines, counters; no child's words or names | `api/websocket.py` | `test_diagnostics_endpoint_is_for_developers_and_admins` |
| Teaching decisions and retrieval not auditable | Teaching events, decision log, retrieval log | LEARNING_HISTORY.md | `test_history.py` |

Dashboard page: **MabCat Robotic AI → Real-time diagnostics** (`/diagnostics`, admin), refreshes every 5 s.

## 3. Envelope mapping to the spec

| Spec field | Our field |
|---|---|
| session_id | `session_id` (on session messages) |
| conversation_id | `session_id` (one conversation per teaching session) |
| turn_id | `turn_id` |
| message_id | `message_id` (`<connection>-<seq>`) |
| event_type | `type` |
| timestamp | `ts` (epoch seconds) |
| sequence_number | `seq` (JSON) and the binary frame header's sequence (audio) |
| payload | the message's own fields (kept flat so the firmware parses them unchanged) |

## 4. Not done (honest list)

- **Measured on real hardware**: none of these numbers come from the robot here. Run a lesson on the robot, then
  open `/api/v1/diagnostics/realtime` to see the real STT / first-audio / barge-in times.
- **LLM first token**: the teacher's reply is produced whole by the teaching engine (curriculum text, no free
  generation for lessons); `first_text_ms` covers it. A per-token stream to the robot is not built.
- **Speculative STT / partial-transcript replies**: not built (correctness first: answers are marked on the final words).
- **Firmware use of `turn_id`** to drop late replies of an old turn: not built; the firmware already drops stale
  audio by `stream_id`.
