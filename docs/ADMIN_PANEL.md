# Mabix Admin Panel — what is built

Menus come from `mabix/navigation.py` (roles → permissions → sidebar). Data lives in the RoboCat API
(`/api/v1`, FastAPI, SQLAlchemy); pages are in `mabix/templates/school/` and `mabix/templates/developer/`.

| Module | Pages | API | Who |
|---|---|---|---|
| Class rosters | Classes (add/remove students) | `POST/DELETE /classes/{id}/members` | admin, teacher |
| Attendance | /attendance | `GET/PUT /attendance`, `GET /students/{id}/attendance` | teacher marks, parent views; absence → parent notification + `attendance.absent` webhook |
| Assignments & exams | /exams | `/exams`, `/exams/{id}/results`, `/exams/{id}/submit`, `/students/{id}/exams` | teacher sets & grades, parent hands in for the child and sees marks |
| Fees | /fees | `/invoices`, `/invoices/{id}/payments`, `/invoices/{id}/cancel` | admin bills (student or class) and records payments; parent sees dues, prints receipts |
| Admissions & enquiries | /admissions | `/enquiries`, followups, convert, `POST /public/enquiries` (website form, CORS, 5/IP/h) | admin |
| Circulars | /circulars | `/circulars` | admin: all/parents/teachers/class; teacher: own classes; parent reads |
| Messages | /messages | `/messages/contacts`, `/threads`, `/with/{id}` | teacher ↔ parents of their students, everyone ↔ admins |
| Notifications | bell in the top bar, /notifications | `/notifications`, `/notifications/read` | everyone |
| Tutorials | /tutorials | `/tutorials` (role-tagged, view/completion tracking) | admin manages, everyone watches |
| Reports | /reports (CSV export) | `GET /reports/overview` | scoped: admin all, teacher own classes, parent own children |
| Audit logs | /audit | `GET /audit` | admin |
| API keys | /developer/keys | `/developer/keys` (create / rotate / revoke) | admin |
| Webhooks | /developer/keys#webhooks | `/developer/webhooks` (+ test, deliveries, secret) | admin |
| API usage & logs | /developer/keys#usage | `GET /developer/usage` | admin |
| API documentation | /developer/docs (guides, endpoint reference from OpenAPI, try-it console, cURL/JS/Python/PHP) | `/api/openapi.json` | admin, teacher |

**API keys**: `mbx_test_…` keys are the sandbox (read-only); `mbx_live_…` keys write within their scopes
(`curriculum:*`, `students:*`, `school:*`, `mabcat:read|control`, `speech:use`). Keys cannot manage keys, users or webhooks.

**Webhooks**: JSON `{"id","event","created_at","data"}`, header `X-Mabix-Signature: sha256=HMAC(secret, body)`.
Events: lead.created, attendance.absent, circular.published, exam.graded, invoice.created, invoice.paid,
message.created, mabcat.status_changed, video.generated. No automatic retries yet.

## Roles and organizations

All nine roles sign in at `/login`. `/signup` creates an **Education institute** (owner), a **Business**
(business owner) or an **Individual** account; everyone else is created by their organization on the Users page:

| Creator | Can create |
|---|---|
| Super Admin | every role, in any organization |
| Institute owner | institute admins, teachers, parents, students (logins linked to a student profile) |
| Institute admin | parents, students |
| Business owner | team members |

Every institute / business is an organization (`centers` table, `kind` = institute | business, `subtype` =
tuition | school). The API scopes every query to the caller's organization; parents see only their children
and a student login only its own record. The AI video studio keeps one **workspace** per organization (individuals
have their own): videos, jobs, stats and media are only visible inside it; the Super Admin sees all. Videos made
before this change have no workspace and are visible to the Super Admin only. Models, voices, storage, music and
the YouTube channel stay Super Admin settings. Self sign-up can be turned off with `MABIX_ALLOW_SIGNUP=0`.

## Still planned (shown with a lock in the menu)

* **Subscriptions, plans, credits (no usage limits yet), payment gateway & payouts** (fees are recorded
  manually; no online payment yet), **Certificates**.
* **Chatbot & mascot** (website / parent / student bots), **Auto-video campaigns & content calendar**,
  **YouTube per organization** (today one channel via a token file), **Robotic / avatar videos** (needs a
  lip-sync model), video **approval workflow**, invites by email/OTP, Google sign-in.
