"""Why is Mab Cat teaching this? A read-only check of one child, run on the server's own computer:

    python -m mabixai.backend.why            # every child
    python -m mabixai.backend.why Asha       # one child (name or student id)

It prints the curricula assigned to the child (and whether they are published, so they can be taught), every
lesson in order with the child's status, whether it has an approved plan, archived lessons, the lesson Mab Cat
will offer next, and an unfinished lesson she would continue first. It changes nothing.
"""
import sys

from sqlalchemy import select

from . import db
from .curriculum import lesson_planner, review, service
from .models import Assignment, Curriculum, CurriculumNode, Progress, Student, TeachingSession
from .teaching import mastery, student_engine
from .teaching.student_engine import in_force


def report(s, child):
    print(f"\n=== {child.display_name} ({child.id}) ===")
    rows = s.scalars(select(Assignment).where(Assignment.student_id == child.id).order_by(Assignment.id)).all()
    if not rows:
        print("  No curriculum assigned: Mab Cat offers only the fun corner.")
    live = {a.id for a in s.scalars(select(Assignment).where(Assignment.student_id == child.id, in_force()))}
    progress = {p.node_id: p for p in s.scalars(select(Progress).where(Progress.student_id == child.id))}
    for a in rows:
        c = s.get(Curriculum, a.curriculum_id)
        if not c:
            continue
        state = review.state(c)
        print(f"\n  Curriculum: {c.title} ({c.id})  review: {state}  "
              f"{'TAUGHT' if review.teachable(c) and a.id in live else 'NOT TAUGHT'}"
              f"{'' if a.id in live else '  (assignment not in force)'}"
              f"{'' if review.teachable(c) else '  -> publish it (Courses & curricula -> Review & publishing)'}"
              f"  picture games: {'on' if c.picture_games else 'off'}")
        for i, n in enumerate(service.leaf_nodes_in_order(s, c.id), 1):
            p = progress.get(n.id)
            plan = lesson_planner.taught_plan(s, n)
            plan_txt = ("approved plan" if plan and plan.status == "approved" else
                        "book only (no approved plan)")
            st = mastery.status(p)
            fin = " finished once" if p is not None and p.finished_at else ""
            print(f"    {i:2}. {n.title[:50]:50}  {st:11}{fin:14}  {plan_txt}")
        gone = [n for n in s.scalars(select(CurriculumNode).where(CurriculumNode.curriculum_id == c.id,
                                                                   CurriculumNode.archived.is_(True)))]
        if gone:
            print(f"    archived (removed, kept for history, not taught): {', '.join(n.title for n in gone)}")
    nxt = student_engine.next_node(s, child)
    print(f"\n  Next lesson Mab Cat offers: {nxt['title'] if nxt else '(none - everything finished, or nothing taught)'}")
    for t in s.scalars(select(TeachingSession).where(TeachingSession.student_id == child.id,
                                                     TeachingSession.status == "active")
                       .order_by(TeachingSession.updated_at.desc()).limit(3)):
        st = t.state if isinstance(t.state, dict) else {}
        if st.get("mode") == "lesson" and st.get("node_id") and not st.get("resumed_by"):
            n = s.get(CurriculumNode, st["node_id"])
            print(f"  Unfinished lesson she offers to continue first: {n.title if n else st['node_id']} "
                  f"(step {st.get('step', 0) + 1}, session {t.id}, {t.updated_at:%Y-%m-%d %H:%M})")
            break


def main(argv):
    db.configure()
    who = " ".join(argv).strip().lower()
    with db.session_scope() as s:
        kids = [k for k in s.scalars(select(Student).order_by(Student.display_name))
                if not who or who in (k.display_name or "").lower() or who == k.id.lower()]
        if not kids:
            print(f"No student matches {who!r}")
        for k in kids:
            report(s, k)
        s.rollback()  # read only


if __name__ == "__main__":
    main(sys.argv[1:])
