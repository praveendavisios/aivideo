"""Institute operations + developer platform: attendance, exams, fees, admissions, circulars, messages,
notifications, tutorials, reports, API keys, webhooks and usage logs."""
import hashlib
import hmac
import json
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    from mabixai.backend.main import create_app
    d = tmp_path_factory.mktemp("school")
    c = TestClient(create_app(mount_studio=False, database_url=f"sqlite:///{d}/s.db"))

    def login(email, pw):
        return {"Authorization": "Bearer " + c.post("/api/v1/auth/login", json={"email": email, "password": pw}).json()["token"]}
    admin = login("admin@mabix.local", "admin")
    for email, role in (("teach@x.in", "teacher"), ("mom@x.in", "parent"), ("dad@x.in", "parent")):
        assert c.post("/api/v1/users", headers=admin, json={"email": email, "role": role, "password": "secret-pass"}).status_code == 200
    t, mom, dad = login("teach@x.in", "secret-pass"), login("mom@x.in", "secret-pass"), login("dad@x.in", "secret-pass")
    users = {u["email"]: u for u in c.get("/api/v1/users", headers=admin).json()}
    anu = c.post("/api/v1/students", headers=admin, json={"display_name": "Anu", "parent_id": users["mom@x.in"]["id"]}).json()
    ravi = c.post("/api/v1/students", headers=admin, json={"display_name": "Ravi", "parent_id": users["dad@x.in"]["id"]}).json()
    cls = c.post("/api/v1/classes?name=Grade%205%20A", headers=t).json()
    for s in (anu, ravi):
        assert c.post(f"/api/v1/classes/{cls['id']}/members", headers=admin, json={"student_id": s["id"]}).status_code == 200
    return {"c": c, "admin": admin, "t": t, "mom": mom, "dad": dad, "anu": anu, "ravi": ravi, "cls": cls, "users": users}


def unread(c, h):
    return c.get("/api/v1/notifications", headers=h).json()


def test_attendance_and_absent_alert(env):
    c, t, cls = env["c"], env["t"], env["cls"]
    today = date.today().isoformat()
    roster = c.get(f"/api/v1/attendance?class_id={cls['id']}&day={today}", headers=t).json()
    assert {s["display_name"] for s in roster["students"]} == {"Anu", "Ravi"} and not roster["marked"]
    r = c.put("/api/v1/attendance", headers=t, json={"class_id": cls["id"], "day": today, "records": [
        {"student_id": env["anu"]["id"], "status": "absent"}, {"student_id": env["ravi"]["id"], "status": "present"}]})
    assert r.json() == {"ok": True, "saved": 2, "absent_alerts": 1}
    mom = unread(c, env["mom"])
    assert mom["unread"] == 1 and "Anu was marked absent" in mom["items"][0]["title"]
    assert unread(c, env["dad"])["unread"] == 0
    a = c.get(f"/api/v1/students/{env['anu']['id']}/attendance", headers=env["mom"]).json()
    assert a["summary"]["absent"] == 1 and a["summary"]["rate"] == 0.0
    # a parent cannot read another child, nor mark attendance
    assert c.get(f"/api/v1/students/{env['ravi']['id']}/attendance", headers=env["mom"]).status_code == 404
    assert c.put("/api/v1/attendance", headers=env["mom"], json={"class_id": cls["id"], "day": today, "records": []}).status_code == 403
    c.post("/api/v1/notifications/read", headers=env["mom"], json={"all": True})
    assert unread(c, env["mom"])["unread"] == 0


def test_exams_submit_and_grade(env):
    c, t, cls = env["c"], env["t"], env["cls"]
    e = c.post("/api/v1/exams", headers=t, json={"class_id": cls["id"], "title": "Fractions test", "kind": "exam",
                                                 "max_marks": 50, "due_date": date.today().isoformat()}).json()
    assert c.post(f"/api/v1/exams/{e['id']}/submit", headers=env["mom"],
                  json={"student_id": env["anu"]["id"], "submission": "1/2 + 1/4 = 3/4"}).status_code == 200
    assert c.post(f"/api/v1/exams/{e['id']}/submit", headers=env["mom"],
                  json={"student_id": env["ravi"]["id"], "submission": "x"}).status_code == 404
    res = c.get(f"/api/v1/exams/{e['id']}/results", headers=t).json()
    assert next(s for s in res["students"] if s["id"] == env["anu"]["id"])["submission"].startswith("1/2")
    assert c.put(f"/api/v1/exams/{e['id']}/results", headers=t, json={"results": [
        {"student_id": env["anu"]["id"], "marks": 60}]}).status_code == 400  # above max
    c.put(f"/api/v1/exams/{e['id']}/results", headers=t, json={"results": [
        {"student_id": env["anu"]["id"], "marks": 45, "remarks": "Great"}, {"student_id": env["ravi"]["id"], "marks": 30}]})
    lst = c.get("/api/v1/exams", headers=t).json()[0]
    assert lst["graded"] == 2 and lst["average_pct"] == 75.0 and lst["submitted"] == 1
    mine = c.get(f"/api/v1/students/{env['anu']['id']}/exams", headers=env["mom"]).json()["exams"][0]
    assert mine["marks"] == 45 and mine["remarks"] == "Great"
    assert any("45/50" in n["title"] for n in unread(c, env["mom"])["items"])


def test_fees_invoice_payment(env):
    c, admin = env["c"], env["admin"]
    r = c.post("/api/v1/invoices", headers=admin, json={"title": "Term 1 fee", "amount": 5000, "class_id": env["cls"]["id"],
                                                        "due_date": "2000-01-01"}).json()
    assert r["created"] == 2
    mom = c.get("/api/v1/invoices", headers=env["mom"]).json()
    assert len(mom["invoices"]) == 1 and mom["summary"]["outstanding"] == 5000 and mom["invoices"][0]["overdue"]
    inv = mom["invoices"][0]["id"]
    assert c.post(f"/api/v1/invoices/{inv}/payments", headers=env["mom"], json={"amount": 5000}).status_code == 403
    assert c.post(f"/api/v1/invoices/{inv}/payments", headers=admin, json={"amount": 6000}).status_code == 400
    assert c.post(f"/api/v1/invoices/{inv}/payments", headers=admin, json={"amount": 2000, "method": "upi"}).json()["status"] == "due"
    paid = c.post(f"/api/v1/invoices/{inv}/payments", headers=admin, json={"amount": 3000, "method": "cash"}).json()
    assert paid["status"] == "paid" and paid["balance"] == 0
    assert c.post(f"/api/v1/invoices/{inv}/cancel", headers=admin).status_code == 409
    s = c.get("/api/v1/invoices", headers=admin).json()["summary"]
    assert s["billed"] == 10000 and s["collected"] == 5000 and s["outstanding"] == 5000
    assert c.get("/api/v1/invoices", headers=env["t"]).status_code == 403  # teachers do not see fees


def test_admissions_pipeline(env):
    c, admin = env["c"], env["admin"]
    assert c.post("/api/v1/public/enquiries", json={"name": "Lata", "phone": "98470", "child_name": "Meera",
                                                   "interest": "Grade 5 maths"}).status_code == 200
    lst = c.get("/api/v1/enquiries", headers=admin).json()
    e = lst["enquiries"][0]
    assert e["source"] == "website" and lst["by_status"]["new"] == 1
    assert any(n["kind"] == "lead.created" for n in unread(c, admin)["items"])
    e = c.post(f"/api/v1/enquiries/{e['id']}/followups", headers=admin, json={"note": "Called, demo on Monday",
                                                                           "status": "demo"}).json()
    assert e["status"] == "demo" and e["followups"][-1]["note"].startswith("Called")
    conv = c.post(f"/api/v1/enquiries/{e['id']}/convert", headers=admin,
                  json={"parent_email": "lata@x.in", "grade": "5", "class_id": env["cls"]["id"]}).json()
    assert conv["temporary_password"] and conv["enquiry"]["status"] == "converted"
    login = c.post("/api/v1/auth/login", json={"email": "lata@x.in", "password": conv["temporary_password"]})
    assert login.status_code == 200
    kids = c.get("/api/v1/students", headers={"Authorization": "Bearer " + login.json()["token"]}).json()
    assert [k["display_name"] for k in kids] == ["Meera"]
    assert c.get("/api/v1/enquiries", headers=env["t"]).status_code == 403


def test_circulars_reach_the_right_people(env):
    c, t = env["c"], env["t"]
    assert c.post("/api/v1/circulars", headers=t, json={"title": "Holiday", "body": "x", "audience": "all"}).status_code == 403
    r = c.post("/api/v1/circulars", headers=t, json={"title": "Bring crayons", "body": "Art class Friday",
                                                     "audience": "class", "class_id": env["cls"]["id"]}).json()
    assert r["recipients"] >= 2
    assert [x["title"] for x in c.get("/api/v1/circulars", headers=env["dad"]).json()] == ["Bring crayons"]
    c.post("/api/v1/circulars", headers=env["admin"], json={"title": "Staff meeting", "body": "4 pm", "audience": "teachers"})
    assert "Staff meeting" not in [x["title"] for x in c.get("/api/v1/circulars", headers=env["dad"]).json()]
    assert "Staff meeting" in [x["title"] for x in c.get("/api/v1/circulars", headers=t).json()]


def test_messages_between_teacher_and_parent(env):
    c, t, mom = env["c"], env["t"], env["mom"]
    teacher_id = env["users"]["teach@x.in"]["id"]
    assert teacher_id in [u["id"] for u in c.get("/api/v1/messages/contacts", headers=mom).json()]
    assert c.post("/api/v1/messages", headers=mom, json={"to": teacher_id, "body": "Anu was sick yesterday"}).status_code == 200
    th = c.get("/api/v1/messages/threads", headers=t).json()
    assert th[0]["unread"] == 1 and th[0]["last"].startswith("Anu")
    msgs = c.get(f"/api/v1/messages/with/{th[0]['with']['id']}", headers=t).json()
    assert msgs[0]["body"] == "Anu was sick yesterday" and not msgs[0]["mine"]
    assert c.get("/api/v1/messages/threads", headers=t).json()[0]["unread"] == 0
    # parents cannot message other parents
    assert c.post("/api/v1/messages", headers=mom, json={"to": env["users"]["dad@x.in"]["id"], "body": "hi"}).status_code == 403


def test_tutorials_by_role(env):
    c, admin = env["c"], env["admin"]
    c.post("/api/v1/tutorials", headers=admin, json={"title": "Marking attendance", "url": "https://youtu.be/x",
                                                     "category": "Attendance & Exams", "roles": ["teacher"]})
    t = c.post("/api/v1/tutorials", headers=admin, json={"title": "Welcome", "url": "https://youtu.be/y"}).json()
    assert c.post("/api/v1/tutorials", headers=admin, json={"title": "Bad", "url": "javascript:alert(1)"}).status_code == 400
    assert [x["title"] for x in c.get("/api/v1/tutorials", headers=env["mom"]).json()["tutorials"]] == ["Welcome"]
    assert len(c.get("/api/v1/tutorials", headers=env["t"]).json()["tutorials"]) == 2
    c.post(f"/api/v1/tutorials/{t['id']}/view?completed=true", headers=env["mom"])
    row = next(x for x in c.get("/api/v1/tutorials", headers=admin).json()["tutorials"] if x["id"] == t["id"])
    assert row["views"] == 1 and row["completions"] == 1


def test_reports_are_scoped(env):
    c = env["c"]
    a = c.get("/api/v1/reports/overview", headers=env["admin"]).json()
    assert a["fees"]["collected"] == 5000 and "enquiries" in a and a["classes"][0]["average_pct"] == 75.0
    p = c.get("/api/v1/reports/overview", headers=env["mom"]).json()
    assert [k["display_name"] for k in p["children"]] == ["Anu"] and p["classes"][0]["average_pct"] == 90.0
    assert "enquiries" not in p
    t = c.get("/api/v1/reports/overview", headers=env["t"]).json()
    assert "fees" not in t and t["attendance"]["total"] == 2


class _Sink(BaseHTTPRequestHandler):
    received = []

    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        _Sink.received.append((dict(self.headers), body))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *a):
        pass


def test_api_keys_scopes_sandbox_and_usage(env):
    c, admin = env["c"], env["admin"]
    assert c.post("/api/v1/developer/keys", headers=env["t"], json={"name": "x", "scopes": ["students:read"]}).status_code == 403
    test_key = c.post("/api/v1/developer/keys", headers=admin, json={"name": "Sandbox", "mode": "test",
                                                                    "scopes": ["students:read", "school:read", "school:write"]}).json()
    assert test_key["key"].startswith("mbx_test_") and "key" not in c.get("/api/v1/developer/keys", headers=admin).json()[0]
    k = {"X-API-Key": test_key["key"]}
    assert c.get("/api/v1/students", headers=k).status_code == 200
    assert c.get("/api/v1/curricula", headers=k).status_code == 403  # missing scope
    assert c.post("/api/v1/circulars", headers=k, json={"title": "x", "body": "y"}).status_code == 403  # test = read-only
    assert c.get("/api/v1/developer/keys", headers=k).status_code == 403  # keys cannot manage keys
    assert c.get("/api/v1/users", headers=k).status_code == 403  # nor read user accounts
    live = c.post("/api/v1/developer/keys", headers=admin, json={"name": "Website", "mode": "live",
                                                                "scopes": ["school:write", "school:read"]}).json()
    r = c.post("/api/v1/circulars", headers={"Authorization": "Bearer " + live["key"]},
               json={"title": "From the API", "body": "hello", "audience": "parents"})
    assert r.status_code == 200, r.text
    usage = c.get("/api/v1/developer/usage", headers=admin).json()
    assert usage["total"] >= 4 and usage["errors"] >= 2 and {u["name"] for u in usage["by_key"]} == {"Sandbox", "Website"}
    rotated = c.post(f"/api/v1/developer/keys/{test_key['id']}/rotate", headers=admin).json()
    assert c.get("/api/v1/students", headers=k).status_code == 401
    assert c.get("/api/v1/students", headers={"X-API-Key": rotated["key"]}).status_code == 200


def test_webhooks_are_signed_and_logged(env):
    c, admin = env["c"], env["admin"]
    srv = HTTPServer(("127.0.0.1", 0), _Sink)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_port}/hook"
        assert c.post("/api/v1/developer/webhooks", headers=admin, json={"url": "ftp://example.com", "events": ["ping"]}).status_code == 400
        h = c.post("/api/v1/developer/webhooks", headers=admin, json={"url": url, "events": ["lead.created"]}).json()
        test = c.post(f"/api/v1/developer/webhooks/{h['id']}/test", headers=admin).json()
        assert test == {"ok": True, "status_code": 200, "error": ""}
        headers, body = _Sink.received[-1]
        expected = "sha256=" + hmac.new(h["secret"].encode(), body, hashlib.sha256).hexdigest()
        assert headers["X-Mabix-Signature"] == expected and json.loads(body)["event"] == "ping"
        from mabixai.backend import events
        events.fire("lead.created", {"name": "Test"}, sync=True)
        assert json.loads(_Sink.received[-1][1])["data"]["name"] == "Test"
        events.fire("invoice.paid", {}, sync=True)  # not subscribed
        assert json.loads(_Sink.received[-1][1])["event"] == "lead.created"
        d = c.get(f"/api/v1/developer/webhooks/{h['id']}/deliveries", headers=admin).json()
        assert [x["event"] for x in d] == ["lead.created", "ping"] and d[0]["status_code"] == 200
    finally:
        srv.shutdown()
