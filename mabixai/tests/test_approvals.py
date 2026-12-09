"""Admin: everything waiting for approval in one list, and "Approve all" (GET /approvals, POST /approvals/approve-all)."""
from mabixai.tests import fixtures
from mabixai.tests.test_conversation import app, client, home  # noqa: F401
from mabixai.tests.test_lessons import upload
from mabixai.tests.test_today import _video


def _draft_plan(node_id):
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import LessonPlan
    with session_scope() as db:
        p = LessonPlan(node_id=node_id, status="draft", content={"explanation": "x"})
        db.add(p)
        db.flush()
        return p.id


def test_only_an_admin_sees_and_approves_everything(client, home):
    from mabixai.tests.test_mabcat import login
    teacher = login(client, "t@conv.test", "secret-pass")
    assert client.get("/api/v1/approvals", headers=teacher).status_code == 403
    assert client.post("/api/v1/approvals/approve-all", headers=home["parent"], json={}).status_code == 403
    assert client.post("/api/v1/approvals/approve-all", headers=home["admin"], json={"kinds": ["x"]}).status_code == 400


def test_approve_all_approves_publishes_and_says_what_it_skipped(client, home, tmp_path):
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import AuditLog, LessonPlan, Material
    admin = home["admin"]
    cur = upload(client, admin, "Leaves (bulk)", fixtures.make_docx(str(tmp_path / "leaf.docx")), review=False)
    assert cur["review_status"] == "NEEDS_REVIEW"
    plan = _draft_plan(home["ids"]["Photosynthesis"])
    ready, busy = _video(home["ids"]["Photosynthesis"]), _video(home["ids"]["Parts of a Leaf"], status="processing")

    a = client.get("/api/v1/approvals", headers=admin).json()
    assert cur["id"] in [c["id"] for c in a["curricula"]] and plan in [p["id"] for p in a["plans"]]
    assert {ready, busy} <= {m["id"] for m in a["materials"]} and a["counts"]["total"] >= 4
    only = client.get("/api/v1/approvals", headers=admin, params={"curriculum_id": cur["id"]}).json()
    assert [c["id"] for c in only["curricula"]] == [cur["id"]] and plan not in [p["id"] for p in only["plans"]]

    r = client.post("/api/v1/approvals/approve-all", headers=admin, json={"note": "checked term 1"})
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["approved"]["curricula"] >= 1 and got["approved"]["published"] >= 1
    assert got["approved"]["plans"] >= 1 and got["approved"]["materials"] >= 1
    assert [s["id"] for s in got["skipped"]] == [busy] and "processing" in got["skipped"][0]["why"]
    c = client.get(f"/api/v1/curricula/{cur['id']}", headers=admin).json()
    assert c["review_status"] == "PUBLISHED" and c["teachable"]
    with session_scope() as db:
        assert db.get(LessonPlan, plan).status == "approved"
        assert db.get(Material, ready).approval == "approved" and db.get(Material, busy).approval == "pending"
        assert db.query(AuditLog).filter(AuditLog.action == "approvals.approve_all").count() == 1
        assert db.query(AuditLog).filter(AuditLog.action == "curriculum.review.publish", AuditLog.target == cur["id"]).count() == 1
    left = client.get("/api/v1/approvals", headers=admin).json()
    assert left["counts"]["curricula"] == 0 and left["counts"]["plans"] == 0 and [m["id"] for m in left["materials"]] == [busy]

    # approve without publishing: the curriculum stops at APPROVED
    cur2 = upload(client, admin, "Roots (bulk)", fixtures.make_docx(str(tmp_path / "root.docx")), review=False)
    r = client.post("/api/v1/approvals/approve-all", headers=admin,
                    json={"curriculum_id": cur2["id"], "kinds": ["curricula"], "publish": False}).json()
    assert r["approved"]["curricula"] == 1 and r["approved"]["published"] == 0
    assert client.get(f"/api/v1/curricula/{cur2['id']}", headers=admin).json()["review_status"] == "APPROVED"
    with session_scope() as db:
        db.query(Material).filter(Material.id.in_([ready, busy])).delete()
        db.query(LessonPlan).filter(LessonPlan.id == plan).delete()


def test_prepare_all_writes_missing_plans_then_approves_and_publishes(client, home, tmp_path):
    from mabixai.backend.db import session_scope
    from mabixai.backend.models import AuditLog, CurriculumNode, LessonPlan
    admin = home["admin"]
    assert client.post("/api/v1/approvals/prepare-all", headers=home["parent"], json={}).status_code == 403
    cur = upload(client, admin, "Stems (prepare all)", fixtures.make_docx(str(tmp_path / "stem.docx")), review=False)
    r = client.post("/api/v1/approvals/prepare-all", headers=admin, json={"curriculum_id": cur["id"]})
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["prepared"] >= 1 and got["approved"]["published"] == 1 and got["approved"]["plans"] == got["prepared"]
    assert client.get(f"/api/v1/curricula/{cur['id']}", headers=admin).json()["review_status"] == "PUBLISHED"
    with session_scope() as db:
        ids = [n.id for n in db.query(CurriculumNode).filter(CurriculumNode.curriculum_id == cur["id"])]
        plans = db.query(LessonPlan).filter(LessonPlan.node_id.in_(ids)).all()
        assert plans and all(p.status == "approved" and p.generator == "offline" for p in plans)
        assert db.query(AuditLog).filter(AuditLog.action == "approvals.prepare_all").count() == 1
    again = client.post("/api/v1/approvals/prepare-all", headers=admin, json={"curriculum_id": cur["id"]}).json()
    assert again["prepared"] == 0  # every lesson has a plan now
    assert client.post("/api/v1/approvals/prepare-all", headers=admin, json={"curriculum_id": "nope"}).status_code == 404


def test_edit_a_published_curriculum_then_republish(client, home, tmp_path):
    admin = home["admin"]
    cur = upload(client, admin, "Seeds (republish)", fixtures.make_docx(str(tmp_path / "seed.docx")), review=False)
    client.post("/api/v1/approvals/prepare-all", headers=admin, json={"curriculum_id": cur["id"]})
    c = client.get(f"/api/v1/curricula/{cur['id']}", headers=admin).json()
    assert c["review_status"] == "PUBLISHED" and c["edits_since_publish"] == 0 and "republish" in c["review_actions"]
    node = next(n for n in c["tree"] if n.get("children")) if c.get("tree") else None
    nid = (node["children"][0] if node else c["tree"][0])["id"]
    r = client.patch(f"/api/v1/nodes/{nid}", headers=admin, json={"title": "Seeds and how they grow"})
    assert r.status_code == 200, r.text
    c = client.get(f"/api/v1/curricula/{cur['id']}", headers=admin).json()
    assert c["review_status"] == "PUBLISHED" and c["edits_since_publish"] >= 1  # still taught while being edited
    r = client.post(f"/api/v1/curricula/{cur['id']}/review", headers=admin, json={"action": "republish", "note": "renamed"})
    assert r.status_code == 200, r.text
    assert r.json()["review_status"] == "PUBLISHED" and r.json()["edits_since_publish"] == 0
    rep = client.get(f"/api/v1/curricula/{cur['id']}/report", headers=admin).json()
    assert any(e["stage"] == "published" and "republished" in e["message"] for e in rep["log"])
    audit = client.get(f"/api/v1/curricula/{cur['id']}/audit", headers=admin).json()
    assert any(a["action"] == "curriculum.review.republish" for a in audit)
