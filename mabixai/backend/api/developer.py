"""Developer section (spec §11): API keys, webhooks, sandbox and usage logs.

Keys are shown once, stored as SHA-256 hashes, and act as their owner limited to their scopes.
Test keys are the sandbox: read-only. Live keys can write within their scopes.
Send a key as `X-API-Key: mbx_live_…` or `Authorization: Bearer mbx_live_…`.
"""
import secrets
from collections import Counter
from datetime import timedelta
from urllib.parse import urlparse

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import events
from ..config import settings
from ..db import get_db, utcnow
from ..models import ApiKey, ApiRequestLog, Webhook, WebhookDelivery
from ..security import API_SCOPES, ORG_ADMINS, audit, new_api_key, require, sha256

router = APIRouter(prefix="/api/v1/developer", tags=["developer"])


class KeyIn(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    mode: str = "test"
    scopes: list[str] = []


class HookIn(BaseModel):
    url: str = Field(min_length=8, max_length=500)
    events: list[str] = []
    active: bool = True


def _key_out(k):
    return {"id": k.id, "name": k.name, "mode": k.mode, "masked": k.prefix + "…" + "•" * 6, "scopes": k.scopes or [],
            "created_at": k.created_at, "last_used_at": k.last_used_at, "revoked": bool(k.revoked_at),
            "revoked_at": k.revoked_at}


def _owned(db, model, obj_id, user):
    o = db.get(model, obj_id)
    if not o or (user.role != "admin" and o.owner_id != user.id):
        raise HTTPException(404, "Not found")
    return o


@router.get("/scopes")
def scopes(user=Depends(require("teacher", *ORG_ADMINS, "team_member"))):
    return {"scopes": API_SCOPES, "events": events.EVENTS, "modes": {
        "test": "Sandbox — read-only, safe to share with a developer",
        "live": "Production — can write within its scopes; keep secret"}}


@router.get("/keys")
def list_keys(db: Session = Depends(get_db), user=Depends(require(*ORG_ADMINS))):
    q = select(ApiKey).order_by(ApiKey.created_at.desc())
    if user.role != "admin":
        q = q.where(ApiKey.owner_id == user.id)
    return [_key_out(k) for k in db.scalars(q)]


@router.post("/keys")
def create_key(body: KeyIn, db: Session = Depends(get_db), user=Depends(require(*ORG_ADMINS))):
    if body.mode not in ("test", "live"):
        raise HTTPException(400, "mode must be test or live")
    bad = [s for s in body.scopes if s not in API_SCOPES]
    if bad or not body.scopes:
        raise HTTPException(400, f"Choose scopes from {list(API_SCOPES)}" + (f" (unknown: {bad})" if bad else ""))
    raw, prefix = new_api_key(body.mode)
    k = ApiKey(owner_id=user.id, name=body.name, mode=body.mode, prefix=prefix, key_hash=sha256(raw),
               scopes=sorted(set(body.scopes)))
    db.add(k)
    audit(db, user.id, "api_key.create", k.name, mode=body.mode, scopes=k.scopes)
    db.commit()
    return {**_key_out(k), "key": raw, "note": "Copy this key now — it is not shown again."}


@router.post("/keys/{key_id}/revoke")
def revoke_key(key_id: str, db: Session = Depends(get_db), user=Depends(require(*ORG_ADMINS))):
    k = _owned(db, ApiKey, key_id, user)
    if not k.revoked_at:
        k.revoked_at = utcnow()
        audit(db, user.id, "api_key.revoke", k.id, name=k.name)
        db.commit()
    return _key_out(k)


@router.post("/keys/{key_id}/rotate")
def rotate_key(key_id: str, db: Session = Depends(get_db), user=Depends(require(*ORG_ADMINS))):
    """Revoke this key and issue a new one with the same name, mode and scopes."""
    old = _owned(db, ApiKey, key_id, user)
    if old.revoked_at:
        raise HTTPException(409, "Key is already revoked")
    old.revoked_at = utcnow()
    raw, prefix = new_api_key(old.mode)
    k = ApiKey(owner_id=user.id, name=old.name, mode=old.mode, prefix=prefix, key_hash=sha256(raw), scopes=old.scopes)
    db.add(k)
    audit(db, user.id, "api_key.rotate", old.id, new=k.id)
    db.commit()
    return {**_key_out(k), "key": raw, "note": "Copy this key now — it is not shown again."}


# ---------------------------------------------------------------- webhooks
def _check_url(url):
    u = urlparse(url)
    if u.scheme not in ("https", "http") or not u.hostname:
        raise HTTPException(400, "Webhook URL must be an http(s) URL")
    if settings.IS_PRODUCTION and u.scheme != "https":
        raise HTTPException(400, "Webhook URLs must use https in production")


def _hook_out(h, db, secret=False):
    last = db.scalar(select(WebhookDelivery).where(WebhookDelivery.webhook_id == h.id).order_by(WebhookDelivery.id.desc()))
    out = {"id": h.id, "url": h.url, "events": h.events or [], "active": h.active, "created_at": h.created_at,
           "last_delivery": {"event": last.event, "status_code": last.status_code, "error": last.error,
                             "at": last.created_at} if last else None}
    if secret:
        out["secret"] = h.secret
    return out


@router.get("/webhooks")
def list_hooks(db: Session = Depends(get_db), user=Depends(require(*ORG_ADMINS))):
    q = select(Webhook).order_by(Webhook.created_at.desc())
    if user.role != "admin":
        q = q.where(Webhook.owner_id == user.id)
    return [_hook_out(h, db) for h in db.scalars(q)]


@router.post("/webhooks")
def create_hook(body: HookIn, db: Session = Depends(get_db), user=Depends(require(*ORG_ADMINS))):
    _check_url(body.url)
    bad = [e for e in body.events if e not in events.EVENTS]
    if bad or not body.events:
        raise HTTPException(400, f"Choose events from {list(events.EVENTS)}")
    h = Webhook(owner_id=user.id, url=body.url, events=sorted(set(body.events)), active=body.active,
                secret="whsec_" + secrets.token_urlsafe(24))
    db.add(h)
    audit(db, user.id, "webhook.create", body.url, events=h.events)
    db.commit()
    return _hook_out(h, db, secret=True)


@router.patch("/webhooks/{hook_id}")
def edit_hook(hook_id: str, body: HookIn, db: Session = Depends(get_db), user=Depends(require(*ORG_ADMINS))):
    h = _owned(db, Webhook, hook_id, user)
    _check_url(body.url)
    if any(e not in events.EVENTS for e in body.events):
        raise HTTPException(400, "Unknown event")
    h.url, h.events, h.active = body.url, sorted(set(body.events)), body.active
    db.commit()
    return _hook_out(h, db)


@router.delete("/webhooks/{hook_id}")
def delete_hook(hook_id: str, db: Session = Depends(get_db), user=Depends(require(*ORG_ADMINS))):
    h = _owned(db, Webhook, hook_id, user)
    audit(db, user.id, "webhook.delete", h.url)
    db.delete(h)
    db.commit()
    return {"ok": True}


@router.get("/webhooks/{hook_id}/secret")
def hook_secret(hook_id: str, db: Session = Depends(get_db), user=Depends(require(*ORG_ADMINS))):
    return {"secret": _owned(db, Webhook, hook_id, user).secret}


@router.post("/webhooks/{hook_id}/test")
def test_hook(hook_id: str, db: Session = Depends(get_db), user=Depends(require(*ORG_ADMINS))):
    h = _owned(db, Webhook, hook_id, user)
    code, err = events._deliver(h.id, h.url, h.secret, "ping", {"message": "Test event from Mabix", "webhook_id": h.id})
    return {"ok": bool(code and 200 <= code < 300), "status_code": code, "error": err}


@router.get("/webhooks/{hook_id}/deliveries")
def hook_deliveries(hook_id: str, db: Session = Depends(get_db), user=Depends(require(*ORG_ADMINS))):
    _owned(db, Webhook, hook_id, user)
    rows = db.scalars(select(WebhookDelivery).where(WebhookDelivery.webhook_id == hook_id)
                      .order_by(WebhookDelivery.id.desc()).limit(100)).all()
    return [{"event": d.event, "status_code": d.status_code, "error": d.error, "ms": d.ms, "at": d.created_at} for d in rows]


# ---------------------------------------------------------------- usage
@router.get("/usage")
def usage(days: int = 14, db: Session = Depends(get_db), user=Depends(require(*ORG_ADMINS))):
    since = utcnow() - timedelta(days=max(1, min(days, 90)))
    keys = db.scalars(select(ApiKey) if user.role == "admin" else select(ApiKey).where(ApiKey.owner_id == user.id)).all()
    names = {k.id: k.name for k in keys}
    rq = select(ApiRequestLog).where(ApiRequestLog.created_at >= since)
    if user.role != "admin":
        rq = rq.where(ApiRequestLog.key_id.in_(list(names) or [""]))
    rows = db.scalars(rq.order_by(ApiRequestLog.id.desc()).limit(20000)).all()
    by_day = Counter(r.created_at.date().isoformat() for r in rows)
    return {"days": days, "total": len(rows), "errors": sum(1 for r in rows if r.status >= 400),
            "by_day": [{"day": (since + timedelta(days=i + 1)).date().isoformat(),
                        "calls": by_day.get((since + timedelta(days=i + 1)).date().isoformat(), 0)} for i in range(days)],
            "by_key": [{"key_id": k, "name": names.get(k, k), "calls": n} for k, n in Counter(r.key_id for r in rows).most_common()],
            "top_paths": [{"path": p, "calls": n} for p, n in Counter(r.path for r in rows).most_common(10)],
            "recent": [{"at": r.created_at, "key": names.get(r.key_id, r.key_id), "method": r.method, "path": r.path,
                        "status": r.status, "ms": r.ms} for r in rows[:100]]}
