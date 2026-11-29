"""All nine roles can sign in; organizations are isolated; studio libraries are per workspace."""
import re

import pytest
from fastapi.testclient import TestClient


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    from mabixai.backend.main import create_app
    d = tmp_path_factory.mktemp("roles")
    return TestClient(create_app(mount_studio=True, database_url=f"sqlite:///{d}/r.db"))


def api(c, email, pw):
    r = c.post("/api/v1/auth/login", json={"email": email, "password": pw})
    assert r.status_code == 200, (email, r.text)
    return {"Authorization": "Bearer " + r.json()["token"]}


def csrf(c, path):
    return re.search(r'name="_csrf" value="([^"]+)"', c.get(path).text).group(1)


def web_login(c, user, pw):
    c.cookies.clear()
    return c.post("/login", data={"username": user, "password": pw, "_csrf": csrf(c, "/login")}, follow_redirects=False)


def signup(c, **form):
    c.cookies.clear()
    form["_csrf"] = csrf(c, "/signup")
    return c.post("/signup", data=form, follow_redirects=False)


@pytest.fixture(scope="module")
def world(app):
    c = app
    assert signup(c, account_type="institute", name="Asha", email="asha@school.in", password="secret-pass1",
                  org_name="Sunrise School", subtype="school").status_code == 302
    assert signup(c, account_type="institute", name="Ben", email="ben@tuition.in", password="secret-pass1",
                  org_name="Ben Tuition").status_code == 302
    assert signup(c, account_type="business", name="Bo", email="bo@shop.in", password="secret-pass1",
                  org_name="Bo Shop").status_code == 302
    assert signup(c, account_type="individual", name="Indu", email="indu@me.in", password="secret-pass1").status_code == 302
    r = signup(c, account_type="individual", name="X", email="indu@me.in", password="secret-pass1")
    assert r.status_code == 400 and "already exists" in r.text
    owner, ben, bo = api(c, "asha@school.in", "secret-pass1"), api(c, "ben@tuition.in", "secret-pass1"), api(c, "bo@shop.in", "secret-pass1")
    # the owner builds the institute
    for email, role in (("office@school.in", "institute_admin"), ("t@school.in", "teacher"), ("p@school.in", "parent")):
        r = c.post("/api/v1/users", headers=owner, json={"email": email, "role": role, "password": "secret-pass"})
        assert r.status_code == 200, r.text
    assert c.post("/api/v1/users", headers=owner, json={"email": "x@x.in", "role": "admin", "password": "secret-pass"}).status_code == 403
    assert c.post("/api/v1/users", headers=owner, json={"email": "x@x.in", "role": "team_member", "password": "secret-pass"}).status_code == 403
    office = api(c, "office@school.in", "secret-pass")
    parent = next(u for u in c.get("/api/v1/users", headers=office).json() if u["role"] == "parent")
    st = c.post("/api/v1/students", headers=office, json={"display_name": "Meera", "grade": "6", "parent_id": parent["id"]})
    assert st.status_code == 200, st.text
    st = st.json()
    r = c.post("/api/v1/users", headers=office, json={"email": "meera@school.in", "role": "student", "password": "secret-pass",
                                                      "student_id": st["id"]})
    assert r.status_code == 200, r.text
    assert c.post("/api/v1/users", headers=office, json={"email": "t2@school.in", "role": "teacher", "password": "secret-pass"}).status_code == 403
    # business team
    assert c.post("/api/v1/users", headers=bo, json={"email": "tm@shop.in", "role": "team_member", "password": "secret-pass"}).status_code == 200
    assert c.post("/api/v1/users", headers=bo, json={"email": "t3@shop.in", "role": "teacher", "password": "secret-pass"}).status_code == 403
    return {"owner": owner, "ben": ben, "bo": bo, "office": office, "student": st, "parent": parent}


def test_every_role_can_sign_in_and_lands_on_its_home(app, world):
    c = app
    for user, pw, home in (("admin", "admin", "/dashboard"), ("asha@school.in", "secret-pass1", "/dashboard"),
                           ("office@school.in", "secret-pass", "/students"), ("t@school.in", "secret-pass", "/curriculum"),
                           ("meera@school.in", "secret-pass", "/exams"), ("p@school.in", "secret-pass", "/students"),
                           ("bo@shop.in", "secret-pass1", "/dashboard"), ("tm@shop.in", "secret-pass", "/dashboard"),
                           ("indu@me.in", "secret-pass1", "/dashboard")):
        assert web_login(c, user, pw).status_code == 302, user
        assert c.get("/home", follow_redirects=False).headers["location"].endswith(home), user
        nav = c.get(home).text.split('<nav class="nav">')[1].split("</nav>")[0]
        for href in set(re.findall(r'href="(/[^"]*)"', nav)):  # every sidebar link opens for that role
            assert c.get(href, follow_redirects=False).status_code == 200, (user, href)


def test_role_menus(app, world):
    c = app
    web_login(c, "bo@shop.in", "secret-pass1")
    html = c.get("/dashboard").text
    assert "Team members" in html and "Business settings" in html and "API keys" in html and "Attendance" not in html
    web_login(c, "indu@me.in", "secret-pass1")
    html = c.get("/dashboard").text
    assert "AI Video Studio" in html and "Users" not in html and "API keys" not in html
    assert c.get("/settings", follow_redirects=False).status_code == 302
    web_login(c, "meera@school.in", "secret-pass")
    html = c.get("/exams").text
    assert "My courses" in html and "My fees" in html and "AI Video Studio" not in html
    assert c.get("/dashboard", follow_redirects=False).status_code == 302


def test_organizations_are_isolated(app, world):
    c, owner, ben, office = app, world["owner"], world["ben"], world["office"]
    assert [s["display_name"] for s in c.get("/api/v1/students", headers=owner).json()] == ["Meera"]
    assert c.get("/api/v1/students", headers=ben).json() == []
    assert c.get(f"/api/v1/students/{world['student']['id']}/attendance", headers=ben).status_code == 404
    assert {u["email"] for u in c.get("/api/v1/users", headers=ben).json()} == {"ben@tuition.in"}
    assert len(c.get("/api/v1/centers", headers=ben).json()) == 1
    # enquiries + fees stay inside the institute
    c.post("/api/v1/enquiries", headers=office, json={"name": "Lead A", "phone": "1"})
    assert c.get("/api/v1/enquiries", headers=ben).json()["enquiries"] == []
    assert len(c.get("/api/v1/enquiries", headers=owner).json()["enquiries"]) == 1
    r = c.post("/api/v1/invoices", headers=ben, json={"title": "Fee", "amount": 10, "student_ids": [world["student"]["id"]]})
    assert r.status_code == 404
    assert c.post("/api/v1/invoices", headers=office, json={"title": "Term", "amount": 100,
                                                            "student_ids": [world["student"]["id"]]}).status_code == 200
    me = api(c, "meera@school.in", "secret-pass")
    assert c.get("/api/v1/invoices", headers=me).json()["summary"]["outstanding"] == 100
    assert c.get("/api/v1/invoices", headers=ben).json()["invoices"] == []
    # owners edit only their own organization
    mine = c.get("/api/v1/centers", headers=owner).json()[0]
    assert mine["kind"] == "institute" and mine["subtype"] == "school"
    other = c.get("/api/v1/centers", headers=ben).json()[0]
    assert c.patch(f"/api/v1/centers/{other['id']}", headers=owner, json={"name": "Hacked", "active": True}).status_code == 404
    assert c.patch(f"/api/v1/centers/{mine['id']}", headers=owner, json={"name": "Sunrise Public School", "kind": "business"}).json()["kind"] == "institute"


def test_student_login_sees_own_work(app, world):
    c, owner = app, world["owner"]
    t = api(c, "t@school.in", "secret-pass")
    cls = c.post("/api/v1/classes?name=6A", headers=t).json()
    assert c.post(f"/api/v1/classes/{cls['id']}/members", headers=t, json={"student_id": world["student"]["id"]}).status_code == 200
    e = c.post("/api/v1/exams", headers=t, json={"class_id": cls["id"], "title": "Essay", "max_marks": 10}).json()
    me = api(c, "meera@school.in", "secret-pass")
    sid = world["student"]["id"]
    assert [x["title"] for x in c.get(f"/api/v1/students/{sid}/exams", headers=me).json()["exams"]] == ["Essay"]
    assert c.post(f"/api/v1/exams/{e['id']}/submit", headers=me, json={"student_id": sid, "submission": "My essay"}).status_code == 200
    assert c.delete(f"/api/v1/students/{sid}", headers=me).status_code == 404  # cannot delete itself
    assert c.get("/api/v1/users", headers=me).status_code == 403
    # the office sees the class of its institute
    assert [x["name"] for x in c.get("/api/v1/classes", headers=world["office"]).json()] == ["6A"]
    assert [x["name"] for x in c.get("/api/v1/classes", headers=world["ben"]).json()] == []


def test_developer_keys_are_per_owner(app, world):
    c = app
    k = c.post("/api/v1/developer/keys", headers=world["bo"], json={"name": "Shop site", "scopes": ["students:read"]})
    assert k.status_code == 200
    assert c.get("/api/v1/developer/keys", headers=world["owner"]).json() == []
    assert [x["name"] for x in c.get("/api/v1/developer/keys", headers=world["bo"]).json()] == ["Shop site"]
    tm = api(c, "tm@shop.in", "secret-pass")
    assert c.get("/api/v1/developer/keys", headers=tm).status_code == 403


def test_studio_library_is_per_workspace(app, world):
    c = app
    web_login(c, "indu@me.in", "secret-pass1")
    tok = csrf(c, "/upload")
    r = c.post("/api/studio/short", data={"prompt": "A short about the ocean and its creatures", "review": "1"},
               headers={"X-CSRF-Token": tok})
    assert r.status_code in (200, 201, 202), r.text
    vid = r.json().get("video_id") or r.json()["video"]["id"]
    assert c.get(f"/api/videos/{vid}").status_code == 200
    assert c.get("/api/videos").json()["total"] == 1
    web_login(c, "bo@shop.in", "secret-pass1")
    assert c.get(f"/api/videos/{vid}").status_code == 404
    assert c.get("/api/videos").json()["total"] == 0 and c.get("/api/stats").json()["stats"]["total"] == 0
    assert c.get("/api/settings").status_code == 403  # shared AI settings stay with the Super Admin
    web_login(c, "admin", "admin")
    assert c.get(f"/api/videos/{vid}").status_code == 200
