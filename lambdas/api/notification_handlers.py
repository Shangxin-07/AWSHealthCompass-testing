"""Configuration > Email notifications.

GET  /api/notifications           settings + who the topic emails (and whether they've confirmed)
POST /api/notifications           {digestEnabled, deadlineAlertsEnabled, deadlineDays}
POST /api/notifications/preview   {kind: "digest" | "deadlines"} -> {subject, text}; sends nothing
POST /api/notifications/send      {kind: "digest"} -> sends the digest now
POST /api/notifications/recipients         {email} -> subscribe (SNS emails a confirmation link)
POST /api/notifications/recipients/remove  {email} -> unsubscribe

Recipients are whoever is subscribed to the topic, however they were added
(this card, the deployment's ops_alert_email, or the SNS console). GET also
suggests addresses not yet subscribed: the ops address and Compass users.

POSTs need the Admins group (handler RBAC). Deadline alerts aren't sent
from here: the daily job sends them and records what it alerted.
"""
from __future__ import annotations

import logging
import os
import re

import boto3
from botocore.exceptions import ClientError

try:
    from lambdas.api import dashboard_handlers as dh  # pragma: no cover
except ImportError:  # Lambda runtime layout
    import dashboard_handlers as dh

from resolve_core import notifications as nt

logger = logging.getLogger(__name__)

TOPIC_ARN = os.environ.get("NOTIFICATIONS_TOPIC_ARN", "")
DASHBOARD_URL = os.environ.get("DASHBOARD_URL", "")
_sns = boto3.client("sns")
_KINDS = ("digest", "deadlines")


_EMAIL_RE = re.compile(r"[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+")
_MAX_RECIPIENTS = 25
_MAX_SUGGESTIONS = 50
_PENDING = ("PendingConfirmation", "pending confirmation", "Deleted", "", None)


def _ops_email() -> str:
    return os.environ.get("OPS_ALERT_EMAIL", "").strip()


def _valid_email(value) -> bool:
    return isinstance(value, str) and len(value) <= 254 and bool(_EMAIL_RE.fullmatch(value))


def _subscriptions() -> list:
    """Every email subscription on the topic, however it was added (card, deploy or SNS console)."""
    if not TOPIC_ARN:
        return []
    out, kw = [], {"TopicArn": TOPIC_ARN}
    while True:
        r = _sns.list_subscriptions_by_topic(**kw)
        out += [s for s in r.get("Subscriptions", []) if s.get("Protocol") == "email"]
        if not r.get("NextToken"):
            return out
        kw["NextToken"] = r["NextToken"]


def _subscribers() -> list:
    ops = _ops_email().lower()
    return [{"endpoint": s.get("Endpoint", ""),
             "confirmed": s.get("SubscriptionArn") not in _PENDING,
             "managed": bool(ops) and s.get("Endpoint", "").lower() == ops}
            for s in _subscriptions()]


def _compass_users() -> list:
    """Emails of people in the Compass user pool (SSO and local users)."""
    pool = os.environ.get("USER_POOL_ID", "")
    if not pool:
        return []
    out, kw = [], {"UserPoolId": pool, "AttributesToGet": ["email"], "Limit": 60}
    for _ in range(10):   # 600 users is plenty for suggestions
        r = _cognito().list_users(**kw)
        for u in r.get("Users", []):
            if u.get("Enabled", True) is False:
                continue
            for a in u.get("Attributes", []):
                if a.get("Name") == "email" and _valid_email(a.get("Value")):
                    out.append(a["Value"])
        if not r.get("PaginationToken"):
            break
        kw["PaginationToken"] = r["PaginationToken"]
    return out


_cognito_client = None


def _cognito():
    global _cognito_client
    if _cognito_client is None:
        _cognito_client = boto3.client("cognito-idp")
    return _cognito_client


def _suggestions(subscribed) -> list:
    """Addresses worth subscribing that aren't yet: the deploy's ops address, then Compass users."""
    have = {e.lower() for e in subscribed}
    found = []
    if _ops_email():
        found.append({"email": _ops_email(), "source": "Deployment ops address"})
    try:
        found += [{"email": e, "source": "Compass user"} for e in sorted(set(_compass_users()), key=str.lower)]
    except ClientError:
        logger.exception("Couldn't list Compass users for suggestions")
    out, seen = [], set(have)
    for f in found:
        if f["email"].lower() not in seen:
            seen.add(f["email"].lower())
            out.append(f)
    return out[:_MAX_SUGGESTIONS]


def handle_notifications_get(event, context):
    try:
        settings = nt.load_settings(dh._config_table())
    except ClientError:
        logger.exception("Failed to read notification settings")
        return dh._error(500, "SYS_INTERNAL_ERROR", "Failed to read notification settings.")
    try:
        subs = _subscribers()
    except ClientError:
        logger.exception("Failed to list notification subscribers")
        subs = None
    suggestions = _suggestions([x["endpoint"] for x in subs or []]) if subs is not None else []
    return dh._success(200, {**settings, "configured": bool(TOPIC_ARN), "subscribers": subs,
                             "suggestions": suggestions, "maxRecipients": _MAX_RECIPIENTS,
                             "schedule": {"digest": "Mondays 08:00 Perth", "deadlines": "Daily 08:30 Perth"}})


def handle_notifications_save(event, context):
    settings, err = nt.validate_settings(dh._parse_body(event))
    if err:
        return dh._error(400, "INVALID_PARAM", err)
    try:
        nt.save_settings(dh._config_table(), settings, dh._actor(event), dh._now_iso())
    except ClientError:
        logger.exception("Failed to save notification settings")
        return dh._error(500, "SYS_INTERNAL_ERROR", "Failed to save notification settings.")
    return handle_notifications_get(event, context)


def _snapshot(now):
    stats = dh._stats_table()
    return nt.gather(dh._dynamodb.Table(dh.CAMPAIGNS_TABLE), stats, dh._config_table(), now)


def _kind(event):
    body = dh._parse_body(event) or {}
    kind = body.get("kind")
    return kind if kind in _KINDS else None


def handle_notifications_preview(event, context):
    kind = _kind(event)
    if not kind:
        return dh._error(400, "INVALID_PARAM", "kind must be digest or deadlines.")
    now = nt.now_utc()
    try:
        snap = _snapshot(now)
        if kind == "digest":
            # Routing gaps need a full resource scan: counted by the weekly job only.
            subject, text, counts = nt.build_digest(snap, now, DASHBOARD_URL)
            return dh._success(200, {"kind": kind, "subject": subject, "text": text, "counts": counts})
        settings = nt.load_settings(dh._config_table())
        rows = nt.due_alerts(snap, now, settings["deadlineDays"])
    except ClientError:
        logger.exception("Failed to build notification preview")
        return dh._error(500, "SYS_INTERNAL_ERROR", "Failed to read campaigns.")
    if not rows:
        return dh._success(200, {"kind": kind, "subject": None, "text": None, "counts": {"campaigns": 0}})
    subject, text = nt.build_deadline_alert(rows, now, DASHBOARD_URL)
    return dh._success(200, {"kind": kind, "subject": subject, "text": text, "counts": {"campaigns": len(rows)}})


def handle_notifications_send(event, context):
    if _kind(event) != "digest":
        return dh._error(400, "INVALID_PARAM", "Only the digest can be sent from here (kind: digest).")
    if not TOPIC_ARN:
        return dh._error(500, "SYS_CONFIG_ERROR", "Notifications topic not configured.")
    now = nt.now_utc()
    try:
        subject, text, counts = nt.build_digest(_snapshot(now), now, DASHBOARD_URL)
        nt.publish(_sns, TOPIC_ARN, subject, text)
    except ClientError:
        logger.exception("Failed to send the digest")
        return dh._error(502, "SEND_FAILED", "Couldn't send the digest.")
    logger.info("Digest sent from the dashboard by %s", dh._actor(event)[:64])
    return dh._success(200, {"sent": True, "subject": subject, "counts": counts})


def _email_param(event):
    body = dh._parse_body(event) or {}
    email = body.get("email")
    return email.strip() if isinstance(email, str) else None


def handle_recipient_add(event, context):
    """Subscribe an address (a person or a group mailbox). SNS emails it a confirmation link."""
    email = _email_param(event)
    if not _valid_email(email):
        return dh._error(400, "INVALID_PARAM", "Enter a valid email address.")
    if not TOPIC_ARN:
        return dh._error(500, "SYS_CONFIG_ERROR", "Notifications topic not configured.")
    try:
        subs = _subscriptions()
        if any(x.get("Endpoint", "").lower() == email.lower() for x in subs):
            return dh._error(409, "ALREADY_SUBSCRIBED", f"{email} already gets these emails (or has a confirmation waiting).")
        if len(subs) >= _MAX_RECIPIENTS:
            return dh._error(400, "TOO_MANY_RECIPIENTS",
                             f"Up to {_MAX_RECIPIENTS} addresses. Use a group mailbox to reach more people.")
        _sns.subscribe(TopicArn=TOPIC_ARN, Protocol="email", Endpoint=email)
    except ClientError:
        logger.exception("Failed to subscribe a notification recipient")
        return dh._error(502, "SUBSCRIBE_FAILED", "Couldn't add that address.")
    logger.info("Notification recipient added by %s", dh._actor(event)[:64])
    return handle_notifications_get(event, context)


def handle_recipient_remove(event, context):
    email = _email_param(event)
    if not _valid_email(email):
        return dh._error(400, "INVALID_PARAM", "Enter a valid email address.")
    if _ops_email() and email.lower() == _ops_email().lower():
        return dh._error(400, "MANAGED_RECIPIENT",
                         "This address is set by the deployment (ops_alert_email). Change it there.")
    try:
        match = [x for x in _subscriptions() if x.get("Endpoint", "").lower() == email.lower()]
        if not match:
            return dh._error(404, "NOT_FOUND", f"{email} isn't subscribed.")
        arns = [x["SubscriptionArn"] for x in match if x.get("SubscriptionArn") not in _PENDING]
        if not arns:
            return dh._error(409, "PENDING_CONFIRMATION",
                             "That address hasn't confirmed yet, so it can't be removed. "
                             "SNS drops unconfirmed addresses on its own after a few days.")
        for arn in arns:
            _sns.unsubscribe(SubscriptionArn=arn)
    except ClientError:
        logger.exception("Failed to unsubscribe a notification recipient")
        return dh._error(502, "UNSUBSCRIBE_FAILED", "Couldn't remove that address.")
    logger.info("Notification recipient removed by %s", dh._actor(event)[:64])
    return handle_notifications_get(event, context)
