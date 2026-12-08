"""Pipecat voice pipeline for one teaching connection (the robot or the teaching console).

One VoiceSession per teaching WebSocket, created at session_start. The wire protocol does not change
(docs/mabcat/WEBSOCKET_PROTOCOL.md): the robot firmware and the consoles keep working as they are.

    microphone ("MC" frames) ──► InputAudioRawFrame, 16 kHz mono
      VADProcessor(SileroVADAnalyzer)   Pipecat: when the child starts / stops talking
      MabCatSTT(SegmentedSTTService)    Pipecat base; each utterance goes to the STT router
                                        (IndicConformer for ml/hi/ta/kn, faster-whisper for en)
      TeacherBridge                     events to the client; transcript -> AI teacher (TeacherEngine:
                                        lessons, quizzes, consent, usage limits); barge-in
      MabCatTTS(TTSService)             Pipecat base; each sentence -> Kokoro (en) or Indic Parler-TTS
                                        (hi ml ta kn), language picked per sentence from its script
      ClientAudioOut                    TTS frames -> tts_audio_start / tts_sentence / "MC" frames / tts_audio_end

Interruptions are Pipecat InterruptionFrames: the child speaking over Mab Cat (VAD) or an "interrupt"
message cancels the sentence being synthesised and ends the stream with "interrupted": true.
"""
import asyncio
import logging
import time
from dataclasses import dataclass

import numpy as np
from pipecat.audio.vad.silero import SileroVADAnalyzer
from pipecat.audio.vad.vad_analyzer import VADParams
from pipecat.frames.frames import (CancelFrame, DataFrame, EndFrame, ErrorFrame, InputAudioRawFrame,
                                   InterruptionFrame, StartFrame, TranscriptionFrame, TTSAudioRawFrame,
                                   TTSSpeakFrame, TTSStartedFrame, TTSStoppedFrame, VADUserStartedSpeakingFrame,
                                   VADUserStoppedSpeakingFrame)
from pipecat.pipeline.pipeline import Pipeline
from pipecat.pipeline.worker import PipelineParams, PipelineWorker
from pipecat.processors.audio.vad_processor import VADProcessor
from pipecat.processors.frame_processor import FrameDirection, FrameProcessor
from pipecat.services.settings import STTSettings, TTSSettings
from pipecat.services.stt_service import SegmentedSTTService
from pipecat.services.tts_service import TTSService
from pipecat.workers.runner import WorkerRunner

from ..api import protocol
from ..config import settings
from ..conversation.intents import strip_wake
from ..speech.audio import preprocessing as pp
from ..speech.session_manager import transcribe_utterance
from ..speech.tts import engines

log = logging.getLogger("mabcat.voice")
TTS_FRAME_BYTES = 4096  # 128 ms at 16 kHz, as before
PREBUFFER_MS = 300      # the robot buffers this much before it starts playing
NOISE_WORDS = {"", "uh", "um", "hmm", "hm", "mm", "mmm", "ah", "oh", "huh", "ha", "eh", "uhh", "umm"}


@dataclass
class SentenceFrame(DataFrame):
    """Which sentence is about to play, in which language and voice (captions on the robot)."""
    text: str = ""
    language: str = "en"
    engine: str = ""
    voice: str | None = None
    approximate: bool = False


class MabCatSTT(SegmentedSTTService):
    """Pipecat segmented STT on top of MabixAI's speech router (one transcript per VAD segment)."""

    def __init__(self, voice, **kwargs):
        super().__init__(sample_rate=16000, audio_passthrough=False,
                         settings=STTSettings(model=None, language=None), **kwargs)  # our router picks both
        self.voice = voice

    @property
    def wants_wav_segments(self):
        return False  # the router takes raw PCM

    @property
    def segment_sample_rate(self):
        return 16000

    async def run_stt(self, audio: bytes):
        v = self.voice
        v.utt_n += 1
        uid = f"{v.id}-u{v.utt_n}"
        samples = pp.pcm_to_float(audio, "pcm_s16le", 1)
        if v.standby:  # resting: only the wake phrase counts; nothing is stored, shown or taught from
            event = await transcribe_utterance(samples, session_id=v.id, uid=uid, language=v.stt_language,
                                               student=v.student, provider=v.provider, emit=None,
                                               choose=v.choose_language, store=False)
            woke = bool(event and strip_wake(event["text"])[0])
            if not woke:
                await v.emit({"type": "standby_ignored", "session_id": v.id, "utterance_id": uid})
                return
            v.standby = False
            await v.emit({"type": "wake", "session_id": v.id, "utterance_id": uid})
        else:
            event = await transcribe_utterance(samples, session_id=v.id, uid=uid, language=v.stt_language,
                                               student=v.student, provider=v.provider, emit=v.emit,
                                               choose=v.choose_language)
        if event is None or event["text"].strip().lower().strip(".,!?") in NOISE_WORDS:
            if v.on_no_speech:
                v.spawn(v.on_no_speech())  # nothing was said: maybe a false interruption
            if event is None:
                return
        await v.emit(event)
        if event["text"] and event["text"].strip().lower().strip(".,!?") not in NOISE_WORDS:
            yield TranscriptionFrame(text=event["text"], user_id=v.student_id or "", timestamp=str(time.time()),
                                     result=event)


class TeacherBridge(FrameProcessor):
    """Client events for the child's turn, the hand-off to the AI teacher, and barge-in."""

    def __init__(self, voice, **kwargs):
        super().__init__(**kwargs)
        self.voice = voice

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        v = self.voice
        if isinstance(frame, VADUserStartedSpeakingFrame):
            if not v.standby:
                await v.emit({"type": "speech_detected", "session_id": v.id, "utterance_id": f"{v.id}-u{v.utt_n + 1}"})
            if v.robot_speaking:  # the child talks over Mab Cat: stop talking and listen
                v.robot_speaking = False
                await v.emit({"type": "stop_speaking", "session_id": v.id, "reason": "student_interrupted"})
                await self.broadcast_interruption()
                if v.on_interrupt:
                    v.spawn(v.on_interrupt("voice"))
        elif isinstance(frame, VADUserStoppedSpeakingFrame):
            v.speech_end_t = time.perf_counter()
            if not v.standby:
                await v.emit({"type": "processing_status", "session_id": v.id, "status": "transcribing"})
        elif isinstance(frame, TranscriptionFrame):
            if v.on_final and frame.result:
                v.spawn(v.on_final(frame.result))  # the teacher runs beside the pipeline; its reply comes back via speak()
            return  # transcripts stop here
        await self.push_frame(frame, direction)


class MabCatTTS(TTSService):
    """Pipecat TTS service speaking each sentence with the engine languages.py picks for it."""

    def __init__(self, voice, **kwargs):
        super().__init__(push_start_frame=True, push_stop_frames=True, stop_frame_timeout_s=0.5,
                         settings=TTSSettings(model=None, voice=None, language=None), **kwargs)
        self.voice = voice

    def can_generate_metrics(self):
        return False

    async def run_tts(self, text, context_id):
        v = self.voice
        parts = engines.first_clause(engines.sentences(text))  # a short first piece: she starts talking sooner
        v.current = {"sentences": parts, "ms": [], "text_t": time.perf_counter(), "first_ms": None}
        for sentence in parts:
            lang = engines.sentence_language(sentence, v.language)
            try:
                part = await asyncio.to_thread(engines.synth, sentence, lang, None, None, v.speed)
            except engines.TTSUnavailable as exc:
                yield ErrorFrame(error=str(exc))
                return
            v.current["ms"].append(len(part["pcm"]) / 2 / part["sample_rate"] * 1000)
            if v.current["first_ms"] is None:
                v.current["first_ms"] = round((time.perf_counter() - v.current["text_t"]) * 1000)
            yield SentenceFrame(text=sentence, language=part["language"], engine=part["engine"],
                                voice=part["voice"], approximate=part["approximate"])
            yield TTSAudioRawFrame(audio=part["pcm"], sample_rate=part["sample_rate"], num_channels=1,
                                   context_id=context_id)


class ClientAudioOut(FrameProcessor):
    """End of the pipeline: speech -> the robot/console protocol (JSON events + binary "MC" frames)."""

    def __init__(self, voice, **kwargs):
        super().__init__(**kwargs)
        self.voice = voice
        self.stream = None
        self.seq = 0
        self.pending = b""
        self.first = False

    async def _start(self):
        v = self.voice
        v.conn.tts_stream += 1
        self.stream, self.seq, self.pending = v.conn.tts_stream, 0, b""
        self.first = True
        v.stream_t0 = time.time()
        await v.conn.send({"type": "tts_audio_start", "stream_id": self.stream, "format": "pcm_s16le",
                           "sample_rate": v.out_rate, "channels": 1, "engine": "pipecat",
                           "session_id": v.conn.session_id})
        await v.conn.send({"type": "robot_expression", "expression": "speaking"})
        v.robot_speaking = True

    async def _send_pcm(self, pcm, flush=False):
        self.pending += pcm
        while len(self.pending) >= TTS_FRAME_BYTES or (flush and self.pending):
            chunk, self.pending = self.pending[:TTS_FRAME_BYTES], self.pending[TTS_FRAME_BYTES:]
            await self.voice.conn.send(protocol.pack(protocol.KIND_TTS, self.stream, self.seq, chunk))
            self.seq += 1

    async def _end(self, interrupted=False):
        if self.stream is None:
            return
        if not interrupted:
            await self._send_pcm(b"", flush=True)
        msg = {"type": "tts_audio_end", "stream_id": self.stream, "frames": self.seq}
        if interrupted:
            msg["interrupted"] = True
        await self.voice.conn.send(msg)
        self.stream, self.pending = None, b""

    async def process_frame(self, frame, direction):
        await super().process_frame(frame, direction)
        v = self.voice
        if isinstance(frame, TTSStartedFrame):
            await self._end()
            await self._start()
        elif isinstance(frame, SentenceFrame):
            if self.stream is None:
                await self._start()
            msg = {"type": "tts_sentence", "stream_id": self.stream, "text": frame.text, "language": frame.language,
                   "engine": frame.engine, "voice": frame.voice, "approximate": frame.approximate}
            if self.first:  # the first sound of this reply: how long it took
                self.first = False
                latency = {}
                if v.current and v.current.get("first_ms") is not None:
                    latency["first_audio_ms"] = v.current["first_ms"]  # teacher text -> first audio synthesised
                if v.speech_end_t:  # child stopped talking -> first audio (end of turn + STT + teacher + TTS)
                    latency["since_speech_end_ms"] = round((time.perf_counter() - v.speech_end_t) * 1000)
                    v.speech_end_t = None
                if latency:
                    msg["latency"] = latency
                    v.latencies.append(latency)
            await v.conn.send(msg)
        elif isinstance(frame, TTSAudioRawFrame):
            if self.stream is None:
                await self._start()
            pcm = frame.audio
            if frame.sample_rate != v.out_rate:
                pcm = pp.float_to_pcm16(pp.resample(pp.pcm_to_float(pcm), frame.sample_rate, v.out_rate))
            await self._send_pcm(pcm)
        elif isinstance(frame, TTSStoppedFrame):
            await self._end()
        elif isinstance(frame, InterruptionFrame):
            await self._end(interrupted=True)
        elif isinstance(frame, ErrorFrame):
            await v.conn.send({"type": "tts_error", "stream_id": self.stream, "message": frame.error})
            await self._end()
        if not isinstance(frame, (TTSAudioRawFrame, SentenceFrame)):
            await self.push_frame(frame, direction)


class VoiceSession:
    """Owns the Pipecat pipeline of one teaching connection. All methods are called from the WebSocket task."""

    def __init__(self, conn, student, *, language="auto", on_final=None, emit=None, provider=None):
        self.conn = conn
        self.student = student
        self.student_id = getattr(student, "id", None)
        self.id = f"aud_{conn.session_id or 'x'}"
        self.language = (language or "en").split("-")[0] if language and language != "auto" else (
            getattr(student, "preferred_language", None) or "en")
        self.stt_language = language or "auto"
        self.provider = provider
        self.on_final = on_final
        self.emit = emit or conn.send
        self.out_rate = conn.tts_rate
        self.robot_speaking = False
        self.standby = False        # resting: only the wake phrase is listened for
        self.choose_language = None # LanguageManager.stt_language: which language to transcribe in
        self.on_interrupt = None    # async (reason, played_ms=None): the child talked over Mab Cat
        self.on_no_speech = None    # async (): an utterance with no words (cough, noise)
        self.current = None         # what is being said: sentences and their lengths (ms)
        self.stream_t0 = None       # when the current speech stream started (wall clock)
        self.speech_end_t = None    # when the child last stopped talking (for latency)
        self.latencies = []         # first-audio latencies of this session (reported in stats)
        self.utt_n = 0
        self.last_seq = -1
        from ..teaching import accessibility  # a slower voice, a longer wait for a child who needs it
        acc = accessibility.effective(student) if student is not None else accessibility.BASE
        self.speed = float(acc.get("speech_rate", 1.0))
        self.listen_factor = 1.8 if acc.get("listen_longer") else 1.0
        self.dropped = 0
        self.bytes_in = 0
        self.started = time.time()
        self.worker = None
        self.runner_task = None
        self.tasks = set()
        self.patient = False        # a question waits: longer pauses allowed (set_patience)
        self.vad_analyzer = None

    # ------------------------------------------------------------ lifecycle
    async def start(self):
        self.vad_analyzer = SileroVADAnalyzer(params=self._vad_params())
        vad = VADProcessor(vad_analyzer=self.vad_analyzer, audio_idle_timeout=1.0)
        self.tts = MabCatTTS(self)
        pipeline = Pipeline([vad, MabCatSTT(self), TeacherBridge(self), self.tts, ClientAudioOut(self)])
        self.worker = PipelineWorker(
            pipeline, params=PipelineParams(audio_in_sample_rate=16000, audio_out_sample_rate=self.out_rate),
            idle_timeout_secs=None, cancel_on_idle_timeout=False, enable_rtvi=False, check_dangling_tasks=False,
            enable_turn_tracking=False)
        started = asyncio.Event()

        @self.worker.event_handler("on_pipeline_started")
        async def _started(worker, frame):
            started.set()

        runner = WorkerRunner(handle_sigint=False)
        await runner.add_workers(self.worker)
        self.runner_task = asyncio.create_task(runner.run())
        await asyncio.wait_for(started.wait(), timeout=20)
        return self

    def _vad_params(self):
        return VADParams(stop_secs=self.stop_secs, confidence=settings.VAD_CONFIDENCE, min_volume=settings.VAD_MIN_VOLUME)

    @property
    def stop_secs(self):
        base = settings.VAD_THINK_SECS if getattr(self, "patient", False) else settings.VAD_STOP_SECS
        return base * getattr(self, "listen_factor", 1.0)

    def set_patience(self, on):
        """A question is waiting: give the child time to think mid-sentence ("seven... and then... eight")."""
        on = bool(on)
        if on == getattr(self, "patient", False):
            return
        self.patient = on
        if getattr(self, "vad_analyzer", None) is not None:
            self.vad_analyzer.set_params(self._vad_params())

    async def stop(self):
        for t in list(self.tasks):
            t.cancel()
        if self.worker:
            try:
                await self.worker.cancel(reason="session closed")
            except Exception:
                log.exception("pipeline cancel failed")
        if self.runner_task:
            try:
                await asyncio.wait_for(self.runner_task, timeout=5)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                self.runner_task.cancel()
        self.worker = None

    def spawn(self, coro):
        t = asyncio.create_task(coro)
        self.tasks.add(t)
        t.add_done_callback(self.tasks.discard)
        t.add_done_callback(lambda task: task.cancelled() or not task.exception() or
                            log.error("teacher hand-off failed", exc_info=task.exception()))
        return t

    # ------------------------------------------------------------ input
    def check_sequence(self, seq):
        if seq is None:
            return True
        seq = int(seq)
        if seq <= self.last_seq:
            self.dropped += 1
            return False
        self.last_seq = seq
        return True

    async def feed(self, data: bytes, seq=None, *, sample_rate=16000, channels=1, audio_format="pcm_s16le"):
        """Microphone audio from the client (any supported format/rate; converted to 16 kHz mono)."""
        if not self.worker or not self.check_sequence(seq):
            return
        self.bytes_in += len(data)
        x = pp.to_standard(pp.pcm_to_float(data, audio_format, channels), sample_rate)
        await self.worker.queue_frame(InputAudioRawFrame(audio=pp.float_to_pcm16(x), sample_rate=16000,
                                                         num_channels=1))

    async def speech_ended(self):
        """The client says the child finished (push-to-talk released): close the turn now."""
        if self.worker:
            silence = bytes(int(16000 * 0.1) * 2)
            for _ in range(int(self.stop_secs * 10) + 2):
                await self.worker.queue_frame(InputAudioRawFrame(audio=silence, sample_rate=16000, num_channels=1))

    def set_language(self, language):
        if language and language != "auto":
            self.language = language.split("-")[0]

    # ------------------------------------------------------------ output
    async def speak(self, text, language=None):
        """Teacher text -> speech through the pipeline (sentence-streamed, interruptible)."""
        if not self.worker or not text.strip():
            return
        self.set_language(language)
        await self.worker.queue_frame(TTSSpeakFrame(text=text, append_to_context=False))

    async def interrupt(self):
        """Stop speaking now (the client asked, e.g. the child tapped the robot)."""
        self.robot_speaking = False
        if self.worker:
            await self.worker.queue_frame(InterruptionFrame())

    def remaining(self, played_ms=None):
        """The sentences not yet heard when she was interrupted: from the one being played. played_ms is what
        the robot reports; without it, the time since the stream started minus the robot's pre-buffer."""
        cur = self.current
        if not cur or not cur.get("sentences"):
            return []
        if played_ms is None:
            if not self.stream_t0:
                return list(cur["sentences"])
            played_ms = (time.time() - self.stream_t0) * 1000 - PREBUFFER_MS
        end = 0.0
        for i, ms in enumerate(cur["ms"]):
            end += ms
            if end > float(played_ms):
                return list(cur["sentences"][i:])
        return list(cur["sentences"][len(cur["ms"]):])  # not synthesised yet

    def stats(self):
        return {"session_id": self.id, "seconds": round(time.time() - self.started, 1), "bytes": self.bytes_in,
                "utterances": self.utt_n, "dropped_chunks": self.dropped, "vad": "silero (pipecat)",
                "latency": self.latencies[-20:]}


def available():
    """True if Pipecat and its Silero VAD can be used here."""
    try:
        import onnxruntime  # noqa: F401  (Silero VAD)
        import pipecat  # noqa: F401
        return True
    except ImportError:
        return False
