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

## Still planned (shown with a lock in the menu)

* **More roles** — Institute Owner, Institute Admin, Student, Business Owner, Team Member, Regular User need
  organizations and plans first. Today: Super Admin, Teacher, Parent.
* **Organizations / Businesses**, **Subscriptions, plans, credits, payment gateway & payouts** (fees are recorded
  manually; no online payment yet), **Certificates**.
* **Chatbot & mascot** (website / parent / student bots), **Auto-video campaigns & content calendar**,
  **YouTube per organization** (today one channel via a token file), **Robotic / avatar videos** (needs a
  lip-sync model), video **approval workflow**, invites by email/OTP, Google sign-in.
