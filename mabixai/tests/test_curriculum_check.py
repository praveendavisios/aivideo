"""python -m mabixai.backend.curriculum.check: shows why a curriculum is not on a robot, and assigns it."""
import pytest

from mabixai.backend import db as dbm
from mabixai.backend.curriculum import check
from mabixai.backend.models import Assignment, Curriculum, Device, Student, User


@pytest.fixture()
def db(tmp_path):
    dbm.configure(f"sqlite:///{tmp_path}/c.db")
    with dbm.session_scope() as s:
        u = User(email="t@x.test", role="teacher", password_hash="-")
        s.add(u)
        s.flush()
        st = Student(parent_id=u.id, display_name="Anu", grade="2")
        s.add(st)
        s.flush()
        s.add(Device(id="mabcat-001", owner_id=u.id, token_hash="-", student_id=st.id))
        s.add(Curriculum(owner_id=u.id, title="Grade 2 Maths", subject="Maths", status="ready"))
        s.add(Curriculum(owner_id=u.id, title="Science", status="failed", error="no text in the PDF"))
        s.add(Curriculum(owner_id=u.id, title="English", status="processing"))
    with dbm.session_scope() as s:
        yield s


def test_report_says_why(db, capsys):
    check.report(db)
    out = capsys.readouterr().out
    assert "[ready] 'Grade 2 Maths'" in out and "could not be read: no text in the PDF" in out
    assert "still being read" in out and "mabcat-001 -> teaches Anu" in out and "assigned: nothing" in out


def test_assign_to_the_robots_student(db, capsys):
    check.assign(db, "maths", "mabcat-001")
    check.assign(db, "maths", "mabcat-001")  # twice: still one assignment
    db.flush()
    assert len(db.query(Assignment).all()) == 1
    with pytest.raises(SystemExit, match="is failed"):
        check.assign(db, "science", "mabcat-001")
    with pytest.raises(SystemExit, match="No robot"):
        check.assign(db, "maths", "mabcat-999")
    check.report(db)
    assert "assigned: 'Grade 2 Maths'" in capsys.readouterr().out
