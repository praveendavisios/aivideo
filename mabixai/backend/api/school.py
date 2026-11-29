"""Institute operations (Admin Panel spec §5): class rosters, attendance, assignments & exams, fees,
admissions & enquiries, circulars, messages, notifications, tutorials and reports.

Access follows the platform roles: admin = everything; teacher = the classes they teach;
parent = their own children only (every parent query is filtered by Student.parent_id).
"""
import secrets
import time
from collections import Counter, defaultdict
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import events
from ..db import get_db, utcnow
from ..models import (AttendanceRecord, Center, Circular, ClassGroup, ClassMember, Enquiry, Exam, ExamResult, Invoice,
                      Message, Notification, Student, Tutorial, TutorialView, User)
from ..security import (OFFICE, ROLES, STAFF, audit, current_user, get_student_for, hash_password, require,
                        visible_student_ids)

router = APIRouter(prefix="/api/v1")
ATTENDANCE = ("present", "absent", "late", "excused")
EXAM_KINDS = ("homework", "exam", "quiz", "project")
ENQUIRY_STATUS = ("new", "contacted", "demo", "converted", "lost")
PAY_METHODS = ("cash", "upi", "bank", "card", "cheque", "online")


def _day(s):
    try:
        return date.fromisoformat(s).isoformat()
    except (TypeError, ValueError):
        raise HTTPException(400, "Dates must be YYYY-MM-DD")


def _class_for(db, user, class_id):
    """A class the user runs: admin any; institute office any class of its institute; teacher their own."""
    c = db.get(ClassGroup, class_id)
    ok = c and (user.role == "admin" or c.teacher_id == user.id or
                (user.role in OFFICE and user.center_id and c.center_id == user.center_id))
    if not ok:
        raise HTTPException(404, "Class not found")
    return c


def _my_classes(db, user):
    if user.role == "admin":
        return db.scalars(select(ClassGroup)).all()
    if user.role in OFFICE:
        return db.scalars(select(ClassGroup).where(ClassGroup.center_id == user.center_id)).all() if user.center_id else []
    if user.role == "teacher":
        return db.scalars(select(ClassGroup).where(ClassGroup.teacher_id == user.id)).all()
    return []


def _student_scope(db, user):
    """Student ids whose fees/records this user sees (None = all)."""
    ids = visible_student_ids(db, user)
    return ids


def _office_student(db, user, student_id):
    st = db.get(Student, student_id)
    if not st or (user.role != "admin" and st.center_id != user.center_id):
        raise HTTPException(404, "Student not found")
    return st


def _members(db, class_id):
    return db.scalars(select(Student).join(ClassMember, ClassMember.student_id == Student.id)
                      .where(ClassMember.class_id == class_id).order_by(Student.display_name)).all()


def _child_ids(db, user):
    return set(db.scalars(select(Student.id).where(Student.parent_id == user.id)))


def _class_ids_of_students(db, ids):
    if not ids:
        return set()
    return set(db.scalars(select(ClassMember.class_id).where(ClassMember.student_id.in_(ids))))


def _st(s):
    return {"id": s.id, "display_name": s.display_name, "grade": s.grade, "parent_id": s.parent_id}


# ------------------------------------------------------------------ class rosters
class MemberIn(BaseModel):
    student_id: str


@router.post("/classes/{class_id}/members", tags=["classes"])
def add_member(class_id: str, body: MemberIn, db: Session = Depends(get_db), user=Depends(require(*STAFF))):
    c = _class_for(db, user, class_id)
    st = db.get(Student, body.student_id)
    vis = visible_student_ids(db, user)
    if not st or (vis is not None and st.id not in vis):
        raise HTTPException(404, "Student not found")
    if not db.scalar(select(ClassMember).where(ClassMember.class_id == c.id, ClassMember.student_id == st.id)):
        db.add(ClassMember(class_id=c.id, student_id=st.id))
    audit(db, user.id, "class.member_add", c.id, student=st.id)
    db.commit()
    return {"ok": True, "students": [_st(s) for s in _members(db, c.id)]}


@router.delete("/classes/{class_id}/members/{student_id}", tags=["classes"])
def remove_member(class_id: str, student_id: str, db: Session = Depends(get_db), user=Depends(require(*STAFF))):
    c = _class_for(db, user, class_id)
    m = db.scalar(select(ClassMember).where(ClassMember.class_id == c.id, ClassMember.student_id == student_id))
    if m:
        db.delete(m)
        audit(db, user.id, "class.member_remove", c.id, student=student_id)
        db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ attendance
class AttendanceItem(BaseModel):
    student_id: str
    status: str
    note: str = ""


class AttendanceIn(BaseModel):
    class_id: str
    day: str
    records: list[AttendanceItem]


@router.get("/attendance", tags=["attendance"])
def class_attendance(class_id: str, day: str | None = None, db: Session = Depends(get_db),
                     user=Depends(require(*STAFF))):
    c = _class_for(db, user, class_id)
    d = _day(day or date.today().isoformat())
    marks = {r.student_id: r for r in db.scalars(select(AttendanceRecord).where(
        AttendanceRecord.class_id == c.id, AttendanceRecord.day == d))}
    return {"class_id": c.id, "class": c.name, "day": d, "marked": bool(marks),
            "students": [{**_st(s), "status": marks[s.id].status if s.id in marks else None,
                          "note": marks[s.id].note if s.id in marks else ""} for s in _members(db, c.id)]}


@router.put("/attendance", tags=["attendance"])
def mark_attendance(body: AttendanceIn, db: Session = Depends(get_db), user=Depends(require(*STAFF))):
    c = _class_for(db, user, body.class_id)
    d = _day(body.day)
    roster = {s.id: s for s in _members(db, c.id)}
    absent = []
    for item in body.records:
        if item.status not in ATTENDANCE:
            raise HTTPException(400, f"status must be one of {ATTENDANCE}")
        if item.student_id not in roster:
            raise HTTPException(400, f"Student {item.student_id} is not in this class")
        r = db.scalar(select(AttendanceRecord).where(AttendanceRecord.class_id == c.id,
                                                     AttendanceRecord.student_id == item.student_id,
                                                     AttendanceRecord.day == d))
        was = r.status if r else None
        if not r:
            r = AttendanceRecord(class_id=c.id, student_id=item.student_id, day=d, status=item.status, marked_by=user.id)
            db.add(r)
        r.status, r.note, r.marked_by = item.status, item.note[:200], user.id
        if item.status == "absent" and was != "absent":
            absent.append(roster[item.student_id])
    for s in absent:
        events.notify(db, [s.parent_id], "attendance.absent", f"{s.display_name} was marked absent",
                      f"{c.name} · {d}", "/attendance")
    audit(db, user.id, "attendance.mark", c.id, day=d, count=len(body.records))
    db.commit()
    for s in absent:
        events.fire("attendance.absent", {"student_id": s.id, "class_id": c.id, "day": d}, c.center_id)
    return {"ok": True, "saved": len(body.records), "absent_alerts": len(absent)}


def _attendance_summary(records):
    n = Counter(r.status for r in records)
    total = sum(n.values())
    present = n["present"] + n["late"]
    return {"total": total, **{k: n[k] for k in ATTENDANCE},
            "rate": round(100 * present / (total - n["excused"]), 1) if total - n["excused"] else None}


@router.get("/students/{student_id}/attendance", tags=["attendance"])
def student_attendance(student_id: str, days: int = 60, db: Session = Depends(get_db), user=Depends(current_user)):
    st = get_student_for(db, user, student_id)
    since = (date.today() - timedelta(days=max(1, min(days, 400)))).isoformat()
    rows = db.scalars(select(AttendanceRecord).where(AttendanceRecord.student_id == st.id, AttendanceRecord.day >= since)
                      .order_by(AttendanceRecord.day.desc())).all()
    names = {c.id: c.name for c in db.scalars(select(ClassGroup).where(ClassGroup.id.in_({r.class_id for r in rows})))} if rows else {}
    return {"student": _st(st), "summary": _attendance_summary(rows),
            "records": [{"day": r.day, "class": names.get(r.class_id, ""), "status": r.status, "note": r.note} for r in rows]}


# ------------------------------------------------------------------ assignments & exams
class ExamIn(BaseModel):
    class_id: str
    title: str = Field(min_length=2, max_length=200)
    kind: str = "homework"
    description: str = ""
    due_date: str = ""
    max_marks: float = Field(default=100, gt=0, le=10000)


class ExamEdit(BaseModel):
    title: str | None = None
    description: str | None = None
    due_date: str | None = None
    max_marks: float | None = Field(default=None, gt=0, le=10000)


class ResultItem(BaseModel):
    student_id: str
    marks: float | None = None
    remarks: str = ""


class ResultsIn(BaseModel):
    results: list[ResultItem]


class SubmitIn(BaseModel):
    student_id: str
    submission: str = Field(min_length=1, max_length=20000)


def _exam_out(e, cls_name="", stats=None):
    return {"id": e.id, "class_id": e.class_id, "class": cls_name, "title": e.title, "kind": e.kind,
            "description": e.description, "due_date": e.due_date, "max_marks": e.max_marks,
            "created_at": e.created_at, **(stats or {})}


def _exam_for(db, user, exam_id):
    e = db.get(Exam, exam_id)
    if not e:
        raise HTTPException(404, "Not found")
    _class_for(db, user, e.class_id)
    return e


@router.get("/exams", tags=["exams"])
def list_exams(class_id: str | None = None, db: Session = Depends(get_db), user=Depends(require(*STAFF))):
    classes = {c.id: c for c in _my_classes(db, user)}
    ids = [class_id] if class_id else list(classes)
    if class_id and class_id not in classes:
        raise HTTPException(404, "Class not found")
    out = []
    for e in db.scalars(select(Exam).where(Exam.class_id.in_(ids)).order_by(Exam.created_at.desc())) if ids else []:
        res = db.scalars(select(ExamResult).where(ExamResult.exam_id == e.id)).all()
        graded = [r.marks for r in res if r.marks is not None]
        out.append(_exam_out(e, classes[e.class_id].name, {
            "students": len(_members(db, e.class_id)), "submitted": sum(1 for r in res if r.submitted_at),
            "graded": len(graded), "average_pct": round(100 * sum(graded) / len(graded) / e.max_marks, 1) if graded else None}))
    return out


@router.post("/exams", tags=["exams"])
def create_exam(body: ExamIn, db: Session = Depends(get_db), user=Depends(require(*STAFF))):
    c = _class_for(db, user, body.class_id)
    if body.kind not in EXAM_KINDS:
        raise HTTPException(400, f"kind must be one of {EXAM_KINDS}")
    e = Exam(class_id=c.id, title=body.title, kind=body.kind, description=body.description,
             due_date=_day(body.due_date) if body.due_date else "", max_marks=body.max_marks, created_by=user.id)
    db.add(e)
    events.notify(db, [s.parent_id for s in _members(db, c.id)], "exam.created", f"New {body.kind}: {body.title}",
                  f"{c.name}" + (f" · due {e.due_date}" if e.due_date else ""), "/exams")
    audit(db, user.id, "exam.create", c.id, title=body.title)
    db.commit()
    return _exam_out(e, c.name)


@router.patch("/exams/{exam_id}", tags=["exams"])
def edit_exam(exam_id: str, body: ExamEdit, db: Session = Depends(get_db), user=Depends(require(*STAFF))):
    e = _exam_for(db, user, exam_id)
    for k in ("title", "description", "max_marks"):
        if getattr(body, k) is not None:
            setattr(e, k, getattr(body, k))
    if body.due_date is not None:
        e.due_date = _day(body.due_date) if body.due_date else ""
    db.commit()
    return _exam_out(e)


@router.delete("/exams/{exam_id}", tags=["exams"])
def delete_exam(exam_id: str, db: Session = Depends(get_db), user=Depends(require(*STAFF))):
    e = _exam_for(db, user, exam_id)
    audit(db, user.id, "exam.delete", e.id, title=e.title)
    db.delete(e)
    db.commit()
    return {"ok": True}


@router.get("/exams/{exam_id}/results", tags=["exams"])
def exam_results(exam_id: str, db: Session = Depends(get_db), user=Depends(require(*STAFF))):
    e = _exam_for(db, user, exam_id)
    res = {r.student_id: r for r in db.scalars(select(ExamResult).where(ExamResult.exam_id == e.id))}
    rows = []
    for s in _members(db, e.class_id):
        r = res.get(s.id)
        rows.append({**_st(s), "marks": r.marks if r else None, "remarks": r.remarks if r else "",
                     "submission": r.submission if r else "", "submitted_at": r.submitted_at if r else None})
    return {"exam": _exam_out(e), "students": rows}


@router.put("/exams/{exam_id}/results", tags=["exams"])
def grade_exam(exam_id: str, body: ResultsIn, db: Session = Depends(get_db), user=Depends(require(*STAFF))):
    e = _exam_for(db, user, exam_id)
    roster = {s.id: s for s in _members(db, e.class_id)}
    graded = []
    for item in body.results:
        if item.student_id not in roster:
            raise HTTPException(400, f"Student {item.student_id} is not in this class")
        if item.marks is not None and not 0 <= item.marks <= e.max_marks:
            raise HTTPException(400, f"Marks must be between 0 and {e.max_marks:g}")
        r = db.scalar(select(ExamResult).where(ExamResult.exam_id == e.id, ExamResult.student_id == item.student_id))
        if not r:
            r = ExamResult(exam_id=e.id, student_id=item.student_id)
            db.add(r)
        newly = item.marks is not None and r.marks != item.marks
        r.marks, r.remarks, r.graded_by = item.marks, item.remarks[:500], user.id
        if newly:
            graded.append((roster[item.student_id], item.marks))
    for s, m in graded:
        events.notify(db, [s.parent_id], "exam.graded", f"{s.display_name}: {m:g}/{e.max_marks:g} in {e.title}",
                      "", "/exams")
    audit(db, user.id, "exam.grade", e.id, count=len(graded))
    db.commit()
    for s, m in graded:
        events.fire("exam.graded", {"exam_id": e.id, "student_id": s.id, "marks": m, "max_marks": e.max_marks})
    return {"ok": True, "graded": len(graded)}


@router.get("/students/{student_id}/exams", tags=["exams"])
def student_exams(student_id: str, db: Session = Depends(get_db), user=Depends(current_user)):
    st = get_student_for(db, user, student_id)
    cls = _class_ids_of_students(db, {st.id})
    names = {c.id: c.name for c in db.scalars(select(ClassGroup).where(ClassGroup.id.in_(cls)))} if cls else {}
    out = []
    for e in db.scalars(select(Exam).where(Exam.class_id.in_(cls)).order_by(Exam.created_at.desc())) if cls else []:
        r = db.scalar(select(ExamResult).where(ExamResult.exam_id == e.id, ExamResult.student_id == st.id))
        out.append({**_exam_out(e, names.get(e.class_id, "")), "marks": r.marks if r else None,
                    "remarks": r.remarks if r else "", "submitted_at": r.submitted_at if r else None,
                    "submission": r.submission if r else ""})
    return {"student": _st(st), "exams": out}


@router.post("/exams/{exam_id}/submit", tags=["exams"])
def submit_exam(exam_id: str, body: SubmitIn, db: Session = Depends(get_db), user=Depends(current_user)):
    """Hand in work: the student themself, or a parent for their child."""
    st = get_student_for(db, user, body.student_id, write=True, allow_self=True)
    e = db.get(Exam, exam_id)
    if not e or e.class_id not in _class_ids_of_students(db, {st.id}):
        raise HTTPException(404, "Not found")
    r = db.scalar(select(ExamResult).where(ExamResult.exam_id == e.id, ExamResult.student_id == st.id))
    if not r:
        r = ExamResult(exam_id=e.id, student_id=st.id)
        db.add(r)
    r.submission, r.submitted_at = body.submission, utcnow()
    c = db.get(ClassGroup, e.class_id)
    events.notify(db, [c.teacher_id], "exam.submitted", f"{st.display_name} handed in {e.title}", c.name, "/exams")
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ fees
class InvoiceIn(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    amount: float = Field(gt=0, le=10_000_000)
    currency: str = "INR"
    due_date: str = ""
    student_ids: list[str] = []
    class_id: str | None = None


class PaymentIn(BaseModel):
    amount: float = Field(gt=0)
    method: str = "cash"
    reference: str = ""


def _inv_out(i, st=None):
    return {"id": i.id, "student_id": i.student_id, "student": st.display_name if st else "", "title": i.title,
            "amount": i.amount, "currency": i.currency, "due_date": i.due_date, "status": i.status,
            "paid_amount": i.paid_amount, "balance": round(i.amount - i.paid_amount, 2), "paid_at": i.paid_at,
            "method": i.method, "reference": i.reference, "created_at": i.created_at,
            "overdue": i.status == "due" and bool(i.due_date) and i.due_date < date.today().isoformat()}


@router.get("/invoices", tags=["fees"])
def list_invoices(status: str | None = None, student_id: str | None = None, db: Session = Depends(get_db),
                  user=Depends(require("parent", "student", *OFFICE))):
    q = select(Invoice).order_by(Invoice.created_at.desc())
    scope = _student_scope(db, user)  # parents: children · student: self · office: its institute
    if scope is not None:
        q = q.where(Invoice.student_id.in_(scope or {""}))
    if status:
        q = q.where(Invoice.status == status)
    if student_id:
        q = q.where(Invoice.student_id == student_id)
    rows = db.scalars(q.limit(1000)).all()
    sts = {s.id: s for s in db.scalars(select(Student).where(Student.id.in_({r.student_id for r in rows})))} if rows else {}
    out = [_inv_out(r, sts.get(r.student_id)) for r in rows]
    live = [r for r in out if r["status"] != "cancelled"]
    return {"invoices": out, "summary": {"billed": round(sum(r["amount"] for r in live), 2),
                                         "collected": round(sum(r["paid_amount"] for r in live), 2),
                                         "outstanding": round(sum(r["balance"] for r in live if r["status"] == "due"), 2),
                                         "overdue": sum(1 for r in out if r["overdue"])},
            "online_payments": False}


@router.post("/invoices", tags=["fees"])
def create_invoices(body: InvoiceIn, db: Session = Depends(get_db), user=Depends(require(*OFFICE))):
    ids = set(body.student_ids)
    if body.class_id:
        _class_for(db, user, body.class_id)
        ids |= {s.id for s in _members(db, body.class_id)}
    students = db.scalars(select(Student).where(Student.id.in_(ids))).all() if ids else []
    if user.role != "admin" and any(s.center_id != user.center_id for s in students):
        raise HTTPException(404, "Student not found")
    if not students:
        raise HTTPException(400, "Choose at least one student or a class with students")
    due = _day(body.due_date) if body.due_date else ""
    made = []
    for s in students:
        i = Invoice(student_id=s.id, title=body.title, amount=round(body.amount, 2), currency=body.currency[:3].upper(),
                    due_date=due, created_by=user.id)
        db.add(i)
        made.append((i, s))
        events.notify(db, [s.parent_id], "invoice.created", f"Fee due: {body.title} — {body.currency} {body.amount:,.2f}",
                      f"For {s.display_name}" + (f", due {due}" if due else ""), "/fees")
    audit(db, user.id, "invoice.create", body.title, count=len(made), amount=body.amount)
    db.commit()
    for i, s in made:
        events.fire("invoice.created", {"invoice_id": i.id, "student_id": s.id, "amount": i.amount, "due_date": due},
                    s.center_id)
    return {"created": len(made), "invoices": [_inv_out(i, s) for i, s in made]}


@router.post("/invoices/{invoice_id}/payments", tags=["fees"])
def record_payment(invoice_id: str, body: PaymentIn, db: Session = Depends(get_db), user=Depends(require(*OFFICE))):
    """Record a payment received at the office (cash, UPI, bank…). Online gateway payments are not connected yet."""
    i = db.get(Invoice, invoice_id)
    if not i:
        raise HTTPException(404, "Invoice not found")
    _office_student(db, user, i.student_id)
    if i.status != "due":
        raise HTTPException(409, f"Invoice is {i.status}")
    if body.method not in PAY_METHODS:
        raise HTTPException(400, f"method must be one of {PAY_METHODS}")
    if body.amount > round(i.amount - i.paid_amount, 2) + 0.001:
        raise HTTPException(400, "Amount is more than the balance")
    i.paid_amount = round(i.paid_amount + body.amount, 2)
    i.method, i.reference = body.method, body.reference[:100]
    s = db.get(Student, i.student_id)
    if i.paid_amount >= i.amount - 0.001:
        i.status, i.paid_at = "paid", utcnow()
        events.notify(db, [s.parent_id], "invoice.paid", f"Payment received: {i.title}",
                      f"{i.currency} {i.amount:,.2f} for {s.display_name} — receipt {i.id}", "/fees")
    audit(db, user.id, "invoice.payment", i.id, amount=body.amount, method=body.method)
    db.commit()
    if i.status == "paid":
        events.fire("invoice.paid", {"invoice_id": i.id, "student_id": s.id, "amount": i.amount}, s.center_id)
    return _inv_out(i, s)


@router.post("/invoices/{invoice_id}/cancel", tags=["fees"])
def cancel_invoice(invoice_id: str, db: Session = Depends(get_db), user=Depends(require(*OFFICE))):
    i = db.get(Invoice, invoice_id)
    if not i:
        raise HTTPException(404, "Invoice not found")
    _office_student(db, user, i.student_id)
    if i.paid_amount:
        raise HTTPException(409, "Invoice has payments; it cannot be cancelled")
    i.status = "cancelled"
    audit(db, user.id, "invoice.cancel", i.id)
    db.commit()
    return _inv_out(i)


# ------------------------------------------------------------------ admissions & enquiries
class EnquiryIn(BaseModel):
    name: str = Field(min_length=2, max_length=120)
    phone: str = Field(default="", max_length=40)
    email: str = Field(default="", max_length=200)
    child_name: str = Field(default="", max_length=100)
    interest: str = Field(default="", max_length=200)
    source: str = "walk-in"
    center_id: str | None = None
    note: str = ""


class EnquiryEdit(BaseModel):
    status: str | None = None
    assigned_to: str | None = None
    interest: str | None = None
    phone: str | None = None
    email: str | None = None


class FollowupIn(BaseModel):
    note: str = Field(min_length=1, max_length=1000)
    next_date: str = ""
    status: str | None = None


class ConvertIn(BaseModel):
    parent_email: str
    parent_name: str = ""
    grade: str = ""
    class_id: str | None = None


def _enquiry_for(db, user, enquiry_id):
    e = db.get(Enquiry, enquiry_id)
    if not e or (user.role != "admin" and e.center_id != user.center_id):
        raise HTTPException(404, "Enquiry not found")
    return e


def _enq_out(e):
    return {"id": e.id, "name": e.name, "phone": e.phone, "email": e.email, "child_name": e.child_name,
            "interest": e.interest, "source": e.source, "status": e.status, "assigned_to": e.assigned_to,
            "center_id": e.center_id, "followups": e.followups or [], "student_id": e.student_id,
            "created_at": e.created_at, "updated_at": e.updated_at}


def _new_enquiry(db, body, actor):
    if not body.phone and not body.email:
        raise HTTPException(400, "Give a phone number or an email")
    e = Enquiry(name=body.name, phone=body.phone, email=body.email.lower(), child_name=body.child_name,
                interest=body.interest, source=body.source[:40] or "walk-in", center_id=body.center_id,
                followups=[{"at": utcnow().isoformat(timespec="seconds"), "by": actor, "note": body.note}] if body.note else [])
    db.add(e)
    admins = list(db.scalars(select(User.id).where(User.role == "admin", User.active.is_(True))))
    if body.center_id:
        admins += list(db.scalars(select(User.id).where(User.center_id == body.center_id, User.role.in_(OFFICE))))
    events.notify(db, admins, "lead.created", f"New enquiry: {body.name}", body.interest or body.source, "/admissions")
    return e


@router.get("/enquiries", tags=["admissions"])
def list_enquiries(status: str | None = None, db: Session = Depends(get_db), user=Depends(require(*OFFICE))):
    q = select(Enquiry).order_by(Enquiry.updated_at.desc())
    sq = select(Enquiry.status)
    if user.role != "admin":
        q, sq = q.where(Enquiry.center_id == user.center_id), sq.where(Enquiry.center_id == user.center_id)
    if status:
        q = q.where(Enquiry.status == status)
    rows = db.scalars(q.limit(1000)).all()
    allrows = db.scalars(sq).all()
    return {"enquiries": [_enq_out(e) for e in rows], "by_status": {s: allrows.count(s) for s in ENQUIRY_STATUS}}


@router.post("/enquiries", tags=["admissions"])
def create_enquiry(body: EnquiryIn, db: Session = Depends(get_db), user=Depends(require(*OFFICE))):
    if user.role != "admin":
        body.center_id = user.center_id
    e = _new_enquiry(db, body, user.id)
    audit(db, user.id, "enquiry.create", body.name)
    db.commit()
    events.fire("lead.created", _enq_out(e), e.center_id)
    return _enq_out(e)


_public_hits = defaultdict(list)


@router.post("/public/enquiries", tags=["admissions"])
def public_enquiry(body: EnquiryIn, request: Request, db: Session = Depends(get_db)):
    """Unauthenticated enquiry form for your website (5 per IP per hour)."""
    ip = request.client.host if request.client else "?"
    now = time.time()
    _public_hits[ip] = [t for t in _public_hits[ip] if now - t < 3600]
    if len(_public_hits[ip]) >= 5:
        raise HTTPException(429, "Too many enquiries from this address — please call us instead")
    _public_hits[ip].append(now)
    body.source = "website"
    if body.center_id and not db.get(Center, body.center_id):
        body.center_id = None
    e = _new_enquiry(db, body, "website")
    db.commit()
    events.fire("lead.created", _enq_out(e), e.center_id)
    return {"ok": True, "message": "Thank you — we will contact you soon."}


@router.patch("/enquiries/{enquiry_id}", tags=["admissions"])
def edit_enquiry(enquiry_id: str, body: EnquiryEdit, db: Session = Depends(get_db), user=Depends(require(*OFFICE))):
    e = _enquiry_for(db, user, enquiry_id)
    if body.status is not None:
        if body.status not in ENQUIRY_STATUS:
            raise HTTPException(400, f"status must be one of {ENQUIRY_STATUS}")
        e.status = body.status
    if body.assigned_to is not None:
        if body.assigned_to:
            a = db.get(User, body.assigned_to)
            if not a or (user.role != "admin" and a.center_id != user.center_id):
                raise HTTPException(400, "Assign the enquiry to someone in your institute")
        e.assigned_to = body.assigned_to or None
        if e.assigned_to:
            events.notify(db, [e.assigned_to], "lead.assigned", f"Enquiry assigned to you: {e.name}", e.interest, "/admissions")
    for k in ("interest", "phone", "email"):
        if getattr(body, k) is not None:
            setattr(e, k, getattr(body, k))
    db.commit()
    return _enq_out(e)


@router.post("/enquiries/{enquiry_id}/followups", tags=["admissions"])
def add_followup(enquiry_id: str, body: FollowupIn, db: Session = Depends(get_db), user=Depends(require(*OFFICE))):
    e = _enquiry_for(db, user, enquiry_id)
    e.followups = [*(e.followups or []), {"at": utcnow().isoformat(timespec="seconds"), "by": user.name or user.email,
                                          "note": body.note, "next_date": _day(body.next_date) if body.next_date else ""}]
    if body.status:
        if body.status not in ENQUIRY_STATUS:
            raise HTTPException(400, f"status must be one of {ENQUIRY_STATUS}")
        e.status = body.status
    elif e.status == "new":
        e.status = "contacted"
    db.commit()
    return _enq_out(e)


@router.post("/enquiries/{enquiry_id}/convert", tags=["admissions"])
def convert_enquiry(enquiry_id: str, body: ConvertIn, db: Session = Depends(get_db), user=Depends(require(*OFFICE))):
    """Turn an enquiry into a student linked to a parent account (created when it does not exist yet)."""
    e = _enquiry_for(db, user, enquiry_id)
    if e.student_id:
        raise HTTPException(409, "Already converted")
    email = body.parent_email.strip().lower()
    if "@" not in email:
        raise HTTPException(400, "A parent email is needed to create or link the parent account")
    parent = db.scalar(select(User).where(User.email == email))
    temp_password = None
    if parent and parent.role != "parent":
        raise HTTPException(409, f"{email} belongs to a {parent.role} account")
    if not parent:
        temp_password = secrets.token_urlsafe(9)
        parent = User(email=email, name=body.parent_name or e.name, role="parent",
                      password_hash=hash_password(temp_password), center_id=e.center_id or (user.center_id if user.role != "admin" else None))
        db.add(parent)
        db.flush()
    st = Student(parent_id=parent.id, display_name=(e.child_name or e.name).split()[0][:60], grade=body.grade,
                 center_id=e.center_id or (user.center_id if user.role != "admin" else None))
    db.add(st)
    db.flush()
    if body.class_id:
        _class_for(db, user, body.class_id)
        db.add(ClassMember(class_id=body.class_id, student_id=st.id))
    e.status, e.student_id = "converted", st.id
    audit(db, user.id, "enquiry.convert", e.id, student=st.id, parent=parent.id)
    db.commit()
    return {"enquiry": _enq_out(e), "student_id": st.id, "parent_id": parent.id, "parent_email": email,
            "temporary_password": temp_password}


# ------------------------------------------------------------------ circulars
class CircularIn(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    body: str = Field(min_length=1, max_length=20000)
    audience: str = "all"  # all | parents | teachers | class
    class_id: str | None = None
    center_id: str | None = None


def _circ_out(c, author=""):
    return {"id": c.id, "title": c.title, "body": c.body, "audience": c.audience, "class_id": c.class_id,
            "center_id": c.center_id, "created_by": c.created_by, "author": author, "created_at": c.created_at}


def _circular_recipients(db, c):
    if c.audience == "class":
        return [x for s in _members(db, c.class_id) for x in (s.parent_id, s.user_id) if x]
    users = select(User.id).where(User.active.is_(True))
    if c.center_id:
        users = users.where(User.center_id == c.center_id)
    parents = set(db.scalars(users.where(User.role.in_(("parent", "student")))))
    if c.center_id:  # parents are linked to a center through their children too
        parents |= set(db.scalars(select(Student.parent_id).where(Student.center_id == c.center_id)))
    teachers = set(db.scalars(users.where(User.role == "teacher")))
    return list({"all": parents | teachers, "parents": parents, "teachers": teachers}[c.audience])


@router.get("/circulars", tags=["circulars"])
def list_circulars(db: Session = Depends(get_db), user=Depends(current_user)):
    q = select(Circular).order_by(Circular.created_at.desc()).limit(300)
    rows = db.scalars(q).all()
    if user.role in OFFICE:
        rows = [c for c in rows if c.center_id == user.center_id or (not c.center_id and c.audience in ("all", "teachers"))]
    elif user.role == "teacher":
        mine = set(db.scalars(select(ClassGroup.id).where(ClassGroup.teacher_id == user.id)))
        rows = [c for c in rows if c.created_by == user.id or (c.audience == "class" and c.class_id in mine) or
                (c.audience in ("all", "teachers") and (not c.center_id or c.center_id == user.center_id))]
    elif user.role in ("parent", "student"):
        col = Student.parent_id if user.role == "parent" else Student.user_id
        kids = db.scalars(select(Student).where(col == user.id)).all()
        centers = {k.center_id for k in kids if k.center_id} | ({user.center_id} if user.center_id else set())
        cls = _class_ids_of_students(db, {k.id for k in kids})
        rows = [c for c in rows if (c.audience == "class" and c.class_id in cls) or
                (c.audience in ("all", "parents") and (not c.center_id or c.center_id in centers))]
    elif user.role != "admin":
        rows = []  # business and individual accounts have no circulars
    authors = {u.id: (u.name or u.email) for u in db.scalars(select(User).where(User.id.in_({c.created_by for c in rows})))} if rows else {}
    return [_circ_out(c, authors.get(c.created_by, "")) for c in rows]


@router.post("/circulars", tags=["circulars"])
def create_circular(body: CircularIn, db: Session = Depends(get_db), user=Depends(require(*STAFF))):
    if body.audience not in ("all", "parents", "teachers", "class"):
        raise HTTPException(400, "audience must be all, parents, teachers or class")
    if user.role == "teacher" and body.audience != "class":
        raise HTTPException(403, "Teachers post circulars to their own classes")
    center = body.center_id if user.role == "admin" else user.center_id
    if body.audience == "class":
        if not body.class_id:
            raise HTTPException(400, "Choose a class")
        center = _class_for(db, user, body.class_id).center_id
    c = Circular(title=body.title, body=body.body, audience=body.audience, class_id=body.class_id if body.audience == "class" else None,
                 center_id=center, created_by=user.id)
    db.add(c)
    db.flush()
    rec = [r for r in _circular_recipients(db, c) if r != user.id]
    events.notify(db, rec, "circular.published", body.title, body.body[:160], "/circulars")
    audit(db, user.id, "circular.publish", c.id, audience=body.audience, recipients=len(rec))
    db.commit()
    events.fire("circular.published", _circ_out(c), c.center_id)
    return {**_circ_out(c), "recipients": len(rec)}


@router.delete("/circulars/{circular_id}", tags=["circulars"])
def delete_circular(circular_id: str, db: Session = Depends(get_db), user=Depends(require(*STAFF))):
    c = db.get(Circular, circular_id)
    if not c or (user.role != "admin" and c.created_by != user.id and
                 not (user.role in OFFICE and c.center_id and c.center_id == user.center_id)):
        raise HTTPException(404, "Not found")
    db.delete(c)
    audit(db, user.id, "circular.delete", circular_id)
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ messages
class MessageIn(BaseModel):
    to: str
    body: str = Field(min_length=1, max_length=5000)


def _contacts(db, user):
    """Who this user may message."""
    if user.role == "admin":
        return db.scalars(select(User).where(User.active.is_(True), User.id != user.id)).all()
    ids = set(db.scalars(select(User.id).where(User.role == "admin", User.active.is_(True))))
    if user.role in OFFICE or user.role in ("business_owner", "team_member"):
        if user.center_id:  # everyone in the same organization
            ids |= set(db.scalars(select(User.id).where(User.center_id == user.center_id)))
            if user.role in OFFICE:  # parents linked through their children
                ids |= set(db.scalars(select(Student.parent_id).where(Student.center_id == user.center_id)))
    elif user.role == "student":
        mine = db.scalars(select(Student).where(Student.user_id == user.id)).all()
        cls = _class_ids_of_students(db, {k.id for k in mine})
        ids |= set(db.scalars(select(ClassGroup.teacher_id).where(ClassGroup.id.in_(cls)))) if cls else set()
    if user.role == "teacher":
        vis = visible_student_ids(db, user) or set()
        ids |= set(db.scalars(select(Student.parent_id).where(Student.id.in_(vis)))) if vis else set()
        if user.center_id:
            ids |= set(db.scalars(select(User.id).where(User.role == "teacher", User.center_id == user.center_id)))
    elif user.role == "parent":
        kids = db.scalars(select(Student).where(Student.parent_id == user.id)).all()
        cls = _class_ids_of_students(db, {k.id for k in kids})
        ids |= set(db.scalars(select(ClassGroup.teacher_id).where(ClassGroup.id.in_(cls)))) if cls else set()
        centers = {k.center_id for k in kids if k.center_id}
        if centers:
            ids |= set(db.scalars(select(User.id).where(User.role == "teacher", User.center_id.in_(centers))))
    ids.discard(user.id)
    return db.scalars(select(User).where(User.id.in_(ids), User.active.is_(True))).all() if ids else []


def _who(u):
    return {"id": u.id, "name": u.name or u.email.split("@")[0], "email": u.email, "role": u.role}


@router.get("/messages/contacts", tags=["messages"])
def message_contacts(db: Session = Depends(get_db), user=Depends(current_user)):
    return [_who(u) for u in sorted(_contacts(db, user), key=lambda u: (u.role, u.name or u.email))]


@router.get("/messages/threads", tags=["messages"])
def message_threads(db: Session = Depends(get_db), user=Depends(current_user)):
    rows = db.scalars(select(Message).where(or_(Message.sender_id == user.id, Message.recipient_id == user.id))
                      .order_by(Message.created_at.desc()).limit(2000)).all()
    threads = {}
    for m in rows:
        other = m.recipient_id if m.sender_id == user.id else m.sender_id
        t = threads.setdefault(other, {"last": m, "unread": 0})
        if m.recipient_id == user.id and not m.read_at:
            t["unread"] += 1
    people = {u.id: u for u in db.scalars(select(User).where(User.id.in_(threads)))} if threads else {}
    return [{"with": _who(people[o]), "last": t["last"].body[:140], "at": t["last"].created_at, "unread": t["unread"]}
            for o, t in threads.items() if o in people]


@router.get("/messages/with/{other_id}", tags=["messages"])
def message_thread(other_id: str, db: Session = Depends(get_db), user=Depends(current_user)):
    rows = db.scalars(select(Message).where(or_(
        (Message.sender_id == user.id) & (Message.recipient_id == other_id),
        (Message.sender_id == other_id) & (Message.recipient_id == user.id))).order_by(Message.created_at)).all()
    for m in rows:
        if m.recipient_id == user.id and not m.read_at:
            m.read_at = utcnow()
    db.commit()
    return [{"id": m.id, "mine": m.sender_id == user.id, "body": m.body, "at": m.created_at, "read": bool(m.read_at)}
            for m in rows]


@router.post("/messages", tags=["messages"])
def send_message(body: MessageIn, db: Session = Depends(get_db), user=Depends(current_user)):
    if body.to not in {u.id for u in _contacts(db, user)}:
        raise HTTPException(403, "You cannot message this person")
    m = Message(sender_id=user.id, recipient_id=body.to, body=body.body)
    db.add(m)
    events.notify(db, [body.to], "message.created", f"Message from {user.name or user.email}", body.body[:160], "/messages")
    db.commit()
    events.fire("message.created", {"from": user.id, "to": body.to, "id": m.id})
    return {"id": m.id, "mine": True, "body": m.body, "at": m.created_at, "read": False}


# ------------------------------------------------------------------ notifications
class ReadIn(BaseModel):
    ids: list[int] = []
    all: bool = False


@router.get("/notifications", tags=["notifications"])
def list_notifications(limit: int = 50, db: Session = Depends(get_db), user=Depends(current_user)):
    rows = db.scalars(select(Notification).where(Notification.user_id == user.id)
                      .order_by(Notification.id.desc()).limit(min(limit, 200))).all()
    unread = len(db.scalars(select(Notification.id).where(Notification.user_id == user.id,
                                                          Notification.read_at.is_(None))).all())
    return {"unread": unread, "items": [{"id": n.id, "kind": n.kind, "title": n.title, "body": n.body, "link": n.link,
                                         "read": bool(n.read_at), "at": n.created_at} for n in rows]}


@router.post("/notifications/read", tags=["notifications"])
def read_notifications(body: ReadIn, db: Session = Depends(get_db), user=Depends(current_user)):
    q = select(Notification).where(Notification.user_id == user.id, Notification.read_at.is_(None))
    if not body.all:
        q = q.where(Notification.id.in_(body.ids or [-1]))
    n = 0
    for row in db.scalars(q):
        row.read_at = utcnow()
        n += 1
    db.commit()
    return {"ok": True, "marked": n}


# ------------------------------------------------------------------ tutorials
TUTORIAL_CATEGORIES = ("Getting Started", "Login & Account", "Courses", "Video Studio", "YouTube", "Chatbot",
                       "MabCat", "API & Developer", "Billing", "Attendance & Exams", "Fees")


class TutorialIn(BaseModel):
    title: str = Field(min_length=2, max_length=200)
    url: str = Field(min_length=4, max_length=500)
    category: str = "Getting Started"
    description: str = ""
    roles: list[str] = []
    page: str = ""
    published: bool = True


def _tut_out(t, view=None):
    return {"id": t.id, "title": t.title, "url": t.url, "category": t.category, "description": t.description,
            "roles": t.roles or [], "page": t.page, "published": t.published, "created_at": t.created_at,
            "viewed": bool(view), "completed": bool(view and view.completed)}


@router.get("/tutorials", tags=["tutorials"])
def list_tutorials(page: str | None = None, db: Session = Depends(get_db), user=Depends(current_user)):
    rows = db.scalars(select(Tutorial).order_by(Tutorial.category, Tutorial.created_at)).all()
    if user.role != "admin":
        rows = [t for t in rows if t.published and (not t.roles or user.role in t.roles)]
    if page:
        rows = [t for t in rows if t.page == page]
    views = {v.tutorial_id: v for v in db.scalars(select(TutorialView).where(TutorialView.user_id == user.id))}
    out = [_tut_out(t, views.get(t.id)) for t in rows]
    if user.role == "admin":
        counts = Counter(db.scalars(select(TutorialView.tutorial_id)).all())
        done = Counter(db.scalars(select(TutorialView.tutorial_id).where(TutorialView.completed.is_(True))).all())
        for o in out:
            o["views"], o["completions"] = counts[o["id"]], done[o["id"]]
    return {"categories": TUTORIAL_CATEGORIES, "tutorials": out}


def _check_tutorial(body):
    if not body.url.startswith(("https://", "http://", "/media/video/")):
        raise HTTPException(400, "Video URL must start with https:// (or pick a library video)")
    body.roles = [r for r in body.roles if r in ROLES]


@router.post("/tutorials", tags=["tutorials"])
def create_tutorial(body: TutorialIn, db: Session = Depends(get_db), user=Depends(require("admin"))):
    _check_tutorial(body)
    t = Tutorial(**body.model_dump())
    db.add(t)
    audit(db, user.id, "tutorial.create", body.title)
    db.commit()
    return _tut_out(t)


@router.patch("/tutorials/{tutorial_id}", tags=["tutorials"])
def edit_tutorial(tutorial_id: str, body: TutorialIn, db: Session = Depends(get_db), user=Depends(require("admin"))):
    t = db.get(Tutorial, tutorial_id)
    if not t:
        raise HTTPException(404, "Not found")
    _check_tutorial(body)
    for k, v in body.model_dump().items():
        setattr(t, k, v)
    db.commit()
    return _tut_out(t)


@router.delete("/tutorials/{tutorial_id}", tags=["tutorials"])
def delete_tutorial(tutorial_id: str, db: Session = Depends(get_db), user=Depends(require("admin"))):
    t = db.get(Tutorial, tutorial_id)
    if t:
        db.delete(t)
        db.commit()
    return {"ok": True}


@router.post("/tutorials/{tutorial_id}/view", tags=["tutorials"])
def view_tutorial(tutorial_id: str, completed: bool = False, db: Session = Depends(get_db), user=Depends(current_user)):
    if not db.get(Tutorial, tutorial_id):
        raise HTTPException(404, "Not found")
    v = db.scalar(select(TutorialView).where(TutorialView.tutorial_id == tutorial_id, TutorialView.user_id == user.id))
    if not v:
        v = TutorialView(tutorial_id=tutorial_id, user_id=user.id)
        db.add(v)
    v.completed = v.completed or completed
    db.commit()
    return {"ok": True}


# ------------------------------------------------------------------ reports
@router.get("/reports/overview", tags=["reports"])
def reports_overview(days: int = 30, db: Session = Depends(get_db), user=Depends(current_user)):
    """Attendance, exam and fee figures for what this user may see (admin: all; teacher: own classes; parent: children)."""
    since = (date.today() - timedelta(days=max(1, min(days, 400)))).isoformat()
    if user.role == "admin":
        classes = db.scalars(select(ClassGroup)).all()
        student_ids = None
    elif user.role in STAFF:
        classes = _my_classes(db, user)
        student_ids = {m.student_id for c in classes for m in db.scalars(select(ClassMember).where(ClassMember.class_id == c.id))}
        if user.role in OFFICE:
            student_ids |= visible_student_ids(db, user)
    else:  # parent → children, student → self, business / individual → none
        student_ids = visible_student_ids(db, user)
        cls = _class_ids_of_students(db, student_ids)
        classes = db.scalars(select(ClassGroup).where(ClassGroup.id.in_(cls))).all() if cls else []
    att_q = select(AttendanceRecord).where(AttendanceRecord.day >= since)
    if user.role != "admin":
        att_q = att_q.where(AttendanceRecord.class_id.in_([c.id for c in classes] or [""]))
    if user.role not in ("admin", *STAFF):
        att_q = att_q.where(AttendanceRecord.student_id.in_(student_ids or {""}))
    att = db.scalars(att_q).all()
    per_class = []
    for c in classes:
        rec = [r for r in att if r.class_id == c.id]
        exams = db.scalars(select(Exam).where(Exam.class_id == c.id)).all()
        pcts = []
        for e in exams:
            rq = select(ExamResult).where(ExamResult.exam_id == e.id, ExamResult.marks.is_not(None))
            if user.role not in ("admin", *STAFF):
                rq = rq.where(ExamResult.student_id.in_(student_ids or {""}))
            pcts += [100 * r.marks / e.max_marks for r in db.scalars(rq)]
        per_class.append({"class_id": c.id, "class": c.name, "students": len(_members(db, c.id)),
                          "attendance": _attendance_summary(rec), "exams": len(exams),
                          "average_pct": round(sum(pcts) / len(pcts), 1) if pcts else None})
    out = {"since": since, "role": user.role, "attendance": _attendance_summary(att), "classes": per_class,
           "students": len(student_ids) if student_ids is not None else db.query(Student).count()}
    if user.role in ("admin", "parent", "student", *OFFICE):
        inv_q = select(Invoice).where(Invoice.status != "cancelled")
        if user.role != "admin":
            inv_q = inv_q.where(Invoice.student_id.in_(student_ids or {""}))
        inv = db.scalars(inv_q).all()
        out["fees"] = {"billed": round(sum(i.amount for i in inv), 2), "collected": round(sum(i.paid_amount for i in inv), 2),
                       "outstanding": round(sum(i.amount - i.paid_amount for i in inv if i.status == "due"), 2),
                       "overdue": sum(1 for i in inv if i.status == "due" and i.due_date and i.due_date < date.today().isoformat())}
    if user.role in ("admin", *OFFICE):
        eq = select(Enquiry.status)
        if user.role != "admin":
            eq = eq.where(Enquiry.center_id == user.center_id)
        st = db.scalars(eq).all()
        out["enquiries"] = {s: st.count(s) for s in ENQUIRY_STATUS}
        conv = st.count("converted")
        out["enquiries"]["conversion_pct"] = round(100 * conv / len(st), 1) if st else None
    if user.role in ("parent", "student"):
        kids = db.scalars(select(Student).where(Student.id.in_(student_ids or {""}))).all()
        out["children"] = [{**_st(k), "attendance": _attendance_summary([r for r in att if r.student_id == k.id])} for k in kids]
    return out
