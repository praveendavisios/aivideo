"""In-app notifications and signed webhook delivery.

notify(db, user_ids, ...)    — adds Notification rows (committed by the caller).
fire(event, payload, ...)    — POSTs the event to every matching active webhook in a background thread.

Webhook request: POST <url>, JSON body {"id", "event", "created_at", "data"}, headers
  X-Mabix-Event: <event>
  X-Mabix-Signature: sha256=<hex HMAC-SHA256 of the raw body with the webhook secret>
Every attempt is stored in webhook_deliveries (status code or error, duration).
"""
import hashlib
import hmac
import json
import logging
import secrets
import threading
import time
import urllib.error
import urllib.request

from sqlalchemy import select

from . import db as dbm
from .models import Notification, User, Webhook, WebhookDelivery

log = logging.getLogger("mabcat.events")

EVENTS = {
    "lead.created": "A new admission enquiry was created (form, website or staff)",
    "attendance.absent": "A student was marked absent",
    "circular.published": "A circular / announcement was published",
    "exam.graded": "Marks were entered for a student",
    "invoice.created": "A fee invoice was created",
    "invoice.paid": "A fee invoice was fully paid",
    "message.created": "A message was sent",
    "mabcat.status_changed": "A MabCat robot connected or disconnected",
    "video.generated": "A studio video finished generating",
    "ping": "Test event (Send test)",
}


def notify(db, user_ids, kind, title, body="", link=""):
    for uid in {u for u in user_ids if u}:
        db.add(Notification(user_id=uid, kind=kind, title=title[:200], body=(body or "")[:500], link=link[:200]))


def _sign(secret, body):
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _deliver(hook_id, url, secret, event, payload):
    body = json.dumps({"id": "evt_" + secrets.token_hex(8), "event": event, "created_at": int(time.time()),
                       "data": payload}, default=str).encode()
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "Content-Type": "application/json", "User-Agent": "Mabix-Webhooks/1.0",
        "X-Mabix-Event": event, "X-Mabix-Signature": _sign(secret, body)})
    t0, code, err = time.time(), None, ""
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            code = r.status
    except urllib.error.HTTPError as exc:
        code, err = exc.code, f"HTTP {exc.code}"
    except Exception as exc:
        err = f"{exc.__class__.__name__}: {exc}"[:300]
    try:
        with dbm.session_scope() as s:
            s.add(WebhookDelivery(webhook_id=hook_id, event=event, status_code=code, error=err,
                                  ms=int((time.time() - t0) * 1000)))
    except Exception:
        log.exception("could not record webhook delivery")
    return code, err


def hooks_for(db, event, center_id=None):
    rows = db.scalars(select(Webhook).where(Webhook.active.is_(True))).all()
    out = []
    for h in rows:
        if event != "ping" and event not in (h.events or []):
            continue
        owner = db.get(User, h.owner_id)
        if not owner or not owner.active:
            continue
        # admins receive every event; others only events of their own center
        if owner.role == "admin" or (center_id and owner.center_id == center_id):
            out.append((h.id, h.url, h.secret))
    return out


def _lookup_and_deliver(event, payload, center_id):
    try:
        with dbm.session_scope() as s:
            targets = hooks_for(s, event, center_id)
    except Exception:
        log.exception("webhook lookup failed")
        return []
    return [_deliver(*t, event, payload) for t in targets]


def fire(event, payload, center_id=None, sync=False):
    """Send an event to matching webhooks (background thread unless sync). Never raises.

    Call it after the caller's transaction has committed."""
    if sync:
        return _lookup_and_deliver(event, payload, center_id)
    threading.Thread(target=_lookup_and_deliver, args=(event, payload, center_id), daemon=True).start()
    return []
