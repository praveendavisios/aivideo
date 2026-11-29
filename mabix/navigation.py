"""Roles, permissions and the sidebar — defined as data (Admin Panel spec §2, §3, §13).

Every sidebar entry names the permission it needs. A role sees an entry only if its permission set
contains that permission, so menus follow the permission matrix instead of scattered role checks.

Entries are either
  * built   — `endpoint` (a Flask endpoint) or `href` (another part of the app, e.g. the API docs), or
  * planned — `planned` (a slug in PLANNED). These modules are not built yet. They stay visible with a
              lock icon and open an honest "planned" page that describes them, as the spec asks
              ("locked features stay visible"). Nothing behind a planned entry pretends to work.

Which roles exist today: the platform accounts have the roles admin (= Super Admin), teacher and
parent. The other spec roles are defined here so their menus are ready, and are listed on the
Roles & permissions page as "not yet available for sign-in".
"""
from flask import url_for

# --- roles -----------------------------------------------------------------------------------
# key → (label, group, available for sign-in today)
ROLES = {
    "admin": ("Super Admin", "Platform", True),
    "owner": ("Institute Owner / Principal", "Education institute", False),
    "institute_admin": ("Institute Admin", "Education institute", False),
    "teacher": ("Teacher / Tutor", "Education institute", True),
    "student": ("Student", "Education institute", False),
    "parent": ("Parent", "Education institute", True),
    "business_owner": ("Business Owner", "Business", False),
    "team_member": ("Team Member", "Business", False),
    "user": ("Regular User", "Individual", False),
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
ROLE_PERMISSIONS = {
    "admin": ALL,
    "owner": {"dashboard.view", "users.manage", "students.manage", "students.view", "courses.manage", "courses.view",
              "classes.manage", "attendance.manage", "exams.manage", "fees.manage", "admissions.manage",
              "circulars.manage", "video.create", "video.library", "avatar.create", "youtube.connect",
              "chatbot.manage", "chatbot.use", "mabcat.use", "mabcat.devices", "api.manage", "api.docs",
              "billing.own", "tutorials.view", "reports.view", "audit.view", "settings.org", "messages.use"},
    "institute_admin": {"dashboard.view", "students.manage", "students.view", "attendance.manage", "fees.manage",
                        "admissions.manage", "circulars.manage", "chatbot.manage", "chatbot.use", "mabcat.use",
                        "reports.view", "tutorials.view", "api.docs"},
    "teacher": {"dashboard.view", "students.view", "courses.manage", "courses.view", "classes.manage",
                "attendance.manage", "exams.manage", "circulars.manage", "video.create", "video.library",
                "avatar.create", "chatbot.use", "mabcat.use", "messages.use", "reports.view", "tutorials.view",
                "api.docs"},
    "student": {"dashboard.view", "courses.view", "exams.manage", "video.library", "chatbot.use", "mabcat.use",
                "certificates.view", "messages.use", "circulars.view", "tutorials.view"},
    "parent": {"dashboard.view", "students.view", "fees.pay", "circulars.view", "chatbot.use", "mabcat.use",
               "mabcat.devices", "messages.use", "reports.view", "tutorials.view"},
    "business_owner": {"dashboard.view", "users.manage", "video.create", "video.library", "avatar.create",
                       "campaigns.manage", "youtube.connect", "chatbot.manage", "chatbot.use", "mabcat.use",
                       "mabcat.devices", "api.manage", "api.docs", "billing.own", "tutorials.view",
                       "reports.view", "audit.view", "settings.org"},
    "team_member": {"dashboard.view", "video.create", "video.library", "campaigns.manage", "chatbot.manage",
                    "chatbot.use", "mabcat.use", "api.docs", "tutorials.view"},
    "user": {"dashboard.view", "courses.view", "video.create", "video.library", "avatar.create", "billing.own",
             "tutorials.view"},
}


def can(role, perm):
    return perm in ROLE_PERMISSIONS.get(role, set())


# --- planned modules (spec sections in brackets) --------------------------------------------
PLANNED = {
    "organizations": ("Organizations", "layers", "Institutes (tuition centers / schools) and businesses as "
                      "separate organizations, with an org switcher for people who belong to several. Today "
                      "the Centers page covers institutes.", "§1, §5"),
    "attendance": ("Attendance", "check-circle", "Teachers mark attendance per class or batch; absence alerts "
                   "go to parents.", "§5"),
    "exams": ("Assignments & Exams", "edit", "Teachers post homework and exams, students submit, teachers grade "
              "and results reach parents. (Curriculum assignments for the robot already exist in the API.)", "§5"),
    "fees": ("Fees & Billing", "hdd", "Fee structures, online payment by parents, receipts and dues reminders.", "§5"),
    "admissions": ("Admissions & Enquiries", "user", "Leads from the website bot or enquiry form, follow-ups, "
                   "demo bookings and conversion into a student with an automatic parent invite.", "§5"),
    "circulars": ("Circulars / Announcements", "news", "Announcements to parents and students, synced into the "
                  "chatbot knowledge base.", "§5"),
    "avatar": ("Robotic / Avatar Studio", "cpu", "Presenter videos with a robotic or avatar host, voice and "
               "branding. Needs a lip-sync / talking-head model, which is not integrated yet.", "§7"),
    "campaigns": ("Auto-Video Campaigns", "refresh", "Topic lists turned into videos on a schedule, with an "
                  "approval queue and a content calendar, uploaded to YouTube.", "§8"),
    "youtube": ("YouTube Integrations", "external", "Per-organization YouTube OAuth, channel status and quota. "
                "Today one channel can be connected for the whole studio with a token file (see Settings).", "§8"),
    "chatbot": ("Chatbot & Mascot", "help", "Website, parent, student and business bots trained on your "
                "documents, with a mascot, embed script and leads.", "§9"),
    "api-keys": ("API Keys & Webhooks", "shield", "Per-organization test and live API keys with scopes, "
                 "webhooks and usage logs. The REST API itself is documented under API documentation.", "§11"),
    "plans": ("Subscriptions & Plans", "layers", "Plans, credit wallets and feature gating "
              "(permission AND plan AND usage limit).", "§6, §12"),
    "payments": ("Payments & Payouts", "hdd", "Payment gateway, invoices and payouts.", "§6"),
    "tutorials": ("Tutorials", "play", "Role- and page-tagged tutorial videos, first-login welcome video and the "
                  "help center.", "§4"),
    "notifications": ("Notifications", "bell", "In-app notifications (job finished, approvals, absences, fee "
                      "reminders). Today running and finished video jobs show in Generation history.", "§2"),
    "messages": ("Messages", "send", "Messages between teachers, parents and students.", "§2"),
    "certificates": ("Certificates", "check-circle", "Course completion certificates with a verification link.", "§6"),
    "reports": ("Reports & Analytics", "grid", "Organization, class and child reports. Teaching analytics are "
                "already available per class on the Classes page.", "§2"),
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
    teacher, parent = role == "teacher", role == "parent"
    studio = _studio_items()
    return [
        ("", [_i("Dashboard", "grid", "dashboard.view", "pages.dashboard", active="dashboard")
              if role in ("admin", "teacher") else
              _i("Dashboard", "grid", "dashboard.view", "pages.mc_students", mc=True, active="mc-students")]),
        ("Users & Roles", [
            _i("Users", "user", "users.manage", "pages.mc_users", mc=True, active="mc-users"),
            _i("Students", "book", "students.manage", "pages.mc_students", mc=True, active="mc-students"),
            _i("Roles & permissions", "shield", "users.manage", "pages.roles_page", active="roles"),
        ]),
        ("Organizations", [
            _i("Institutes / Centers", "layers", "orgs.manage", "pages.mc_centers", mc=True, active="mc-centers"),
            _i("Businesses", "layers", "orgs.manage", planned="organizations"),
        ]),
        ("My classes" if teacher else "Children" if parent else "Courses & Academics", [
            _i("My children", "book", "students.view", "pages.mc_students", mc=True, active="mc-students")
            if parent else None,
            _i("Student progress", "book", "students.view", "pages.mc_students", mc=True, active="mc-students")
            if teacher else None,
            _i("My classes / batches" if teacher else "Classes & batches", "grid", "classes.manage",
               "pages.mc_classes", mc=True, active="mc-classes"),
            _i("Course content" if teacher else "Courses & curricula", "book", "courses.manage",
               "pages.mc_curriculum", mc=True, active="mc-curriculum"),
            _i("Assignments & exams", "edit", "exams.manage", planned="exams"),
            _i("Attendance", "check-circle", "students.view" if parent else "attendance.manage", planned="attendance"),
            _i("Fees & payments" if parent else "Fees & billing", "hdd",
               "fees.pay" if parent else "fees.manage", planned="fees"),
            _i("Admissions & enquiries", "user", "admissions.manage", planned="admissions"),
            _i("Circulars", "news", "circulars.view" if parent else "circulars.manage", planned="circulars"),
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
            _i("Parent bot" if parent else "Chatbot & mascot", "help",
               "chatbot.use" if parent else "chatbot.manage", planned="chatbot"),
        ]),
        ("MabCat Robotic AI", [
            _i("Teaching console", "help", "mabcat.use", "pages.mc_console", mc=True, active="mc-console"),
            _i("Speech console", "mic", "mabcat.use", "pages.mc_speech", mc=True, active="mc-speech"),
            _i("Robot devices", "cpu", "mabcat.devices", "pages.mc_devices", mc=True, active="mc-devices"),
        ]),
        ("Developer & API", [
            _i("API documentation", "external", "api.docs", href="/api/docs", mc=True),
            _i("API keys & webhooks", "shield", "api.manage", planned="api-keys"),
        ]),
        ("Billing", [
            _i("Subscriptions & plans", "layers", "billing.plans", planned="plans"),
            _i("Payments & payouts", "hdd", "billing.plans", planned="payments"),
        ]),
        ("Help & Reports", [
            _i("Messages", "send", "messages.use", planned="messages"),
            _i("Reports & analytics", "grid", "reports.view", planned="reports"),
            _i("Audit logs", "eye", "audit.view", "pages.audit_page", mc=True, active="audit"),
            _i("Tutorial library" if role == "admin" else "Tutorials", "play", "tutorials.view", planned="tutorials"),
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
