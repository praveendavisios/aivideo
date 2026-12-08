"""What will each robot teach? Curricula, students, robots and assignments, straight from the database.

    python -m mabixai.backend.curriculum.check
    python -m mabixai.backend.curriculum.check --assign "Maths" --robot mabcat-001

A robot teaches the student it is linked to, from the curricula assigned to that student. A curriculum
can be assigned once its files have been read (status "ready"). --assign gives the robot's student the
curriculum whose title contains the text (the same as Assign on the studio's Classes page).
Run it from the aivideo folder with the server's settings (same MABCAT_DATA_DIR / DATABASE_URL).
"""
import argparse
import sys

from sqlalchemy import func, select

from .. import db as dbm
from ..models import Assignment, Curriculum, CurriculumNode, Device, Student, User
from . import service
from ..teaching.student_engine import in_force


def report(db):
    users = {u.id: u for u in db.scalars(select(User))}
    who = lambda uid: (users[uid].email + f" ({users[uid].role})") if uid in users else "?"  # noqa: E731
    curricula = db.scalars(select(Curriculum).order_by(Curriculum.created_at)).all()
    print(f"CURRICULA ({len(curricula)})")
    if not curricula:
        print("  none: upload one on the studio's Curriculum page (or the portal)")
    for c in curricula:
        lessons = len(service.leaf_nodes_in_order(db, c.id))
        nodes = db.scalar(select(func.count()).select_from(CurriculumNode).where(CurriculumNode.curriculum_id == c.id))
        print(f"  [{c.status}] {c.title!r}  subject={c.subject or '-'} grade={c.grade or '-'}  lessons={lessons} "
              f"(nodes {nodes})  owner={who(c.owner_id)}  id={c.id}")
        for d in c.documents:
            print(f"      file {d.filename}: {d.status}{' - ' + d.error if d.error else ''}")
        if c.status == "processing":
            print("      -> still being read. If it stays like this, the server stopped while reading it: "
                  "upload the file again.")
        elif c.status == "failed":
            print(f"      -> could not be read: {c.error}. Fix the file (a PDF with text, DOCX, TXT or MD) and upload again.")
        elif lessons == 0:
            print("      -> ready but no lessons were found: the file needs headings (chapters/sections).")
    students = db.scalars(select(Student)).all()
    print(f"\nSTUDENTS ({len(students)})")
    for s in students:
        got = [db.get(Curriculum, a.curriculum_id) for a in db.scalars(select(Assignment).where(
            Assignment.student_id == s.id, in_force()))]
        print(f"  {s.display_name} (grade {s.grade or '?'})  parent={who(s.parent_id)}  id={s.id}")
        print("      assigned: " + (", ".join(repr(c.title) for c in got if c) or "nothing"))
    devices = db.scalars(select(Device)).all()
    print(f"\nROBOTS ({len(devices)})")
    for d in devices:
        st = db.get(Student, d.student_id) if d.student_id else None
        print(f"  {d.id} {'' if d.enabled else '(disabled) '}-> teaches "
              + (f"{st.display_name} (id {st.id})" if st else "NOBODY: link it to a student on the Robot devices page"))


def assign(db, title, robot):
    dev = db.get(Device, robot)
    if not dev:
        sys.exit(f"No robot {robot!r} (see ROBOTS above)")
    if not dev.student_id:
        sys.exit(f"Robot {robot} is not linked to a student: link it on the Robot devices page first")
    found = [c for c in db.scalars(select(Curriculum)) if title.lower() in c.title.lower()]
    if len(found) != 1:
        sys.exit(f"{len(found)} curricula match {title!r}: " + ", ".join(repr(c.title) for c in found))
    c = found[0]
    if c.status != "ready":
        sys.exit(f"{c.title!r} is {c.status}: it can be assigned once its files have been read")
    from . import review
    if not review.published(c):
        sys.exit(f"{c.title!r} is {review.state(c)}: publish it on the Curricula page (or POST /curricula/{{id}}/review) first")
    if not db.scalar(select(Assignment).where(Assignment.student_id == dev.student_id, Assignment.curriculum_id == c.id,
                                              Assignment.node_id.is_(None))):
        db.add(Assignment(student_id=dev.student_id, curriculum_id=c.id, node_id=None, assigned_by=c.owner_id))
    st = db.get(Student, dev.student_id)
    print(f"Assigned {c.title!r} to {st.display_name}, who robot {robot} teaches.")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--assign", metavar="TITLE", help="part of the curriculum's title")
    ap.add_argument("--robot", metavar="DEVICE_ID", help="the robot's device id, e.g. mabcat-001")
    args = ap.parse_args()
    dbm.configure()
    with dbm.session_scope() as db:
        if args.assign:
            if not args.robot:
                sys.exit("--assign needs --robot DEVICE_ID")
            assign(db, args.assign, args.robot)
            db.flush()
            print()
        report(db)


if __name__ == "__main__":
    main()
