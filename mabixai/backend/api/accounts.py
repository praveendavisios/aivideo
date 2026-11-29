"""Auth, users, students (parent-owned), classes (teacher-owned) and devices."""
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import get_db, utcnow
from ..models import Center, ClassGroup, ClassMember, Device, Student, User
from ..security import (BUSINESS_ROLES, CAN_CREATE, INSTITUTE_ROLES, OFFICE, ORG_ADMINS, ROLES, STAFF, audit,
                        authenticate, current_user, get_student_for, hash_password, issue_token, new_device_token,
                        require, revoke_token, sha256, visible_student_ids)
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
    student_id: str | None = None  # role "student": the student profile this login belongs to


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
    kind: str = "institute"   # institute | business
    subtype: str | None = "tuition"  # tuition | school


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


class DeviceIn(BaseModel):
    device_id: str = Field(pattern=r"^[A-Za-z0-9_\-]{3,64}$")
    name: str = "Mab Cat"
    student_id: str | None = None


def user_out(u):
    return {"id": u.id, "email": u.email, "name": u.name, "role": u.role, "center_id": u.center_id,
            "active": u.active, "created_at": u.created_at}


def _check_role_for_org(db, role, center_id):
    """Institute roles belong to institutes, business roles to businesses."""
    if not center_id:
        if role in ("owner", "institute_admin", "business_owner", "team_member"):
            raise HTTPException(400, "Choose the organization this account belongs to")
        return
    c = db.get(Center, center_id)
    if not c:
        raise HTTPException(400, "Organization not found")
    kind = c.kind or "institute"
    if role in BUSINESS_ROLES and kind != "business":
        raise HTTPException(400, "Business roles must belong to a business")
    if role in INSTITUTE_ROLES and kind != "institute":
        raise HTTPException(400, "Institute roles must belong to an institute")


def _managed_user(db, actor, user_id):
    """A user the actor may edit: anyone for admin; for org admins, people of their organization they could create."""
    u = db.get(User, user_id)
    if not u:
        raise HTTPException(404, "User not found")
    if actor.role == "admin":
        return u
    if not actor.center_id or u.center_id != actor.center_id or u.role not in CAN_CREATE.get(actor.role, ()):
        raise HTTPException(404, "User not found")
    return u


def student_out(s):
    return {"id": s.id, "display_name": s.display_name, "grade": s.grade, "age": s.age, "level": s.level,
            "preferred_language": s.preferred_language, "subjects": s.subjects, "persona": s.persona,
            "consent_learning": s.consent_learning, "consent_audio": s.consent_audio,
            "daily_limit_minutes": s.daily_limit_minutes, "center_id": s.center_id, "parent_id": s.parent_id}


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
def create_user(body: UserIn, db: Session = Depends(get_db), admin=Depends(require(*OFFICE, "business_owner"))):
    """Admin: any account. Institute owner: admins, teachers, parents, students. Institute admin: parents,
    students. Business owner: team members. Non-admins always create inside their own organization."""
    if body.role not in ROLES:
        raise HTTPException(400, f"role must be one of {ROLES}")
    if admin.role != "admin":
        if body.role not in CAN_CREATE.get(admin.role, ()):
            raise HTTPException(403, f"You can create: {', '.join(CAN_CREATE.get(admin.role, ())) or 'nobody'}")
        body.center_id = admin.center_id
    if "@" not in body.email:
        raise HTTPException(400, "Enter a valid email")
    if db.scalar(select(User).where(User.email == body.email.lower())):
        raise HTTPException(409, "Email already registered")
    _check_role_for_org(db, body.role, body.center_id)
    st = None
    if body.role == "student":
        if not body.student_id:
            raise HTTPException(400, "Choose the student profile this login is for")
        st = get_student_for(db, admin, body.student_id, write=True)
        if st.user_id:
            raise HTTPException(409, "This student already has a login")
        body.center_id = body.center_id or st.center_id
    u = User(email=body.email.lower(), name=body.name or (st.display_name if st else ""), role=body.role,
             password_hash=hash_password(body.password), center_id=body.center_id)
    db.add(u)
    db.flush()
    if st:
        st.user_id = u.id
    if body.role in ("owner", "business_owner") and body.center_id:
        c = db.get(Center, body.center_id)
        if c and not c.owner_id:
            c.owner_id = u.id
    audit(db, admin.id, "user.create", u.email, role=body.role, center=body.center_id)
    db.commit()
    return user_out(u)


@router.get("/users", tags=["auth"])
def list_users(role: str | None = None, db: Session = Depends(get_db),
               user=Depends(require(*STAFF, "business_owner"))):
    """Admin: everyone. Teacher: parents/teachers of their own center (to link students)."""
    q = select(User).order_by(User.created_at.desc())
    if role:
        q = q.where(User.role == role)
    if user.role != "admin":
        q = q.where(User.center_id == user.center_id) if user.center_id else q.where(User.id == user.id)
    return [user_out(u) for u in db.scalars(q)]


@router.patch("/users/{user_id}", tags=["auth"])
def edit_user(user_id: str, body: UserEdit, db: Session = Depends(get_db),
              admin=Depends(require(*OFFICE, "business_owner"))):
    u = _managed_user(db, admin, user_id)
    if admin.role != "admin":
        body.center_id = None  # organization admins cannot move people to another organization
    if body.role is not None:
        if body.role not in ROLES:
            raise HTTPException(400, f"role must be one of {ROLES}")
        if admin.role != "admin" and body.role not in CAN_CREATE.get(admin.role, ()):
            raise HTTPException(403, "You cannot give that role")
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
    if body.role is not None or body.center_id is not None:
        _check_role_for_org(db, u.role, u.center_id)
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
            "kind": c.kind or "institute", "subtype": c.subtype or ("tuition" if (c.kind or "institute") == "institute" else None),
            "owner_id": c.owner_id,
            "teachers": db.query(User).filter(User.center_id == c.id, User.role == "teacher").count(),
            "members": db.query(User).filter(User.center_id == c.id).count(),
            "students": db.query(Student).filter(Student.center_id == c.id).count()}


def _clean_center(body):
    if body.kind not in ("institute", "business"):
        raise HTTPException(400, "kind must be institute or business")
    body.subtype = (body.subtype if body.subtype in ("tuition", "school") else "tuition") if body.kind == "institute" else None


@router.get("/centers", tags=["centers"])
def list_centers(db: Session = Depends(get_db), user=Depends(current_user)):
    q = select(Center).order_by(Center.name)
    if user.role != "admin":
        q = q.where(Center.id == user.center_id)
    return [center_out(db, c) for c in db.scalars(q)]


@router.post("/centers", tags=["centers"])
def create_center(body: CenterIn, db: Session = Depends(get_db), admin=Depends(require("admin"))):
    _clean_center(body)
    c = Center(**body.model_dump())
    db.add(c)
    audit(db, admin.id, "center.create", c.id, name=c.name)
    db.commit()
    return center_out(db, c)


@router.patch("/centers/{center_id}", tags=["centers"])
def edit_center(center_id: str, body: CenterIn, db: Session = Depends(get_db), admin=Depends(require(*ORG_ADMINS))):
    """Admin: any organization. Owners: their own (name, location, contact, sub-type)."""
    c = db.get(Center, center_id)
    if not c or (admin.role != "admin" and c.id != admin.center_id):
        raise HTTPException(404, "Center not found")
    if admin.role != "admin":
        body.kind, body.active = c.kind or "institute", c.active
    _clean_center(body)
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
def create_student(body: StudentIn, db: Session = Depends(get_db), user=Depends(require("parent", *OFFICE))):
    data = body.model_dump()
    parent_id = data.pop("parent_id") or user.id
    if user.role == "parent":
        parent_id = user.id  # parents can only add their own children
    else:
        if user.role in OFFICE:
            data["center_id"] = user.center_id  # the institute office adds students to its own institute
        p = db.get(User, parent_id)
        if not p or p.role not in ("parent", "admin") or (user.role in OFFICE and p.center_id != user.center_id
                                                           and p.role != "admin"):
            raise HTTPException(400, "parent_id must be a parent account of your institute")
        if user.role in OFFICE and p.role == "admin":
            raise HTTPException(400, "Choose the child's parent (create the parent account first)")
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
    if user.role in ("admin", *OFFICE) and parent_id:
        p = db.get(User, parent_id)
        if not p or p.role not in ("parent", "admin") or (user.role in OFFICE and p.center_id != user.center_id):
            raise HTTPException(400, "parent_id must be a parent account")
        s.parent_id = parent_id
    if user.role in OFFICE:
        data["center_id"] = user.center_id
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
    audit(db, user.id, "student.consent", s.id, learning=body.learning, audio=s.consent_audio)
    db.commit()
    return student_out(s)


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
def create_class(name: str, teacher_id: str | None = None, db: Session = Depends(get_db), user=Depends(require(*STAFF))):
    """Teachers create their own classes; the institute office creates classes for a teacher of the institute."""
    tid = user.id
    if user.role in ("admin", *OFFICE) and teacher_id:
        t = db.get(User, teacher_id)
        if not t or t.role != "teacher" or (user.role != "admin" and t.center_id != user.center_id):
            raise HTTPException(400, "teacher_id must be a teacher of your institute")
        tid = t.id
    c = ClassGroup(teacher_id=tid, name=name[:100], center_id=db.get(User, tid).center_id)
    db.add(c)
    db.commit()
    return {"id": c.id, "name": c.name, "join_code": c.join_code}


@router.get("/classes", tags=["classes"])
def list_classes(db: Session = Depends(get_db), user=Depends(require(*STAFF))):
    out = []
    if user.role == "admin":
        q = select(ClassGroup)
    elif user.role in OFFICE:
        q = select(ClassGroup).where(ClassGroup.center_id == user.center_id) if user.center_id else select(ClassGroup).where(ClassGroup.id == "")
    else:
        q = select(ClassGroup).where(ClassGroup.teacher_id == user.id)
    for c in db.scalars(q):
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
            "last_seen": d.last_seen, "firmware": d.firmware}


@router.post("/devices", tags=["devices"])
def register_device(body: DeviceIn, db: Session = Depends(get_db), user=Depends(require("parent", *ORG_ADMINS))):
    """Register a RoboCat. The device token is returned ONCE — store it in the robot's secure storage."""
    if db.get(Device, body.device_id):
        raise HTTPException(409, "Device id already registered")
    if body.student_id:
        get_student_for(db, user, body.student_id, write=True)
    token = new_device_token()
    d = Device(id=body.device_id, owner_id=user.id, name=body.name, student_id=body.student_id, token_hash=sha256(token))
    db.add(d)
    audit(db, user.id, "device.register", d.id)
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
