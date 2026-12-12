"""Voice-first conversation layer: intents, the conversation language, greeting by name, offers and "okay",
pause / continue, interruptions (held step timer, false interruptions), hints and help without giving the
answer away, lesson resume after a disconnect, curiosity mode, standby and the wake phrase, goodbye.

Real: the server, its database, the Pipecat pipeline with Silero VAD, espeak-ng speech in and out.
Faked (clearly): the speech-to-text model (FakeSTT) and, in two tests, the language model.
"""
import json
import os
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from mabixai.backend.api import protocol
from mabixai.backend.conversation import intents, phrases
from mabixai.backend.conversation.language import LanguageManager, evidence, requested_language
from mabixai.backend.conversation.orchestrator import time_of_day
from mabixai.backend.speech.audio import preprocessing as pp
from mabixai.backend.speech.tts import engines
from mabixai.tests import fixtures
from mabixai.tests.test_lessons import lesson_ids, upload
from mabixai.tests.test_mabcat import FakeSTT, espeak, login, publish, recv_spoken, recv_until, ws_auth


# ---------------------------------------------------------------- unit: language
@pytest.mark.parametrize("text,lang", [
    ("Can we speak in Malayalam?", "ml"), ("Please talk in Hindi", "hi"), ("Tamil please", "ta"),
    ("Switch to Kannada", "kn"), ("Teach me in Telugu", "te"), ("Let's speak English", "en"),
    ("നമുക്ക് മലയാളത്തിൽ സംസാരിക്കാമോ?", "ml"), ("മലയാളം മതി", "ml"), ("हिंदी में बात करो", "hi"),
    ("தமிழில் பேசு", "ta"), ("ಕನ್ನಡದಲ್ಲಿ ಮಾತಾಡು", "kn"), ("తెలుగులో మాట్లాడు", "te"),
    ("switch from English to Malayalam", "ml"),
    ("What is rain in Malayalam?", None), ("Can we start the Malayalam lesson?", None), ("Don't speak Hindi", None),
    ("I like Tamil movies and songs a lot", None), ("Photosynthesis എന്താണ്?", None),
])
def test_language_requests(text, lang):
    assert requested_language(text) == lang


def test_language_manager_switches_only_on_clear_evidence():
    m = LanguageManager("en", policy="auto", after=2)
    assert m.observe("What is photosynthesis?") is None
    assert m.observe("Photosynthesis എന്താണ്?") is None and m.active == "en"  # one Malayalam word: no switch
    assert m.observe("ഇല എങ്ങനെയാണ് ഭക്ഷണം ഉണ്ടാക്കുന്നത്?") is None  # one clear sentence: not yet
    sw = m.observe("സൂര്യപ്രകാശം ഇലയ്ക്ക് എന്തിനാണ് വേണ്ടത്?")  # the second one in a row: switch
    assert sw == {"language": "ml", "reason": "spoken 2 sentences in a row", "explicit": False} and m.active == "ml"
    assert m.observe("Can we speak in English?")["language"] == "en" and m.active == "en"
    assert m.observe("Let's speak English")["same"] is True
    m2 = LanguageManager("en", policy="explicit")
    for _ in range(3):
        assert m2.observe("ഇല എങ്ങനെയാണ് ഭക്ഷണം ഉണ്ടാക്കുന്നത്?") is None
    assert m2.active == "en"
    # speech-to-text language: the conversation language unless the audio is clearly another launch language
    assert m.stt_language("ml", 0.93) == "ml" and m.stt_language("ml", 0.5) == "en"
    assert m.stt_language("fr", 0.99) == "en" and m.stt_language(None, None) == "en"
    assert LanguageManager.from_state(m.to_state()).active == "en"
    assert evidence("What is മഴ?") is None


# ---------------------------------------------------------------- unit: intents
@pytest.mark.parametrize("text,kw,intent", [
    ("hello", {}, "greeting"), ("Good morning", {}, "greeting"), ("നമസ്കാരം", {}, "greeting"),
    ("Can we start today's lesson?", {}, "start_learning"), ("I want to learn", {}, "start_learning"),
    ("Can we start mathematics?", {}, "select_subject"), ("നമുക്ക് കണക്ക് പഠിക്കാം", {}, "select_subject"),
    ("गणित पढ़ें?", {}, "select_subject"),
    ("What is photosynthesis?", {}, "ask_question"), ("ഇല എന്താണ്?", {}, "ask_question"),
    ("give me a hint", {}, "request_hint"), ("സൂചന തരാമോ", {}, "request_hint"), ("हिंट दो", {}, "request_hint"),
    ("I don't understand", {"in_lesson": True}, "request_explanation"),
    ("മനസ്സിലായില്ല", {"in_lesson": True}, "request_explanation"),
    ("say it again", {"in_lesson": True}, "repeat_explanation"), ("next", {"in_lesson": True}, "next_step"),
    ("go back", {"in_lesson": True}, "previous_step"), ("stop the lesson", {"in_lesson": True}, "stop_learning"),
    ("wait", {"in_lesson": True}, "pause_learning"), ("ഒരു മിനിറ്റ്", {"in_lesson": True}, "pause_learning"),
    ("continue", {"in_lesson": True}, "resume_learning"), ("let's continue", {"paused": True}, "resume_learning"),
    ("Can we speak in Malayalam?", {}, "change_language"),
    ("bye", {}, "end_session"), ("ബൈ, നാളെ കാണാം", {}, "end_session"),
    ("okay", {"offer": True}, "yes"), ("ശരി", {"offer": True}, "yes"), ("हाँ", {"offer": True}, "yes"),
    ("not now", {"offer": True}, "no"), ("വേണ്ട", {"offer": True}, "no"),
    ("okay", {}, "statement"), ("Plants need sunlight", {}, "statement"),
])
def test_intents(text, kw, intent):
    assert intents.classify(text, **kw)["intent"] == intent


def test_wake_phrase_and_subjects():
    assert intents.strip_wake("Hey Mab Cat, can we start today's lesson?") == (True, "can we start today's lesson")
    assert intents.strip_wake("Mabcat what is rain") == (True, "what is rain")
    assert intents.strip_wake("ഹായ് മാബ് ക്യാറ്റ്")[0] and intents.strip_wake("हे मैब कैट")[0]
    assert intents.strip_wake("What is a cat?") == (False, "What is a cat?")
    assert intents.subject_of("Can we start mathematics?") == "math" and intents.subject_of("science please") == "science"


# ---------------------------------------------------------------- unit: phrases, time, first clause
def test_every_language_has_every_phrase_and_variants_rotate():
    keys = set(phrases.P["en"])
    for lang, table in phrases.P.items():
        assert set(table) == keys, lang
        for k, v in table.items():
            for x in (v if isinstance(v, list) else [v]):
                x.format(name="A", title="T", last="L", next="N", subject="S", list="L", a="a", b="b", q="Q",
                         answer="X", start="S", n=3, letter="c", x="X", right=1, total=2, seq="1, 2", c=3, t=10, p=13, u=2, g=4, s="S", term="T", line="L", w="W", clue="C", wish="Happy Holi",
                             thing="ball", target="red", score=3)
    mem = {}
    said = [phrases.pick("en", "praise", mem, name="Asha") for _ in range(12)]
    assert all(a != b for a, b in zip(said, said[1:]))  # never the same praise twice in a row
    assert phrases.text("ml", "switched") and phrases.text("xx", "bye", name="A").startswith("Bye A")


def test_time_of_day_and_first_clause():
    import datetime as dt
    assert time_of_day(dt.datetime(2026, 1, 1, 8)) == "good_morning"
    assert time_of_day(dt.datetime(2026, 1, 1, 14)) == "good_afternoon"
    assert time_of_day(dt.datetime(2026, 1, 1, 19)) == "good_evening"
    parts = engines.first_clause(["Last time we learned addition, and today we will learn subtraction together.",
                                  "Ready?"])
    assert parts == ["Last time we learned addition,", "and today we will learn subtraction together.", "Ready?"]
    assert engines.first_clause(["Short one.", "Two."]) == ["Short one.", "Two."]


def test_remaining_sentences_after_an_interruption():
    from mabixai.backend.voice.pipecat_session import VoiceSession
    v = VoiceSession.__new__(VoiceSession)
    v.current = {"sentences": ["One.", "Two.", "Three.", "Four."], "ms": [1000, 1000, 1000]}
    v.stream_t0 = None
    assert v.remaining(0) == ["One.", "Two.", "Three.", "Four."]
    assert v.remaining(1500) == ["Two.", "Three.", "Four."]
    assert v.remaining(3200) == ["Four."]  # not synthesised yet


# ---------------------------------------------------------------- the server
@pytest.fixture(scope="module")
def app(tmp_path_factory):
    d = tmp_path_factory.mktemp("conversation")
    from mabixai.backend.main import create_app
    return create_app(mount_studio=False, database_url=f"sqlite:///{d}/conv.db")


@pytest.fixture(scope="module")
def client(app):
    return TestClient(app)


@pytest.fixture(scope="module")
def home(client, tmp_path_factory):
    d = tmp_path_factory.mktemp("conv-docs")
    admin = login(client, "admin@mabix.local", "admin")
    for email, role in (("p@conv.test", "parent"), ("x@conv.test", "parent"), ("t@conv.test", "teacher")):
        client.post("/api/v1/users", headers=admin, json={"email": email, "role": role, "password": "secret-pass"})
    parent, stranger = login(client, "p@conv.test", "secret-pass"), login(client, "x@conv.test", "secret-pass")
    st = client.post("/api/v1/students", headers=parent, json={"display_name": "Asha", "grade": "5", "age": 10,
                                                                "preferred_language": "en"}).json()
    client.put(f"/api/v1/students/{st['id']}/consent", headers=parent, json={"learning": True, "audio": True})
    dev = client.post("/api/v1/devices", headers=parent, json={"device_id": "mabcat-conv", "student_id": st["id"]}).json()
    cur = client.post("/api/v1/curricula", headers=admin, data={"title": "Plants", "subject": "Science", "language": "en"},
                      files=[("files", ("plants.docx", open(fixtures.make_docx(str(d / "plants.docx")), "rb")))]).json()
    for _ in range(150):
        if client.get(f"/api/v1/curricula/{cur['id']}", headers=admin).json()["status"] != "processing":
            break
        time.sleep(0.2)
    publish(client, admin, cur["id"])
    client.post("/api/v1/assignments", headers=admin, params={"student_id": st["id"], "curriculum_id": cur["id"]})
    lib = client.get(f"/api/v1/students/{st['id']}/library", headers=admin).json()
    return {"admin": admin, "parent": parent, "stranger": stranger, "student": st, "token": dev["device_token"],
            "ids": lesson_ids(lib, "Plants")}


def send(ws, **msg):
    ws.send_text(json.dumps(msg))


def said(got):
    return " ".join(g.get("text", "") for g in got if g["type"] in ("teacher_response", "quiz_question"))


def until_said(ws, types=("teacher_response",)):
    return recv_until(ws, set(types))[0]


def open_session(ws, home, **extra):
    assert ws_auth(ws, home["token"])["type"] == "connected"
    send(ws, type="session_start", student_id=home["student"]["id"], tts=False, features=["board", "teach"], **extra)
    started = recv_until(ws, {"session_started"})[0][-1]
    return started, until_said(ws)


def end(ws):
    send(ws, type="session_end")
    recv_until(ws, {"session_ended"})


def test_greeting_by_name_offers_the_next_lesson_and_okay_starts_it(client, home):
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        started, got = open_session(ws, home)
        hello = said(got)
        assert started["language"] == "en" and "Asha" in hello
        assert any(x in hello for x in ("Good morning", "Good afternoon", "Good evening"))
        assert "Photosynthesis" in hello and "worksheet" in hello and got[-1]["offer"] == "choice"
        send(ws, type="student_message", text="Okay", input="voice")
        got = recv_until(ws, {"teach_show"})[0]
        assert got[-1]["lesson_title"] == "Photosynthesis" and got[-1]["step"] == 1
        until_said(ws)
        end(ws)


def test_voice_lesson_start_with_wake_phrase_and_decline(client, home):
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        open_session(ws, home)
        send(ws, type="student_message", text="not now", input="voice")  # to "a lesson or a worksheet?"
        until_said(ws)
        send(ws, type="student_message", text="Hey Mab Cat", input="voice")
        assert "I'm" in said(until_said(ws))
        send(ws, type="student_message", text="Hey Mab Cat, can we start today's lesson?", input="voice")
        got = until_said(ws)
        assert "Of course" in said(got) and "Photosynthesis" in said(got)
        assert not any(g["type"] == "teach_show" for g in got)  # asked first, not started
        send(ws, type="student_message", text="not now")
        reply = said(until_said(ws)).lower()
        assert "learn" in reply or "like" in reply
        send(ws, type="student_message", text="okay")  # the offer was declined: "okay" alone starts nothing
        got = until_said(ws)
        assert not any(g["type"] == "teach_show" for g in got)
        send(ws, type="student_message", text="Can we learn science?")
        got = until_said(ws)
        assert "Photosynthesis" in said(got)
        send(ws, type="student_message", text="yes")
        assert recv_until(ws, {"teach_show"})[0][-1]["lesson_title"] == "Photosynthesis"
        until_said(ws)
        end(ws)


def test_maths_practice_comes_only_from_the_curriculum(client, home):
    """Asha's only curriculum is Plants: no made-up sums (curiosity mode is off), she says so."""
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        open_session(ws, home)
        send(ws, type="student_message", text="Can we start mathematics?")
        got = until_said(ws)
        assert not any(g["type"] == "board_show" for g in got)
        assert "don't have sums to practise" in said(got)
        send(ws, type="student_message", text="Can we do English?")  # not assigned: says which lessons there are
        got = until_said(ws)
        assert "Plants" in said(got) and got[-1]["in_curriculum"] is False
        end(ws)


def test_language_switch_keeps_the_lesson_and_its_step(client, home):
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        open_session(ws, home)
        send(ws, type="start_lesson", node_id=home["ids"]["Photosynthesis"])
        recv_until(ws, {"teach_show"})
        until_said(ws)
        send(ws, type="teach_next", step=1)
        assert recv_until(ws, {"teach_show"})[0][-1]["step"] == 2
        until_said(ws)
        send(ws, type="student_message", text="Can we speak in Malayalam?", input="voice")
        got = recv_until(ws, {"teach_show"})[0]
        changed = next(g for g in got if g["type"] == "language_changed")
        assert changed["language"] == "ml" and changed["native"] == "മലയാളം" and changed["explicit"] is True
        assert "മലയാള" in said(got)  # "ശരി! ഇനി നമുക്ക് മലയാളത്തിൽ സംസാരിക്കാം."
        assert got[-1]["step"] == 2 and got[-1]["language"] == "ml" and got[-1]["lesson_title"] == "Photosynthesis"
        until_said(ws)
        send(ws, type="student_message", text="Can we speak in Malayalam?")  # already
        assert "മലയാള" in said(until_said(ws))
        send(ws, type="student_message", text="English please")
        got = recv_until(ws, {"teach_show"})[0]
        assert next(g for g in got if g["type"] == "language_changed")["language"] == "en" and got[-1]["step"] == 2
        until_said(ws)
        end(ws)


def test_pause_continue_and_the_held_step_timer(client, home):
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        open_session(ws, home)
        send(ws, type="start_lesson", node_id=home["ids"]["Photosynthesis"])
        recv_until(ws, {"teach_show"})
        until_said(ws)
        send(ws, type="student_message", text="wait", input="voice")
        got = until_said(ws)
        assert any(g["type"] == "lesson_paused" for g in got) and "continue" in said(got)
        send(ws, type="teach_next", step=1, auto=True)  # the screen's timer: held
        assert recv_until(ws, {"teach_held"})[0][-1]["reason"] == "paused"
        send(ws, type="student_message", text="continue", input="voice")
        got = recv_until(ws, {"teach_show"})[0]
        assert any(g["type"] == "lesson_resumed" for g in got) and got[-1]["step"] == 1  # the same step again
        until_said(ws)
        send(ws, type="teach_next", step=1, auto=True)  # not paused, but the step's question waits for the child
        assert recv_until(ws, {"teach_held"})[0][-1]["reason"] == "waiting_for_student"
        send(ws, type="teach_next", step=1)  # the child taps next
        assert recv_until(ws, {"teach_show"})[0][-1]["step"] == 2
        until_said(ws)
        end(ws)


def test_interruption_question_then_continue_the_same_step(client, home):
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        open_session(ws, home)
        send(ws, type="start_lesson", node_id=home["ids"]["Photosynthesis"])
        recv_until(ws, {"teach_show"})
        until_said(ws)
        send(ws, type="teach_next", step=1)
        recv_until(ws, {"teach_show"})
        until_said(ws)
        send(ws, type="interrupt", reason="voice")  # the child talks over Mab Cat
        assert recv_until(ws, {"interrupt_ack"})[0][-1]["reason"] == "voice"
        send(ws, type="teach_next", step=2, auto=True)
        assert recv_until(ws, {"teach_held"})[0][-1]["reason"] == "interrupted"
        send(ws, type="student_message", text="What is chlorophyll?", input="voice")
        got = until_said(ws)
        got += until_said(ws)
        # answered, then back to the same step's own question (the lesson does not move on)
        assert "pigment" in said(got).lower() and "back to our question" in said(got)
        assert got[-1].get("waiting_for_student") is True and not any(g["type"] == "teach_show" for g in got)
        send(ws, type="student_message", text="Photosynthesis", input="voice")  # the step's own question answered
        got = recv_until(ws, {"teach_show"})[0]
        assert got[-1]["step"] == 3  # only now on to the next step
        until_said(ws)
        end(ws)


def quiz(ws, home):
    send(ws, type="start_lesson", node_id=home["ids"]["Photosynthesis"])
    show = recv_until(ws, {"teach_show"})[0][-1]
    until_said(ws)
    for step in range(1, show["total"] + 1):
        send(ws, type="teach_next", step=step)
    return recv_until(ws, {"quiz_question"})[0][-1]


def test_hints_on_request_and_no_answer_given_away(client, home):
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        open_session(ws, home)
        q = quiz(ws, home)
        send(ws, type="student_message", text="Give me a hint", input="voice")
        got = until_said(ws)
        assert got[-1].get("support") == "hint" and not any(g["type"] == "answer_evaluation" for g in got)
        send(ws, type="student_message", text="I don't understand", input="voice")
        got = until_said(ws, ("quiz_question",))
        assert "another way" in said(got) and got[-1]["question_index"] == q["question_index"] and got[-1]["silent"]
        send(ws, type="student_answer", text="something wrong entirely")
        got = recv_until(ws, {"answer_evaluation"})[0]
        assert got[-1]["correct"] is False and got[-1]["support"] == "hint" and got[-1]["attempt"] == 1
        end(ws)


def test_lesson_resumes_after_a_disconnect(client, home, monkeypatch):
    from mabixai.backend.conversation import orchestrator
    monkeypatch.setattr(orchestrator, "REJOIN_MINUTES", 0)  # back after a long time: she offers to continue
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        open_session(ws, home)
        send(ws, type="start_lesson", node_id=home["ids"]["Parts of a Leaf"])
        recv_until(ws, {"teach_show"})
        until_said(ws)
        send(ws, type="teach_next", step=1)
        assert recv_until(ws, {"teach_show"})[0][-1]["step"] == 2
        until_said(ws)
    # the connection dropped (no session_end): the next session offers to continue
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        _, got = open_session(ws, home)
        assert "Parts of a Leaf" in said(got) and "continue" in said(got)
        send(ws, type="student_message", text="yes please", input="voice")
        got = recv_until(ws, {"teach_show"})[0]
        upd = next(g for g in got if g["type"] == "lesson_update")
        assert upd["step"] == "resumed" and got[-1]["lesson_title"] == "Parts of a Leaf" and got[-1]["step"] == 2
        until_said(ws)
        end(ws)
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:  # ended properly: nothing to resume
        _, got = open_session(ws, home)
        assert "stopped in the middle" not in said(got)
        end(ws)


def test_a_quick_reconnect_goes_on_with_no_new_greeting(client, home):
    """The robot's Wi-Fi drops in the middle of a lesson or worksheet and it connects again: no "Hi Asha!" and
    no introduction again - the same step (or question) comes back."""
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        open_session(ws, home)
        send(ws, type="start_lesson", node_id=home["ids"]["Parts of a Leaf"])
        recv_until(ws, {"teach_show"})
        until_said(ws)
        send(ws, type="teach_next", step=1)
        assert recv_until(ws, {"teach_show"})[0][-1]["step"] == 2
        until_said(ws)
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        _, got = open_session(ws, home)
        assert "Asha" not in said(got) and "continue" not in said(got) and "going to learn" not in said(got)
        upd = [g for g in got if g["type"] == "lesson_update"]
        assert upd and upd[-1]["step"] == "resumed"
        shown = [g for g in got if g["type"] == "teach_show"]
        assert shown and shown[-1]["step"] == 2 and shown[-1]["lesson_title"] == "Parts of a Leaf"
        end(ws)


def test_goodbye_ends_the_session(client, home):
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        open_session(ws, home)
        send(ws, type="student_message", text="Bye Mab Cat", input="voice")
        got = recv_until(ws, {"session_ended"})[0]
        assert "Asha" in said(got) and got[-1]["summary"] is not None


def test_curiosity_mode_is_off_by_default_and_only_parents_or_teachers_switch_it(client, home, monkeypatch):
    sid = home["student"]["id"]
    assert client.put(f"/api/v1/students/{sid}/curiosity", headers=home["stranger"], json={"enabled": True}).status_code == 404
    from mabixai.backend.teaching import llm
    monkeypatch.setattr(llm, "available", lambda: True)
    monkeypatch.setattr(llm, "model_name", lambda: "fake-llm")
    prompts = []

    def fake(messages, retries=1):
        prompts.append(messages)
        if "CURIOSITY MODE" in messages[0]["content"]:
            return {"text": "Volcanoes are mountains that let out hot melted rock."}
        if "Curriculum excerpts" in messages[-1]["content"]:
            return {"text": "That is not in your lessons yet.", "in_curriculum": False, "used_sources": []}
        return {"steps": []}
    monkeypatch.setattr(llm, "chat_json", fake)
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        open_session(ws, home)
        send(ws, type="student_message", text="Why do volcanoes erupt?")
        got = until_said(ws)
        assert got[-1]["in_curriculum"] is False and got[-1]["mode"] == "curriculum" and "melted" not in said(got)
        r = client.put(f"/api/v1/students/{sid}/curiosity", headers=home["parent"], json={"enabled": True})
        assert r.status_code == 200 and r.json()["curiosity_mode"] is True
        send(ws, type="student_message", text="Why do volcanoes erupt?")
        got = until_said(ws)
        assert got[-1]["mode"] == "curiosity" and got[-1]["in_curriculum"] is False
        assert said(got).startswith("That's not in your lessons") and "melted rock" in said(got)
        assert "Conversation language: English" in prompts[-1][0]["content"]
        end(ws)
    client.put(f"/api/v1/students/{sid}/curiosity", headers=home["parent"], json={"enabled": False})
    audit = client.get("/api/v1/audit", headers=home["admin"]).json()
    rows = audit if isinstance(audit, list) else audit.get("items", audit.get("logs", []))
    assert any(r.get("action") == "student.curiosity" for r in rows)


# ---------------------------------------------------------------- the voice pipeline (Pipecat + Silero VAD)
@pytest.fixture()
def fake_stt():
    from mabixai.backend.speech import router as rmod
    old = rmod.get_router()
    r = rmod.SpeechRouter(providers=[], routes={"*": "test-stt"})
    fake = FakeSTT([])
    r.register(fake)
    rmod.set_router(r)
    yield fake
    rmod.set_router(old)


def utterance(text="What is photosynthesis?"):
    a, sr = espeak(text, "en-us")
    gap = np.zeros(sr, dtype=np.float32)
    x = pp.resample(np.concatenate([gap[: sr // 2], a, gap, gap]), sr, 16000)
    return pp.float_to_pcm16(x + np.random.default_rng(2).normal(0, 0.003, len(x)).astype(np.float32))


def speak_into(ws, pcm, start_seq=0):
    for seq, i in enumerate(range(0, len(pcm), 3200)):
        ws.send_bytes(protocol.pack(protocol.KIND_MIC, 1, start_seq + seq, pcm[i:i + 3200]))
    ws.send_text(json.dumps({"type": "speech_ended"}))
    return start_seq + len(pcm) // 3200 + 1


def voice_session(ws, home):
    assert ws_auth(ws, home["token"])["type"] == "connected"
    send(ws, type="session_start", student_id=home["student"]["id"], tts_sample_rate=16000)
    recv_until(ws, {"session_started"})
    recv_spoken(ws)
    send(ws, type="audio_start", sample_rate=16000, channels=1, audio_format="pcm_s16le", language="auto", stream_id=1)
    recv_until(ws, {"audio_ready"})


def test_standby_answers_only_the_wake_phrase(client, home, fake_stt):
    pcm = utterance()
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        voice_session(ws, home)
        send(ws, type="standby", on=True)
        recv_until(ws, {"standby"})
        fake_stt.texts = ["What is photosynthesis?"]
        seq = speak_into(ws, pcm)
        got = recv_until(ws, {"standby_ignored"})[0]
        assert not any(g["type"] in ("final_transcript", "student_transcript", "speech_detected") for g in got)
        fake_stt.texts = ["Hey Mab Cat, what is photosynthesis?"]
        speak_into(ws, pcm, seq)
        got = recv_until(ws, {"student_transcript"})[0]
        assert any(g["type"] == "wake" for g in got)
        got, frames = recv_spoken(ws)
        assert "sunlight" in said(got).lower() and frames
        end(ws)


def test_false_interruption_resumes_the_unsaid_sentences(client, home, fake_stt):
    text = " ".join(f"This is sentence number {i} about plants and sunlight." for i in range(12))
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        voice_session(ws, home)
        send(ws, type="tts_request", text=text, language="en")
        recv_until(ws, {"tts_sentence"})
        recv_until(ws, {"tts_sentence"})
        send(ws, type="interrupt", reason="voice", played_ms=0)
        got = recv_until(ws, {"interrupt_ack"})[0]
        assert got[-1]["unsaid_sentences"] >= 10
        fake_stt.texts = ["hmm"]  # a cough, not words
        speak_into(ws, utterance("hmm"))
        got = recv_until(ws, {"speech_resumed"})[0]
        assert not any(g["type"] == "student_transcript" for g in got)
        got, _ = recv_spoken(ws)
        first = next(g for g in got if g["type"] == "tts_sentence")
        assert first["text"].startswith("This is sentence number 0")
        end(ws)


def test_her_own_voice_is_not_answered(client, home, fake_stt):
    """A false barge-in sends her own words back from the robot's microphone: they are not answered as
    the child's, and she goes on where she stopped."""
    text = " ".join(f"This is sentence number {i} about plants and sunlight." for i in range(12))
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        voice_session(ws, home)
        send(ws, type="tts_request", text=text, language="en")
        recv_until(ws, {"tts_sentence"})
        recv_until(ws, {"tts_sentence"})
        send(ws, type="interrupt", reason="voice", played_ms=0)
        recv_until(ws, {"interrupt_ack"})
        fake_stt.texts = ["This is sentence number one about plants and sunlight"]  # her echo, as heard
        speak_into(ws, utterance())
        got = recv_until(ws, {"speech_resumed"})[0]
        assert any(g.get("status") == "own_voice_ignored" for g in got)
        assert not any(g["type"] == "student_transcript" for g in got)
        recv_spoken(ws)
        end(ws)


def test_own_voice_check_keeps_the_childs_answers():
    from mabixai.backend.conversation.self_echo import SelfEcho
    e = SelfEcho()
    e.spoke("Great try! What is seven plus five?", now=100)
    assert e.is_echo("what is seven plus five", now=103)
    assert not e.is_echo("seven plus five is twelve", now=103)  # her words and a new one: an answer
    assert not e.is_echo("seven plus five", now=200)  # long after she finished
    assert not e.is_echo("five", now=101) and not e.is_echo("seven plus", now=101)  # short: always the child
    assert not e.is_echo("I think the answer is twelve", now=103)
    e.spoke("ഇലകൾ സൂര്യപ്രകാശം ഉപയോഗിച്ച് ഭക്ഷണം ഉണ്ടാക്കുന്നു.", now=300)
    assert e.is_echo("ഇലകൾ സൂര്യപ്രകാശം ഉപയോഗിച്ച് ഭക്ഷണം", now=303)
    assert not e.is_echo("എനിക്ക് മനസ്സിലായില്ല ടീച്ചർ", now=303)


def test_latency_is_reported_with_the_speech(client, home, fake_stt):
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        voice_session(ws, home)
        fake_stt.texts = ["What is photosynthesis?"]
        speak_into(ws, utterance())
        recv_until(ws, {"student_transcript"})
        got, _ = recv_spoken(ws)
        first = next(g for g in got if g["type"] == "tts_sentence")
        assert first["latency"]["first_audio_ms"] >= 0 and first["latency"]["since_speech_end_ms"] > 0
        end(ws)


def test_sessions_start_in_english_and_switch_only_when_asked(client, home):
    """A student whose profile says Malayalam still starts in English; speaking Malayalam does not switch
    her by default (policy "explicit"), asking does."""
    st = client.post("/api/v1/students", headers=home["parent"], json={"display_name": "Meera", "grade": "5", "age": 10,
                                                                       "preferred_language": "ml"}).json()
    client.put(f"/api/v1/students/{st['id']}/consent", headers=home["parent"], json={"learning": True, "audio": True})
    dev = client.post("/api/v1/devices", headers=home["parent"], json={"device_id": "mabcat-conv-ml",
                                                                      "student_id": st["id"]}).json()
    with client.websocket_connect("/ws/mabcat/mabcat-conv-ml") as ws:
        started, got = open_session(ws, {"token": dev["device_token"], "student": st})
        assert started["language"] == "en" and started["language_switch"] == "explicit"
        assert "Meera" in said(got) and all(g.get("language", "en") == "en" for g in got if g["type"] == "teacher_response")
        end(ws)
    m = LanguageManager("en")
    assert m.policy == "explicit"
    for _ in range(3):
        assert m.observe("ഇല എങ്ങനെയാണ് ഭക്ഷണം ഉണ്ടാക്കുന്നത്?") is None
    assert m.active == "en" and m.stt_language("ml", 0.93) == "ml"  # she still understands Malayalam
    assert m.observe("നമുക്ക് മലയാളത്തിൽ സംസാരിക്കാമോ?")["language"] == "ml" and m.active == "ml"


def test_free_time_friendly_talk_and_feelings(client, home):
    """Outside a lesson Mab Cat just talks: how are you, festival wishes, thanks, school news, sad days."""
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        open_session(ws, home)
        send(ws, type="student_message", text="not now", input="voice")
        until_said(ws)
        send(ws, type="student_message", text="Mab Cat, how are you?", input="voice")
        reply = said(until_said(ws))
        assert "Asha" in reply and ("How are you" in reply or "How about you" in reply)
        send(ws, type="student_message", text="I'm good", input="voice")  # her answer to "How are you?"
        assert said(until_said(ws)) and True
        send(ws, type="student_message", text="Happy Christmas Mab Cat!", input="voice")
        got = until_said(ws)
        assert "Happy Christmas" in said(got) and not any(g["type"] == "teach_show" for g in got)
        send(ws, type="student_message", text="my teacher scolded me today", input="voice")
        got = until_said(ws)
        assert "sorry" in said(got).lower() or "hard" in said(got).lower()
        assert got[-1]["emotion"] == "empathetic" and not any(g["type"] == "teach_show" for g in got)
        end(ws)


def test_child_saying_someone_hurt_them_is_heard_and_recorded(client, home):
    from mabixai.backend import db as dbm
    from mabixai.backend.models import TeachingEvent
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        started, _ = open_session(ws, home)
        send(ws, type="student_message", text="a boy hit me at school", input="voice")
        reply = said(until_said(ws))
        assert "not your fault" in reply and "grown-up" in reply
        end(ws)
    with dbm.session_scope() as s:
        ev = s.query(TeachingEvent).filter_by(session_id=started["session_id"], event_type="WELLBEING_CONCERN").all()
        assert len(ev) == 1 and ev[0].data == {"kind": "hurt_or_bullied"}
