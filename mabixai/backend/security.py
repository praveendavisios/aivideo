"""Authentication, role-based access, device auth, student isolation and audit logging."""
import hashlib
import hmac
import logging
import secrets
from datetime import timedelta

from fastapi import Depends, Header, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session
from werkzeug.security import check_password_hash, generate_password_hash

from .config import settings
from .db import get_db, utcnow
from .models import ApiKey, ApiToken, AuditLog, Center, ClassGroup, ClassMember, Device, Student, User

log = logging.getLogger("mabcat.security")
# Super Admin, institute roles, business roles, individuals (Admin Panel spec §1)
ROLES = ("admin", "owner", "institute_admin", "teacher", "student", "parent", "business_owner", "team_member", "user")
OFFICE = ("owner", "institute_admin")          # institute office: sees the whole institute
STAFF = ("teacher", "owner", "institute_admin")  # runs classes, attendance, exams
ORG_ADMINS = ("owner", "business_owner")       # manages their organization's people, keys and settings
INSTITUTE_ROLES = ("owner", "institute_admin", "teacher", "student", "parent")
BUSINESS_ROLES = ("business_owner", "team_member")
# which accounts each role may create (always inside its own organization)
CAN_CREATE = {
    "owner": ("institute_admin", "teacher", "parent", "student"),
    "institute_admin": ("parent", "student"),
    "business_owner": ("team_member",),
}


def sha256(s):
    return hashlib.sha256(s.encode()).hexdigest()


def hash_password(pw):
    if len(pw) < 8 and settings.IS_PRODUCTION:
        raise ValueError("Password must be at least 8 characters")
    return generate_password_hash(pw)


def audit(db, actor, action, target="", **detail):
    db.add(AuditLog(actor=str(actor), action=action, target=str(target), detail=detail))


def bootstrap_admin(db):
    if db.scalar(select(User).where(User.role == "admin")):
        return
    if not settings.ADMIN_PASSWORD:
        log.warning("No admin user and MABCAT_ADMIN_PASSWORD unset — create one before use")
        return
    db.add(User(email=settings.ADMIN_EMAIL, name="Administrator", role="admin",
                password_hash=generate_password_hash(settings.ADMIN_PASSWORD)))
    db.commit()


def authenticate(db, email, password):
    user = db.scalar(select(User).where(User.email == email.strip().lower()))
    if not user or not user.active or not check_password_hash(user.password_hash, password):
        return None
    return user


def issue_token(db, user):
    raw = secrets.token_urlsafe(32)
    db.add(ApiToken(token_hash=sha256(raw), user_id=user.id, expires_at=utcnow() + timedelta(hours=settings.TOKEN_HOURS)))
    db.commit()
    return raw


def revoke_token(db, raw):
    t = db.scalar(select(ApiToken).where(ApiToken.token_hash == sha256(raw)))
    if t:
        db.delete(t)
        db.commit()


def _bearer(authorization):
    if authorization and authorization.lower().startswith("bearer "):
        return authorization[7:].strip()
    return None


def user_from_token(db, raw):
    if not raw:
        return None
    t = db.scalar(select(ApiToken).where(ApiToken.token_hash == sha256(raw)))
    if not t or t.expires_at < utcnow():
        return None
    u = db.get(User, t.user_id)
    return u if u and u.active else None


# --- API keys (Developer section) -------------------------------------------------------------
# A key acts as its owner, limited to its scopes. Test keys are the sandbox: read-only.
API_SCOPES = {
    "curriculum:read": "Read curricula, topics, lesson plans and materials",
    "curriculum:write": "Upload curricula, generate lesson plans and materials",
    "students:read": "Read students, classes and centers",
    "students:write": "Create and edit students and classes",
    "school:read": "Read attendance, exams, fees, enquiries, circulars and reports",
    "school:write": "Mark attendance, grade, create invoices, enquiries and circulars",
    "mabcat:read": "Read robots, teaching sessions and analytics",
    "mabcat:control": "Register robots and rotate device tokens",
    "speech:use": "Speech-to-text and text-to-speech",
}
_SCOPE_PATHS = (
    (("/api/v1/curricula", "/api/v1/nodes", "/api/v1/materials", "/api/v1/assignments"), "curriculum"),
    (("/api/v1/students", "/api/v1/classes", "/api/v1/centers"), "students"),  # never /users (emails)
    (("/api/v1/attendance", "/api/v1/exams", "/api/v1/invoices", "/api/v1/enquiries", "/api/v1/circulars",
      "/api/v1/reports", "/api/v1/tutorials"), "school"),
    (("/api/v1/devices", "/api/v1/sessions", "/api/v1/analytics", "/api/v1/health"), "mabcat"),
    (("/api/v1/stt", "/api/v1/audio"), "speech"),
)


def new_api_key(mode):
    raw = f"mbx_{mode}_" + secrets.token_urlsafe(30)
    return raw, raw[:13]


def scope_for(method, path):
    """The scope a request needs, or None when API keys may not call it at all."""
    for prefixes, group in _SCOPE_PATHS:
        if path.startswith(prefixes):
            if group == "speech":
                return "speech:use"
            if group == "mabcat":
                return "mabcat:read" if method == "GET" else "mabcat:control"
            return f"{group}:{'read' if method == 'GET' else 'write'}"
    return None


def user_from_api_key(db, raw, request):
    k = db.scalar(select(ApiKey).where(ApiKey.key_hash == sha256(raw)))
    if not k or k.revoked_at:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or revoked API key")
    if request is not None:
        request.state.api_key_id = k.id  # logged in API usage, including refused calls
    method = request.method if request else "GET"
    path = request.url.path if request else ""
    need = scope_for(method, path)
    if need is None:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "This endpoint cannot be called with an API key")
    if k.mode == "test" and method not in ("GET", "HEAD") and need != "speech:use":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Test keys are read-only (sandbox). Use a live key to write.")
    if need not in (k.scopes or []):
        raise HTTPException(status.HTTP_403_FORBIDDEN, f"API key is missing scope '{need}'")
    u = db.get(User, k.owner_id)
    if not u or not u.active:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "API key owner is inactive")
    k.last_used_at = utcnow()
    db.commit()
    return u


def current_user(request: Request, authorization: str | None = Header(default=None),
                 x_api_key: str | None = Header(default=None), db: Session = Depends(get_db)):
    raw = x_api_key or _bearer(authorization)
    if raw and raw.startswith("mbx_"):
        return user_from_api_key(db, raw, request)
    user = user_from_token(db, raw)
    if not user:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Authentication required",
                            headers={"WWW-Authenticate": "Bearer"})
    return user


def require(*roles):
    def dep(user: User = Depends(current_user)):
        if user.role not in roles and user.role != "admin":
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"Requires role: {', '.join(roles)}")
        return user
    return dep


def visible_student_ids(db, user):
    if user.role == "admin":
        return None  # all
    if user.role == "parent":
        return set(db.scalars(select(Student.id).where(Student.parent_id == user.id)))
    if user.role == "student":
        return set(db.scalars(select(Student.id).where(Student.user_id == user.id)))
    if user.role in OFFICE:
        return set(db.scalars(select(Student.id).where(Student.center_id == user.center_id))) if user.center_id else set()
    if user.role != "teacher":
        return set()  # business and individual accounts have no students
    # teacher: students in their classes, plus students of their center
    q = select(ClassMember.student_id).join(ClassGroup, ClassGroup.id == ClassMember.class_id) \
        .where(ClassGroup.teacher_id == user.id)
    ids = set(db.scalars(q))
    if user.center_id:
        ids |= set(db.scalars(select(Student.id).where(Student.center_id == user.center_id)))
    return ids


def get_student_for(db, user, student_id, write=False, allow_self=False):
    """Fetch a student enforcing isolation.

    Read: admin, the parent, the institute office, teachers of the student, the student themself.
    Write: admin, the parent, the institute office of the student's institute; the student only where
    allow_self (e.g. handing in homework)."""
    st = db.get(Student, student_id)
    if not st:
        raise HTTPException(404, "Student not found")
    if user.role == "admin" or st.parent_id == user.id:
        return st
    if user.role in OFFICE and user.center_id and st.center_id == user.center_id:
        return st
    if user.role == "student" and st.user_id == user.id and (allow_self or not write):
        return st
    if not write and user.role == "teacher" and student_id in visible_student_ids(db, user):
        return st
    raise HTTPException(404, "Student not found")


def org_kind(db, user):
    c = db.get(Center, user.center_id) if user.center_id else None
    return (c.kind or "institute") if c else None


def register_account(db, account_type, name, email, password, org_name="", subtype="tuition"):
    """Self sign-up: an institute owner, a business owner or an individual. Raises ValueError."""
    email = (email or "").strip().lower()
    if account_type not in ("institute", "business", "individual"):
        raise ValueError("Choose an account type")
    if "@" not in email or "." not in email.split("@")[-1] or len(email) > 200:
        raise ValueError("Enter a valid email address")
    if len(password or "") < 8:
        raise ValueError("Password must be at least 8 characters")
    if db.scalar(select(User).where(User.email == email)):
        raise ValueError("An account with this email already exists — sign in instead")
    name = (name or "").strip()[:200] or email.split("@")[0]
    role = {"institute": "owner", "business": "business_owner", "individual": "user"}[account_type]
    user = User(email=email, name=name, role=role, password_hash=generate_password_hash(password))
    db.add(user)
    db.flush()
    if account_type != "individual":
        org_name = (org_name or "").strip()[:200]
        if len(org_name) < 2:
            raise ValueError("Enter the name of your institute or business")
        c = Center(name=org_name, kind=account_type, owner_id=user.id,
                   subtype=(subtype if subtype in ("tuition", "school") else "tuition") if account_type == "institute" else None)
        db.add(c)
        db.flush()
        user.center_id = c.id
    audit(db, user.id, "account.signup", email, type=account_type)
    return user


def new_device_token():
    return "mcd_" + secrets.token_urlsafe(32)


def authenticate_device(db, device_id, raw_token):
    d = db.get(Device, device_id)
    if not d or not d.enabled or not raw_token:
        return None
    if not hmac.compare_digest(d.token_hash, sha256(raw_token)):
        return None
    return d
