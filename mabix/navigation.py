"""Roles, permissions and the sidebar — defined as data (Admin Panel spec §2, §3, §13).

Every sidebar entry names the permission it needs. A role sees an entry only if its permission set
contains that permission, so menus follow the permission matrix instead of scattered role checks.

Entries are either
  * built   — `endpoint` (a Flask endpoint) or `href` (another part of the app, e.g. the API docs), or
  * planned — `planned` (a slug in PLANNED). These modules are not built yet. They stay visible with a
              lock icon and open an honest "planned" page that describes them, as the spec asks
              ("locked features stay visible"). Nothing behind a planned entry pretends to work.

All nine spec roles can sign in. Page access is enforced from the same table (PAGE_PERMS), and the
API enforces its own scoping (mabixai/backend/security.py).
"""
from flask import url_for

# --- roles -----------------------------------------------------------------------------------
# key → (label, group, available for sign-in today)
ROLES = {
    "admin": ("Super Admin", "Platform", True),
    "owner": ("Institute Owner / Principal", "Education institute", True),
    "institute_admin": ("Institute Admin", "Education institute", True),
    "teacher": ("Teacher / Tutor", "Education institute", True),
    "student": ("Student", "Education institute", True),
    "parent": ("Parent", "Education institute", True),
    "business_owner": ("Business Owner", "Business", True),
    "team_member": ("Team Member", "Business", True),
    "user": ("Regular User", "Individual", True),
}

# --- permissions -----------------------------------------------------------------------------
PERMISSIONS = {
    "dashboard.view": "See the dashboard",
    "users.manage": "Create, edit and deactivate users and roles",
    "students.manage": "Manage students and link parents",
    "students.view": "See students (own classes / own children)",
    "orgs.manage": "Manage organizations (institutes / centers, businesses)",
    "courses.manage": "Create and edit courses and curricula",
    "courses.view": "View course content",
    "classes.manage": "Manage classes / batches",
    "attendance.manage": "Mark and view attendance",
    "exams.manage": "Assignments and exams",
    "fees.manage": "Fees and billing",
    "fees.pay": "Pay fees for a child",
    "admissions.manage": "Admissions and enquiries",
    "circulars.manage": "Post circulars / announcements",
    "circulars.view": "Read circulars",
    "video.create": "Generate AI videos",
    "video.library": "Video library and generation history",
    "avatar.create": "Robotic / avatar videos",
    "campaigns.manage": "Auto-video campaigns and content calendar",
    "youtube.connect": "Connect YouTube and upload",
    "chatbot.manage": "Create, train and embed chatbots",
    "chatbot.use": "Use logged-in bots",
    "mabcat.use": "Use MabCat (teaching and speech consoles)",
    "mabcat.devices": "Connect and manage MabCat robots",
    "api.manage": "API keys, webhooks, sandbox",
    "api.docs": "Read the API documentation",
    "billing.plans": "Define subscription plans and payouts",
    "billing.own": "Own subscription and billing",
    "tutorials.manage": "Manage the tutorial library",
    "tutorials.view": "Watch tutorials",
    "reports.view": "Reports and analytics",
    "audit.view": "Audit logs",
    "messages.use": "Messages",
    "settings.system": "System settings (AI models, voices, storage)",
    "settings.org": "Organization settings and branding",
    "certificates.view": "Certificates",
}

ALL = set(PERMISSIONS)
_STUDIO = {"dashboard.view", "video.create", "video.library"}
_COMMON = {"tutorials.view", "messages.use"}
ROLE_PERMISSIONS = {
    "admin": ALL,
    "owner": _STUDIO | _COMMON | {
        "users.manage", "students.manage", "students.view", "courses.manage", "courses.view", "classes.manage",
        "attendance.manage", "exams.manage", "fees.manage", "admissions.manage", "circulars.manage", "avatar.create",
        "youtube.connect", "chatbot.manage", "chatbot.use", "mabcat.use", "mabcat.devices", "api.manage", "api.docs",
        "billing.own", "reports.view", "audit.view", "settings.org"},
    "institute_admin": _COMMON | {
        "home.office", "users.manage", "students.manage", "students.view", "classes.manage", "attendance.manage",
        "exams.manage", "fees.manage", "admissions.manage", "circulars.manage", "chatbot.manage", "chatbot.use",
        "mabcat.use", "reports.view", "api.docs"},
    "teacher": _STUDIO | _COMMON | {
        "students.view", "courses.manage", "courses.view", "classes.manage", "attendance.manage", "exams.manage",
        "circulars.manage", "avatar.create", "chatbot.use", "mabcat.use", "reports.view", "api.docs"},
    "student": _COMMON | {
        "home.student", "courses.view", "exams.view", "attendance.view", "fees.view", "circulars.view", "chatbot.use",
        "mabcat.use", "certificates.view", "reports.view"},
    "parent": _COMMON | {
        "home.parent", "students.view", "exams.view", "attendance.view", "fees.pay", "circulars.view", "chatbot.use",
        "mabcat.use", "mabcat.devices", "reports.view"},
    "business_owner": _STUDIO | _COMMON | {
        "users.manage", "avatar.create", "campaigns.manage", "youtube.connect", "chatbot.manage", "chatbot.use",
        "api.manage", "api.docs", "billing.own", "audit.view", "settings.org"},
    "team_member": _STUDIO | _COMMON | {"campaigns.manage", "chatbot.manage", "chatbot.use", "api.docs"},
    "user": _STUDIO | _COMMON | {"avatar.create", "billing.own"},
}
PERMISSIONS.update({
    "home.office": "Office dashboard (students, fees, admissions)",
    "home.student": "Student dashboard",
    "home.parent": "Parent dashboard (child switcher)",
    "exams.view": "See own / child's assignments and marks; hand in work",
    "attendance.view": "See own / child's attendance",
    "fees.view": "See own fees",
})
ALL = set(PERMISSIONS)
ROLE_PERMISSIONS["admin"] = ALL

# page (Flask endpoint) → permissions that open it; enforced in routes/pages.py
PAGE_PERMS = {
    "pages.dashboard": ("dashboard.view",),
    "pages.studio_page": ("video.create",), "pages.news_page": ("video.create",), "pages.upload_page": ("video.create",),
    "pages.library_page": ("video.library",), "pages.video_page": ("video.library",), "pages.history_page": ("video.library",),
    "pages.mc_users": ("users.manage",),
    "pages.mc_students": ("students.manage", "students.view"),
    "pages.mc_centers": ("orgs.manage", "settings.org"),
    "pages.mc_curriculum": ("courses.manage", "courses.view"),
    "pages.mc_classes": ("classes.manage",),
    "pages.mc_devices": ("mabcat.devices",),
    "pages.mc_console": ("mabcat.use",), "pages.mc_speech": ("mabcat.use",),
    "pages.attendance_page": ("attendance.manage", "attendance.view"),
    "pages.exams_page": ("exams.manage", "exams.view"),
    "pages.fees_page": ("fees.manage", "fees.pay", "fees.view"),
    "pages.admissions_page": ("admissions.manage",),
    "pages.circulars_page": ("circulars.manage", "circulars.view"),
    "pages.messages_page": ("messages.use",),
    "pages.tutorials_page": ("tutorials.view",),
    "pages.reports_page": ("reports.view",),
    "pages.audit_page": ("audit.view",),
    "pages.dev_keys": ("api.manage",), "pages.dev_docs": ("api.docs", "api.manage"),
    "pages.roles_page": ("orgs.manage",),
    "pages.settings_page": ("settings.system",),
}


def can_open(role, endpoint):
    perms = PAGE_PERMS.get(endpoint)
    return True if perms is None else any(can(role, p) for p in perms)


HOME = {  # landing page after sign-in
    "admin": "pages.dashboard", "owner": "pages.dashboard", "teacher": "pages.mc_curriculum",
    "institute_admin": "pages.mc_students", "student": "pages.exams_page", "parent": "pages.mc_students",
    "business_owner": "pages.dashboard", "team_member": "pages.dashboard", "user": "pages.dashboard",
}


def can(role, perm):
    return perm in ROLE_PERMISSIONS.get(role, set())


# --- planned modules (spec sections in brackets) --------------------------------------------
PLANNED = {
    "organizations": ("Organizations", "layers", "Institutes (tuition centers / schools) and businesses as "
                      "separate organizations, with an org switcher for people who belong to several. Today "
                      "the Centers page covers institutes.", "§1, §5"),
    "avatar": ("Robotic / Avatar Studio", "cpu", "Presenter videos with a robotic or avatar host, voice and "
               "branding. Needs a lip-sync / talking-head model, which is not integrated yet.", "§7"),
    "campaigns": ("Auto-Video Campaigns", "refresh", "Topic lists turned into videos on a schedule, with an "
                  "approval queue and a content calendar, uploaded to YouTube.", "§8"),
    "youtube": ("YouTube Integrations", "external", "Per-organization YouTube OAuth, channel status and quota. "
                "Today one channel can be connected for the whole studio with a token file (see Settings).", "§8"),
    "chatbot": ("Chatbot & Mascot", "help", "Website, parent, student and business bots trained on your "
                "documents, with a mascot, embed script and leads.", "§9"),
    "plans": ("Subscriptions & Plans", "layers", "Plans, credit wallets and feature gating "
              "(permission AND plan AND usage limit).", "§6, §12"),
    "payments": ("Payments & Payouts", "hdd", "Payment gateway, invoices and payouts.", "§6"),
    "certificates": ("Certificates", "check-circle", "Course completion certificates with a verification link.", "§6"),
}


def _i(label, icon, perm, endpoint=None, planned=None, href=None, mc=False, active=None, kw=None):
    return {"label": label, "icon": icon, "perm": perm, "endpoint": endpoint, "planned": planned, "href": href,
            "mc": mc, "active": active, "kw": kw or {}}


def _studio_items():
    from .pipelines.studio import MODULES
    return [_i(m["label"], m["icon"], "video.create", "pages.studio_page", active="studio-" + k, kw={"module": k})
            for k, m in MODULES.items()]


def _sections(role):
    """Sidebar sections for a role (spec §2). Labels adapt to the role."""
    teacher, parent, student = role == "teacher", role == "parent", role == "student"
    business = role in ("business_owner", "team_member")
    family = parent or student
    studio = _studio_items()
    # the studio dashboard for studio roles; otherwise the role's landing page (children, office, my work)
    home = "pages.dashboard" if can(role, "dashboard.view") else HOME.get(role, "pages.dashboard")
    return [
        ("", [_i("My dashboard" if student else "Dashboard", "grid", "tutorials.view", home,
                 mc=home != "pages.dashboard", active={"pages.dashboard": "dashboard", "pages.mc_students": "mc-students",
                                                       "pages.mc_curriculum": "mc-curriculum", "pages.exams_page": "exams"}[home])]),
        ("Team" if business else "Users & Roles", [
            _i("Team members" if business else "Users", "user", "users.manage", "pages.mc_users", mc=True, active="mc-users"),
            _i("Students", "book", "students.manage", "pages.mc_students", mc=True, active="mc-students"),
            _i("Roles & permissions", "shield", "orgs.manage", "pages.roles_page", active="roles"),
        ]),
        ("Organizations", [
            _i("Institutes & businesses", "layers", "orgs.manage", "pages.mc_centers", mc=True, active="mc-centers"),
            _i("Business settings" if business else "Institute settings", "settings", "settings.org", "pages.mc_centers",
               mc=True, active="mc-centers") if role != "admin" else None,
        ]),
        ("My classes" if teacher else "Children" if parent else "My learning" if student else "Courses & Academics", [
            _i("My children", "book", "students.view", "pages.mc_students", mc=True, active="mc-students") if parent else None,
            _i("Student progress", "book", "students.view", "pages.mc_students", mc=True, active="mc-students") if teacher else None,
            _i("My classes / batches" if teacher else "Classes & batches", "grid", "classes.manage",
               "pages.mc_classes", mc=True, active="mc-classes"),
            _i("My courses" if student else "Course content" if teacher else "Courses & curricula", "book",
               "courses.view" if student else "courses.manage", "pages.mc_curriculum", mc=True, active="mc-curriculum"),
            _i("Assignments & exams", "edit", "exams.view" if family else "exams.manage", "pages.exams_page", mc=True, active="exams"),
            _i("Attendance", "check-circle", "attendance.view" if family else "attendance.manage", "pages.attendance_page",
               mc=True, active="attendance"),
            _i("Fees & payments" if parent else "My fees" if student else "Fees & billing", "hdd",
               "fees.pay" if parent else "fees.view" if student else "fees.manage", "pages.fees_page", mc=True, active="fees"),
            _i("Admissions & enquiries", "user", "admissions.manage", "pages.admissions_page", mc=True, active="admissions"),
            _i("Circulars", "news", "circulars.view" if family else "circulars.manage", "pages.circulars_page", mc=True,
               active="circulars"),
            _i("Certificates", "check-circle", "certificates.view", planned="certificates"),
        ]),
        ("AI Video Studio", studio + [
            _i("News feed videos", "news", "video.create", "pages.news_page", active="news"),
            _i("Direct upload", "upload", "video.create", "pages.upload_page", active="upload"),
            _i("Video library", "library", "video.library", "pages.library_page", active="library"),
            _i("Generation history", "clock", "video.library", "pages.history_page", active="history"),
            _i("Robotic / avatar studio", "cpu", "avatar.create", planned="avatar"),
            _i("Auto-video campaigns", "refresh", "campaigns.manage", planned="campaigns"),
        ]),
        ("Integrations", [
            _i("YouTube", "external", "youtube.connect", planned="youtube"),
            _i("Parent bot" if parent else "Study bot" if student else "Chatbot & mascot", "help",
               "chatbot.use" if family else "chatbot.manage", planned="chatbot"),
        ]),
        ("MabCat Robotic AI", [
            _i("Teaching console", "help", "mabcat.use", "pages.mc_console", mc=True, active="mc-console"),
            _i("Speech console", "mic", "mabcat.use", "pages.mc_speech", mc=True, active="mc-speech"),
            _i("Robot devices", "cpu", "mabcat.devices", "pages.mc_devices", mc=True, active="mc-devices"),
        ]),
        ("Developer & API", [
            _i("API documentation", "book", "api.docs", "pages.dev_docs", mc=True, active="dev-docs"),
            _i("API keys, webhooks & usage", "shield", "api.manage", "pages.dev_keys", mc=True, active="dev-keys"),
        ]),
        ("Billing", [
            _i("Subscriptions & plans", "layers", "billing.plans", planned="plans"),
            _i("Payments & payouts", "hdd", "billing.plans", planned="payments"),
            _i("Subscription & credits", "layers", "billing.own", planned="plans") if role != "admin" else None,
        ]),
        ("Help & Reports", [
            _i("Messages", "send", "messages.use", "pages.messages_page", mc=True, active="messages"),
            _i("Reports & analytics", "grid", "reports.view", "pages.reports_page", mc=True, active="reports"),
            _i("Audit logs", "eye", "audit.view", "pages.audit_page", mc=True, active="audit"),
            _i("Tutorial library" if role == "admin" else "Tutorials", "play", "tutorials.view", "pages.tutorials_page",
               mc=True, active="tutorials"),
        ]),
        ("System", [
            _i("System settings", "settings", "settings.system", "pages.settings_page", active="settings"),
        ]),
    ]


def menu(role, mabcat_enabled=True, active=None, show_planned=True):
    """[{label, entries:[{label, icon, url, active, planned}]}] for the sidebar."""
    out, seen = [], set()
    for label, items in _sections(role):
        visible = []
        for it in items:
            if it is None or not can(role, it["perm"]):
                continue
            if it["mc"] and not mabcat_enabled:
                continue
            if it["planned"] and not show_planned:
                continue
            key = it["endpoint"] and (it["endpoint"], tuple(sorted(it["kw"].items())))
            if key in seen and key:
                continue  # the same page is listed once per menu
            if key:
                seen.add(key)
            if it["planned"]:
                url = url_for("pages.planned_page", slug=it["planned"])
            elif it["href"]:
                url = it["href"]
            else:
                url = url_for(it["endpoint"], **it["kw"])
            visible.append({"label": it["label"], "icon": it["icon"], "url": url, "planned": bool(it["planned"]),
                            "external": bool(it["href"]), "key": it["active"] or "",
                            "active": bool(active) and (it["active"] == active or
                                                        (it["planned"] and active == "planned-" + it["planned"]))})
        if visible:
            out.append({"label": label, "entries": visible})
    return out


def matrix():
    """Rows for the Roles & permissions page: (permission, description, {role: bool})."""
    return [(p, d, {r: can(r, p) for r in ROLES}) for p, d in PERMISSIONS.items()]
