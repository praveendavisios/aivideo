"""A little friendly talk before learning: the first time, Mab Cat introduces herself and asks what the child likes;
later, "Good morning! How are you today?". Then "a lesson or a worksheet?". The child can skip it at any time."""
import pytest

from mabixai.backend.conversation import intents
from mabixai.tests.test_conversation import app, client, end, home, said, send, until_said  # noqa: F401
from mabixai.tests.test_mabcat import recv_until, ws_auth


@pytest.fixture(autouse=True)
def talk(monkeypatch):
    monkeypatch.setenv("MABCAT_SMALL_TALK", "1")


def start(ws, home):
    assert ws_auth(ws, home["token"])["type"] == "connected"
    send(ws, type="session_start", student_id=home["student"]["id"], tts=False, features=["board", "teach"])
    recv_until(ws, {"session_started"})
    return until_said(ws)


def test_feelings_are_read_in_every_language():
    assert intents.feeling("I'm fine, thank you") == "good" and intents.feeling("not good today") == "bad"
    assert intents.feeling("I am tired") == "bad" and intents.feeling("Good morning!") is None
    assert intents.feeling("എനിക്ക് സുഖമാണ്") == "good" and intents.feeling("मैं थक गया") == "bad"
    assert intents.feeling("நான் நன்றாக இருக்கிறேன்") == "good" and intents.feeling("ನಾನು ಚೆನ್ನಾಗಿದ್ದೀನಿ") == "good"
    assert intents.feeling("బాగాలేదు") == "bad" and intents.ASK_ABOUT_YOU.search("and how are you?")


def test_first_time_she_introduces_herself_then_how_are_you_then_the_lesson(client, home):
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        got = start(ws, home)
        hello = said(got)
        assert "I'm Mab Cat" in hello and "Asha" in hello and "What do you like to do" in hello
        assert got[-1]["offer"] == "chat" and "Photosynthesis" not in hello  # no lesson yet: talk first
        send(ws, type="student_message", text="I like drawing cats", input="voice")
        got = until_said(ws)
        assert got[-1]["offer"] == "chat" and "?" in said(got) and not any(g["type"] == "teach_show" for g in got)
        send(ws, type="student_message", text="I'm good! How are you?", input="voice")
        got = until_said(ws)
        text = said(got)
        assert "feeling great" in text and "Asha" in text  # answered her question too
        assert "Photosynthesis" in text and "worksheet" in text and got[-1]["offer"] == "choice"
        send(ws, type="student_message", text="worksheet", input="voice")  # the usual choice works after the talk
        got = recv_until(ws, {"teach_show"})[0]
        assert got[-1]["lesson_title"] == "Photosynthesis"
        until_said(ws)
        end(ws)


def test_next_time_good_morning_how_are_you_and_a_kind_word_when_tired(client, home):
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        got = start(ws, home)
        hello = said(got)
        assert "I'm Mab Cat" not in hello and any(x in hello for x in ("Good morning", "Good afternoon", "Good evening"))
        assert any(q in hello for q in ("How are you", "How was your day")) and got[-1]["offer"] == "chat"
        send(ws, type="student_message", text="I am a bit tired", input="voice")
        got = until_said(ws)
        assert any(w in said(got) for w in ("sorry", "here with you")) and got[-1]["emotion"] == "empathetic"
        end(ws)


def test_the_child_can_skip_the_talk(client, home):
    with client.websocket_connect("/ws/mabcat/mabcat-conv") as ws:
        start(ws, home)
        send(ws, type="student_message", text="Let's start the lesson", input="voice")
        got = recv_until(ws, {"teach_show"})[0]
        assert got[-1]["type"] == "teach_show"
        until_said(ws)
        end(ws)
