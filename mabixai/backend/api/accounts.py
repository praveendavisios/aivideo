"""Auth, users, students (parent-owned), classes (teacher-owned) and devices."""
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db, utcnow
from ..models import Center, ClassGroup, ClassMember, Device, Student, User
from ..security import (ROLES, audit, authenticate, current_user, get_student_for, hash_password, issue_token,
                        new_device_token, require, revoke_token, sha256, visible_student_ids)
from ..teaching import student_engine

router = APIRouter(prefix="/api/v1")
_attempts = {}


class LoginIn(BaseModel):
    email: str
    password: str


class UserIn(BaseModel):
    email: str
    name: str = ""
    role: str
    password: str = Field(min_length=6)
    center_id: str | None = None


class UserEdit(BaseModel):
    name: str | None = None
    role: str | None = None
    center_id: str | None = None
    active: bool | None = None
    password: str | None = Field(default=None, min_length=6)


class CenterIn(BaseModel):
    name: str = Field(min_length=2, max_length=200)
    location: str = ""
    contact: str = ""
    active: bool = True


class StudentIn(BaseModel):
    display_name: str = Field(min_length=1, max_length=60)
    grade: str = ""
    age: int | None = Field(default=None, ge=3, le=18)
    preferred_language: str = "en"
    subjects: list[str] = []
    persona: str = "friendly"
    daily_limit_minutes: int = Field(default=60, ge=0, le=600)
    center_id: str | None = None
    parent_id: str | None = None  # admin only: link the child to a parent account


class ConsentIn(BaseModel):
    learning: bool
    audio: bool
    training: bool | None = None  # anonymised, educator-reviewed examples may be used to evaluate/improve the AI


class DeviceIn(BaseModel):
    device_id: str = Field(pattern=r"^[A-Za-z0-9_\-]{3,64}$")
    name: str = "Mab Cat"
    student_id: str | None = None
    kind: str = Field("robot", pattern=r"^(robot|camera)$")  # a camera module sees for one robot (paired_device_id)
    paired_device_id: str | None = None


class CameraConsentIn(BaseModel):
    camera: bool          # the camera may be used during lessons (no pictures are kept)
    affect: bool = False  # attention and expression cues are read from it, to adjust the help (never said to the child)
    sign: bool = False    # sign language (ISL/ASL) is read from it


def user_out(u):
    return {"id": u.id, "email": u.email, "name": u.name, "role": u.role, "center_id": u.center_id,
            "active": u.active, "created_at": u.created_at}


def student_out(s):
    return {"id": s.id, "display_name": s.display_name, "grade": s.grade, "age": s.age, "level": s.level,
            "preferred_language": s.preferred_language, "subjects": s.subjects, "persona": s.persona,
            "consent_learning": s.consent_learning, "consent_audio": s.consent_audio,
            "consent_training": bool(s.consent_training),
            "consent_camera": bool(s.consent_camera), "consent_affect": bool(s.consent_affect),
            "consent_sign": bool(s.consent_sign),
            "daily_limit_minutes": s.daily_limit_minutes, "center_id": s.center_id, "parent_id": s.parent_id,
            "curiosity_mode": bool(s.curiosity_mode), "accessibility_needs": (s.accessibility or {}).get("needs") or []}


# ------------------------------------------------------------------ auth
@router.post("/auth/login", tags=["auth"])
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    import time
    ip = request.client.host if request.client else "?"
    recent = [t for t in _attempts.get(ip, []) if time.time() - t < 300]
    if len(recent) >= 10:
        raise HTTPException(429, "Too many attempts — try again in a few minutes")
    u = authenticate(db, body.email, body.password)
    if not u:
        _attempts[ip] = recent + [time.time()]
        audit(db, "anonymous", "auth.failed", body.email.lower()[:120])
        db.commit()
        raise HTTPException(401, "Invalid email or password")
    token = issue_token(db, u)
    audit(db, u.id, "auth.login")
    db.commit()
    return {"token": token, "user": user_out(u)}


@router.post("/auth/logout", tags=["auth"])
def logout(authorization: str = Header(default=""), db: Session = Depends(get_db), user=Depends(current_user)):
    revoke_token(db, authorization[7:])
    return {"ok": True}


@router.get("/auth/me", tags=["auth"])
def me(user=Depends(current_user)):
    return user_out(user)


@router.post("/users", tags=["auth"])
def create_user(body: UserIn, db: Session = Depends(get_db), admin=Depends(require("admin"))):
    if body.role not in ROLES:
        raise HTTPException(400, f"role must be one of {ROLES}")
    if db.scalar(select(User).where(User.email == body.email.lower())):
        raise HTTPException(409, "Email already registered")
    if body.center_id and not db.get(Center, body.center_id):
        raise HTTPException(400, "Center not found")
    u = User(email=body.email.lower(), name=body.name, role=body.role, password_hash=hash_password(body.password),
             center_id=body.center_id)
    db.add(u)
    audit(db, admin.id, "user.create", u.email, role=body.role)
    db.commit()
    return user_out(u)


@router.get("/users", tags=["auth"])
def list_users(role: str | None = None, db: Session = Depends(get_db), user=Depends(require("teacher"))):
    """Admin: everyone. Teacher: parents/teachers of their own center (to link students)."""
    q = select(User).order_by(User.created_at.desc())
    if role:
        q = q.where(User.role == role)
    if user.role != "admin":
        q = q.where(User.center_id == user.center_id) if user.center_id else q.where(User.id == user.id)
    return [user_out(u) for u in db.scalars(q)]


@router.patch("/users/{user_id}", tags=["auth"])
def edit_user(user_id: str, body: UserEdit, db: Session = Depends(get_db), admin=Depends(require("admin"))):
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found")
    if body.role is not None:
        if body.role not in ROLES:
            raise HTTPException(400, f"role must be one of {ROLES}")
        if u.id == admin.id and body.role != "admin":
            raise HTTPException(400, "You cannot remove your own admin role")
        u.role = body.role
    if body.active is not None:
        if u.id == admin.id and not body.active:
            raise HTTPException(400, "You cannot deactivate yourself")
        u.active = body.active
    if body.center_id is not None:
        if body.center_id and not db.get(Center, body.center_id):
            raise HTTPException(400, "Center not found")
        u.center_id = body.center_id or None
    if body.name is not None:
        u.name = body.name[:200]
    if body.password:
        u.password_hash = hash_password(body.password)
    audit(db, admin.id, "user.update", u.id, role=u.role, active=u.active, center=u.center_id,
          password_reset=bool(body.password))
    db.commit()
    return user_out(u)


# ---------------------------------------------------------------- centers
def center_out(db, c):
    return {"id": c.id, "name": c.name, "location": c.location, "contact": c.contact, "active": c.active,
            "teachers": db.query(User).filter(User.center_id == c.id, User.role == "teacher").count(),
            "students": db.query(Student).filter(Student.center_id == c.id).count()}


@router.get("/centers", tags=["centers"])
def list_centers(db: Session = Depends(get_db), user=Depends(current_user)):
    q = select(Center).order_by(Center.name)
    if user.role != "admin":
        q = q.where(Center.id == user.center_id)
    return [center_out(db, c) for c in db.scalars(q)]


@router.post("/centers", tags=["centers"])
def create_center(body: CenterIn, db: Session = Depends(get_db), admin=Depends(require("admin"))):
    c = Center(**body.model_dump())
    db.add(c)
    audit(db, admin.id, "center.create", c.id, name=c.name)
    db.commit()
    return center_out(db, c)


@router.patch("/centers/{center_id}", tags=["centers"])
def edit_center(center_id: str, body: CenterIn, db: Session = Depends(get_db), admin=Depends(require("admin"))):
    c = db.get(Center, center_id)
    if not c:
        raise HTTPException(404, "Center not found")
    for k, v in body.model_dump().items():
        setattr(c, k, v)
    audit(db, admin.id, "center.update", c.id)
    db.commit()
    return center_out(db, c)


@router.delete("/centers/{center_id}", tags=["centers"])
def delete_center(center_id: str, db: Session = Depends(get_db), admin=Depends(require("admin"))):
    c = db.get(Center, center_id)
    if not c:
        raise HTTPException(404, "Center not found")
    if db.query(Student).filter(Student.center_id == c.id).count() or db.query(User).filter(User.center_id == c.id).count():
        raise HTTPException(409, "Move or remove this center's users and students first")
    db.delete(c)
    audit(db, admin.id, "center.delete", center_id)
    db.commit()
    return {"ok": True}


# --------------------------------------------------------------- students
@router.get("/students", tags=["students"])
def list_students(db: Session = Depends(get_db), user=Depends(current_user)):
    ids = visible_student_ids(db, user)
    q = select(Student) if ids is None else select(Student).where(Student.id.in_(ids or {""}))
    return [student_out(s) for s in db.scalars(q)]


@router.post("/students", tags=["students"])
def create_student(body: StudentIn, db: Session = Depends(get_db), user=Depends(require("parent"))):
    data = body.model_dump()
    parent_id = data.pop("parent_id") or user.id
    if user.role != "admin":
        parent_id = user.id  # parents can only add their own children
    else:
        p = db.get(User, parent_id)
        if not p or p.role not in ("parent", "admin"):
            raise HTTPException(400, "parent_id must be a parent account")
    if data.get("center_id") and not db.get(Center, data["center_id"]):
        raise HTTPException(400, "Center not found")
    s = Student(parent_id=parent_id, **data)
    db.add(s)
    audit(db, user.id, "student.create", s.id)
    db.commit()
    return student_out(s)


@router.patch("/students/{student_id}", tags=["students"])
def update_student(student_id: str, body: StudentIn, db: Session = Depends(get_db), user=Depends(current_user)):
    s = get_student_for(db, user, student_id, write=True)
    data = body.model_dump()
    parent_id = data.pop("parent_id")
    if user.role == "admin" and parent_id:
        p = db.get(User, parent_id)
        if not p or p.role not in ("parent", "admin"):
            raise HTTPException(400, "parent_id must be a parent account")
        s.parent_id = parent_id
    for k, v in data.items():
        setattr(s, k, v)
    audit(db, user.id, "student.update", s.id)
    db.commit()
    return student_out(s)


@router.put("/students/{student_id}/consent", tags=["students"])
def set_consent(student_id: str, body: ConsentIn, db: Session = Depends(get_db), user=Depends(current_user)):
    s = get_student_for(db, user, student_id, write=True)
    if user.role not in ("parent", "admin"):
        raise HTTPException(403, "Only the parent can give consent")
    s.consent_learning, s.consent_audio, s.consent_at = body.learning, body.audio and body.learning, utcnow()
    if body.training is not None:
        s.consent_training = bool(body.training and body.learning)
    if not body.learning:  # no tutoring: no camera either
        s.consent_camera = s.consent_affect = s.consent_sign = False
    audit(db, user.id, "student.consent", s.id, learning=body.learning, audio=s.consent_audio,
          training=s.consent_training)
    db.commit()
    return student_out(s)


@router.put("/students/{student_id}/camera-consent", tags=["students"])
def set_camera_consent(student_id: str, body: CameraConsentIn, db: Session = Depends(get_db),
                       user=Depends(current_user)):
    """Three separate permissions, all off until a parent turns them on. Cues and signs need the camera, and the
    camera needs consent to tutoring. No picture is ever stored; see docs/mabcat/VISION.md."""
    s = get_student_for(db, user, student_id, write=True)
    if user.role not in ("parent", "admin"):
        raise HTTPException(403, "Only the parent can give consent")
    if body.camera and not s.consent_learning:
        raise HTTPException(400, "Give consent to tutoring before turning on the camera")
    s.consent_camera = bool(body.camera)
    s.consent_affect = bool(body.camera and body.affect)
    s.consent_sign = bool(body.camera and body.sign)
    audit(db, user.id, "student.camera_consent", s.id, camera=s.consent_camera, affect=s.consent_affect,
          sign=s.consent_sign)
    db.commit()
    return student_out(s)


class CuriosityIn(BaseModel):
    enabled: bool


@router.put("/students/{student_id}/curiosity", tags=["students"])
def set_curiosity(student_id: str, body: CuriosityIn, db: Session = Depends(get_db), user=Depends(current_user)):
    """Curiosity mode on or off. Only the child's parent, a teacher who teaches the child, or an admin.
    Off (the default): Mab Cat answers only from the assigned curricula."""
    s = get_student_for(db, user, student_id, write=False)
    if user.role not in ("parent", "teacher", "admin") or (user.role == "parent" and s.parent_id != user.id):
        raise HTTPException(403, "Only the child's parent or teacher can change curiosity mode")
    s.curiosity_mode = body.enabled
    audit(db, user.id, "student.curiosity", s.id, enabled=body.enabled)
    db.commit()
    return student_out(s)


@router.get("/students/{student_id}/accessibility", tags=["students"])
def get_accessibility(student_id: str, db: Session = Depends(get_db), user=Depends(current_user)):
    """The child's accessibility profile: needs, hand-set settings, notes, and the settings in force."""
    from ..teaching import accessibility
    return accessibility.out(get_student_for(db, user, student_id))


@router.put("/students/{student_id}/accessibility", tags=["students"])
def set_accessibility(student_id: str, body: dict, db: Session = Depends(get_db), user=Depends(current_user)):
    """Set the profile ({"needs": [...], "settings": {...}, "notes": "..."}). The child's parent, a teacher who
    teaches the child, or an admin; audited. Takes effect from the next lesson (open screens are told)."""
    from ..teaching import accessibility
    s = get_student_for(db, user, student_id, write=False)
    if user.role not in ("parent", "teacher", "admin") or (user.role == "parent" and s.parent_id != user.id):
        raise HTTPException(403, "Only the child's parent or teacher can change the accessibility profile")
    try:
        s.accessibility = accessibility.clean(body)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    audit(db, user.id, "student.accessibility", s.id, needs=s.accessibility["needs"],
          settings=sorted(s.accessibility["settings"]))
    db.commit()
    from ..curriculum import materials
    if materials.notify_student:  # open teaching screens restyle themselves at once
        materials.notify_student(s.id, {"type": "accessibility_changed", "student_id": s.id,
                                        "accessibility": accessibility.effective(s)})
    return accessibility.out(s)


@router.delete("/students/{student_id}", tags=["students"])
def delete_student(student_id: str, db: Session = Depends(get_db), user=Depends(current_user)):
    """Deletes the profile and all learning data (right to erasure)."""
    s = get_student_for(db, user, student_id, write=True)
    db.delete(s)
    audit(db, user.id, "student.delete", student_id)
    db.commit()
    return {"ok": True}


@router.get("/students/{student_id}/progress", tags=["students"])
def student_progress(student_id: str, db: Session = Depends(get_db), user=Depends(current_user)):
    s = get_student_for(db, user, student_id)
    return student_engine.summary(db, s) | {"revision": student_engine.revision_list(db, s),
                                            "minutes_today": round(student_engine.minutes_today(db, s), 1)}


# ---------------------------------------------------------------- classes
@router.post("/classes", tags=["classes"])
def create_class(name: str, db: Session = Depends(get_db), user=Depends(require("teacher"))):
    c = ClassGroup(teacher_id=user.id, name=name[:100])
    db.add(c)
    db.commit()
    return {"id": c.id, "name": c.name, "join_code": c.join_code}


@router.get("/classes", tags=["classes"])
def list_classes(db: Session = Depends(get_db), user=Depends(require("teacher"))):
    out = []
    for c in db.scalars(select(ClassGroup).where(ClassGroup.teacher_id == user.id) if user.role != "admin" else select(ClassGroup)):
        members = db.scalars(select(Student).join(ClassMember, ClassMember.student_id == Student.id)
                             .where(ClassMember.class_id == c.id)).all()
        out.append({"id": c.id, "name": c.name, "join_code": c.join_code, "students": [student_out(s) for s in members]})
    return out


@router.post("/classes/join", tags=["classes"])
def join_class(join_code: str, student_id: str, db: Session = Depends(get_db), user=Depends(require("parent"))):
    """A parent enrols their child in a teacher's class (shares progress with that teacher)."""
    s = get_student_for(db, user, student_id, write=True)
    c = db.scalar(select(ClassGroup).where(ClassGroup.join_code == join_code.strip().upper()))
    if not c:
        raise HTTPException(404, "Class code not found")
    if not db.scalar(select(ClassMember).where(ClassMember.class_id == c.id, ClassMember.student_id == s.id)):
        db.add(ClassMember(class_id=c.id, student_id=s.id))
    audit(db, user.id, "class.join", c.id, student=s.id)
    db.commit()
    return {"ok": True, "class": c.name}


# ---------------------------------------------------------------- devices
def device_out(d):
    return {"id": d.id, "name": d.name, "student_id": d.student_id, "enabled": d.enabled,
            "last_seen": d.last_seen, "firmware": d.firmware, "kind": d.kind or "robot",
            "paired_device_id": d.paired_device_id}


@router.post("/devices", tags=["devices"])
def register_device(body: DeviceIn, db: Session = Depends(get_db), user=Depends(require("parent"))):
    """Register a RoboCat. The device token is returned ONCE — store it in the robot's secure storage."""
    if db.get(Device, body.device_id):
        raise HTTPException(409, "Device id already registered")
    if body.student_id:
        get_student_for(db, user, body.student_id, write=True)
    paired = None
    if body.kind == "camera":  # a camera sees for one of this parent's own robots, and teaches nobody itself
        robot = db.get(Device, body.paired_device_id or "")
        if not robot or robot.owner_id != user.id or (robot.kind or "robot") != "robot":
            raise HTTPException(400, "paired_device_id must be one of your own robots")
        paired = robot.id
    elif body.paired_device_id:
        raise HTTPException(400, "Only a camera is paired with a robot")
    token = new_device_token()
    d = Device(id=body.device_id, owner_id=user.id, name=body.name, student_id=None if paired else body.student_id,
               token_hash=sha256(token), kind=body.kind, paired_device_id=paired)
    db.add(d)
    audit(db, user.id, "device.register", d.id, kind=body.kind, paired=paired)
    db.commit()
    return device_out(d) | {"device_token": token}


@router.get("/devices", tags=["devices"])
def list_devices(db: Session = Depends(get_db), user=Depends(current_user)):
    q = select(Device) if user.role == "admin" else select(Device).where(Device.owner_id == user.id)
    return [device_out(d) for d in db.scalars(q)]


def _own_device(db, user, device_id):
    d = db.get(Device, device_id)
    if not d or (d.owner_id != user.id and user.role != "admin"):
        raise HTTPException(404, "Device not found")
    return d


@router.patch("/devices/{device_id}", tags=["devices"])
def update_device(device_id: str, student_id: str | None = None, enabled: bool | None = None, name: str | None = None,
                  db: Session = Depends(get_db), user=Depends(current_user)):
    d = _own_device(db, user, device_id)
    if student_id is not None:
        if student_id:
            get_student_for(db, user, student_id, write=True)
        d.student_id = student_id or None
    if enabled is not None:
        d.enabled = enabled
    if name:
        d.name = name[:100]
    audit(db, user.id, "device.update", d.id, enabled=d.enabled, student=d.student_id)
    db.commit()
    return device_out(d)


@router.post("/devices/{device_id}/rotate-token", tags=["devices"])
def rotate_device_token(device_id: str, db: Session = Depends(get_db), user=Depends(current_user)):
    d = _own_device(db, user, device_id)
    token = new_device_token()
    d.token_hash = sha256(token)
    audit(db, user.id, "device.rotate_token", d.id)
    db.commit()
    return {"device_token": token}


@router.delete("/devices/{device_id}", tags=["devices"])
def delete_device(device_id: str, db: Session = Depends(get_db), user=Depends(current_user)):
    d = _own_device(db, user, device_id)
    db.delete(d)
    audit(db, user.id, "device.delete", device_id)
    db.commit()
    return {"ok": True}
