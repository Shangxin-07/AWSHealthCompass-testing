"""Email notifications: the weekly digest and approaching-deadline alerts.

Both go to the ``compass-notifications`` SNS topic (email subscribers) as
plain text. The scheduled Notifications Lambda and the dashboard's
Preview / Send now buttons build them with the same functions here.

* Digest (weekly): what needs attention — alert types waiting for approval,
  campaigns due in the next 30 days with unresolved resources, routing
  gaps — and what happened this week (new campaigns, archived accounts).
* Deadline alerts (daily): campaigns whose deadline is within one of the
  configured thresholds (default 14 and 3 days) and that still have
  unresolved resources without a ticket. Each campaign is alerted once per
  threshold (``deadlineAlerts`` on the campaign item), so one email per day
  at most, and only when something new crosses a threshold.

Archived accounts (left the organization) are left out everywhere.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from botocore.exceptions import ClientError

from resolve_core import account_archive, campaign_stats
from resolve_core.dispatch import evaluate_dispatch, is_held_back

logger = logging.getLogger(__name__)

SETTINGS_PK = "NOTIFICATION_SETTINGS"
DEFAULT_DEADLINE_DAYS = [14, 3]
_MAX_THRESHOLDS = 5
_MAX_DAYS = 180
SOON_DAYS = 30            # digest "due soon" window
_LIST_LIMIT = 15          # rows per digest section
_ALERT_LIST_LIMIT = 50    # rows per deadline alert
_SCAN_BUDGET_S = 60.0
_ROUTED = ("resourceTag", "accountTag", "account", "service", "default")
_OPEN_STATES = ("ACTIVE", "PARTIAL", "FILTERED")
_SUBJECT_MAX = 100        # SNS email subject limit


# ---------------------------------------------------------------- settings

def load_settings(config_table: Any) -> Dict[str, Any]:
    item = config_table.get_item(Key={"pk": SETTINGS_PK}).get("Item") or {}
    days = [int(d) for d in item.get("deadline_days", DEFAULT_DEADLINE_DAYS)]
    return {
        "digestEnabled": item.get("digest_enabled", True) is not False,
        "deadlineAlertsEnabled": item.get("deadline_alerts_enabled", True) is not False,
        "deadlineDays": sorted(set(days), reverse=True),
        "updatedBy": item.get("updated_by"),
        "updatedAt": item.get("updated_at"),
    }


def validate_settings(body: Any) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    if not isinstance(body, dict):
        return None, "Request body must be a JSON object."
    out: Dict[str, Any] = {}
    for key in ("digestEnabled", "deadlineAlertsEnabled"):
        if not isinstance(body.get(key), bool):
            return None, f"{key} (boolean) is required."
        out[key] = body[key]
    days = body.get("deadlineDays")
    if (not isinstance(days, list) or not 1 <= len(days) <= _MAX_THRESHOLDS
            or not all(isinstance(d, int) and not isinstance(d, bool) and 0 <= d <= _MAX_DAYS for d in days)):
        return None, f"deadlineDays must be 1-{_MAX_THRESHOLDS} whole numbers of days, 0-{_MAX_DAYS}."
    out["deadlineDays"] = sorted(set(days), reverse=True)
    return out, None


def save_settings(config_table: Any, settings: Dict[str, Any], by: str, now: str) -> None:
    config_table.put_item(Item={
        "pk": SETTINGS_PK,
        "digest_enabled": settings["digestEnabled"],
        "deadline_alerts_enabled": settings["deadlineAlertsEnabled"],
        "deadline_days": settings["deadlineDays"],
        "updated_by": str(by)[:256],
        "updated_at": now,
    })


# ---------------------------------------------------------------- snapshot

def _scan(table: Any, **kw) -> List[dict]:
    out: List[dict] = []
    while True:
        r = table.scan(**kw)
        out.extend(r.get("Items", []))
        if "LastEvaluatedKey" not in r:
            return out
        kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]


def _parse_time(s: Any) -> Optional[datetime]:
    if not isinstance(s, str) or not s:
        return None
    try:
        t = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def days_left(deadline: Any, now: datetime) -> Optional[int]:
    """Whole days until the deadline (ceil, like the dashboard); negative = overdue."""
    t = _parse_time(deadline)
    if t is None:
        return None
    secs = (t - now).total_seconds()
    return int(-(-secs // 86400))


# Same words as the dashboard's formatTitle (types.ts).
_ACRONYMS = {"acm", "ami", "api", "dns", "ebs", "ec2", "ecs", "eks", "emr", "hwa", "iam", "iot", "ip",
             "kms", "mfa", "os", "rds", "s3", "sdk", "sns", "sqs", "ssl", "sso", "tls", "vm", "vpc", "vpn", "waf"}


def display_name(campaign: dict) -> str:
    service = campaign.get("service", "") or ""
    if campaign.get("deprecatedVersion"):
        return f"{service} {campaign['deprecatedVersion']}"
    kind = (campaign.get("eventTypeCode") or "").removeprefix("AWS_")
    if service and kind.startswith(service.upper() + "_"):
        kind = kind[len(service) + 1:]
    words = [w.upper() if w in _ACRONYMS or any(ch.isdigit() for ch in w) else w
             for w in kind.lower().split("_") if w]
    text = " ".join(words)
    return (text[:1].upper() + text[1:]) if text else service


def gather(campaigns_table: Any, stats_table: Any, config_table: Any, now: datetime) -> Dict[str, Any]:
    """Everything both emails need, read once."""
    campaigns = _scan(campaigns_table)
    archived = account_archive.load_records(config_table)
    archived_ids = {a for a, r in archived.items() if r["state"] != account_archive.RESTORED}
    stats: Dict[str, List[dict]] = {}
    if stats_table is not None:
        for it in _scan(stats_table):
            if it.get("accountId") in archived_ids:
                continue
            stats.setdefault(it.get("campaignId", ""), []).append(campaign_stats.summarize_account(it))
    preset = config_table.get_item(Key={"pk": "DISPATCH_PRESET"}, ConsistentRead=True).get("Item") or {}
    rules = _scan(config_table, FilterExpression="begins_with(pk, :p)", ConsistentRead=True,
                  ExpressionAttributeValues={":p": "DISPATCH_RULE#"})
    return {"campaigns": campaigns, "stats": stats, "archived": archived, "archivedIds": archived_ids,
            "dispatch": {"mode": preset.get("mode", "all"), "rules": rules,
                         "actionability_filter": preset.get("actionability_filter", "all_actionable")}}


def campaign_rows(snap: Dict[str, Any], now: datetime) -> List[Dict[str, Any]]:
    """Open campaigns with what's left to do (archived accounts left out)."""
    rows = []
    for c in snap["campaigns"]:
        if (c.get("status") or "ACTIVE").upper() not in _OPEN_STATES:
            continue
        accts = snap["stats"].get(c.get("campaignId", ""), [])
        if not accts and snap["archivedIds"] and c.get("affectedAccount") in snap["archivedIds"]:
            continue   # legacy campaign of an archived account
        unresolved = sum(max(0, a["total"] - a["resolved"]) for a in accts)
        rows.append({
            "campaignId": c.get("campaignId", ""),
            "name": display_name(c),
            "service": c.get("service", ""),
            "eventTypeCode": c.get("eventTypeCode", ""),
            "deadline": c.get("startTime", ""),
            "daysLeft": days_left(c.get("startTime"), now),
            "heldBack": is_held_back(c),
            "unresolved": unresolved,
            "accountsUnresolved": sum(1 for a in accts if a["total"] - a["resolved"] > 0),
            "accountsUnticketed": sum(1 for a in accts if a["unticketedUnresolved"] > 0),
            "unticketedUnresolved": sum(a["unticketedUnresolved"] for a in accts),
            "createdAt": c.get("createdAt", ""),
            "alerted": {str(x) for x in (c.get("deadlineAlerts") or [])},
        })
    return rows


def pending_types(snap: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Alert types waiting for approval (whitelist on), most held-back campaigns first."""
    if snap["dispatch"]["mode"] != "custom":
        return []
    types: Dict[tuple, dict] = {}
    for c in snap["campaigns"]:
        key = (c.get("eventTypeCode", ""), c.get("eventTypeCategory", ""))
        if not key[0]:
            continue
        t = types.setdefault(key, {"eventTypeCode": key[0], "service": c.get("service", ""),
                                   "campaigns": 0, "heldBack": 0})
        t["campaigns"] += 1
        t["heldBack"] += 1 if is_held_back(c) else 0
    out = [t for (code, cat), t in types.items()
           if not evaluate_dispatch(code, cat, snap["dispatch"]).get("dispatched")]
    out.sort(key=lambda t: (-t["heldBack"], t["eventTypeCode"]))
    return out


def routing_gaps(resources_table: Any, snap: Dict[str, Any]) -> Optional[int]:
    """Sent resources with no route (what Ticket Delivery calls failed); None if not counted."""
    if resources_table is None:
        return None
    held = {c.get("campaignId") for c in snap["campaigns"] if is_held_back(c)}
    n, kw, deadline = 0, {"ProjectionExpression": "campaignId, accountId, routedVia"}, time.monotonic() + _SCAN_BUDGET_S
    try:
        while True:
            r = resources_table.scan(**kw)
            for it in r.get("Items", []):
                if it.get("routedVia") in _ROUTED or it.get("accountId") in snap["archivedIds"]:
                    continue
                if it.get("routedVia") != "error" and it.get("campaignId") in held:
                    continue
                n += 1
            if "LastEvaluatedKey" not in r:
                return n
            if time.monotonic() > deadline:
                return None
            kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]
    except ClientError:
        logger.exception("Routing gap count failed")
        return None


# ---------------------------------------------------------------- text

def _days_text(d: Optional[int]) -> str:
    if d is None:
        return "no date"
    return f"{-d}d overdue" if d < 0 else f"{d}d"


def _row_line(r: Dict[str, Any], unticketed: bool = False) -> str:
    what = (f"{r['unticketedUnresolved']} unresolved without a ticket in {r['accountsUnticketed']} account(s)"
            if unticketed else f"{r['unresolved']} unresolved in {r['accountsUnresolved']} account(s)")
    held = " [held back]" if r["heldBack"] else ""
    return f"  {_days_text(r['daysLeft']):>12}  {r['service']}: {r['name']} - {what}{held}"


def _link(url: str, page: str, query: str = "") -> str:
    return f"{url.rstrip('/')}/#/{page}{('?' + query) if query else ''}" if url else ""


def _subject(text: str) -> str:
    # SNS email subjects must be ASCII, one line, at most 100 characters.
    text = text.encode("ascii", "replace").decode().replace("\n", " ")
    return text if len(text) <= _SUBJECT_MAX else text[:_SUBJECT_MAX - 3] + "..."


def build_digest(snap: Dict[str, Any], now: datetime, dashboard_url: str = "",
                 gaps: Optional[int] = None) -> Tuple[str, str, Dict[str, int]]:
    """(subject, plain text, counts) for the weekly digest."""
    rows = campaign_rows(snap, now)
    week_ago = now - timedelta(days=7)
    soon = sorted((r for r in rows if r["unresolved"] > 0 and r["daysLeft"] is not None
                   and r["daysLeft"] <= SOON_DAYS), key=lambda r: r["daysLeft"])
    within7 = sum(1 for r in soon if r["daysLeft"] < 7)
    pending = pending_types(snap)
    new = sorted((r for r in rows if (_parse_time(r["createdAt"]) or now - timedelta(days=99)) >= week_ago),
                 key=lambda r: r["createdAt"], reverse=True)
    archived_week = [r for r in snap["archived"].values()
                     if r["state"] != account_archive.RESTORED
                     and (_parse_time(r["archivedAt"]) or week_ago - timedelta(days=1)) >= week_ago]

    lines = [f"Compass weekly summary - {now.strftime('%d %b %Y')}"]
    if dashboard_url:
        lines.append(dashboard_url)
    lines += ["", "NEEDS ATTENTION", ""]
    if pending:
        held = sum(t["heldBack"] for t in pending)
        lines.append(f"* {len(pending)} alert type(s) waiting for approval ({held} held-back campaign(s)):")
        for t in pending[:_LIST_LIMIT]:
            lines.append(f"    {t['eventTypeCode']} - {t['heldBack']} held back")
        if len(pending) > _LIST_LIMIT:
            lines.append(f"    and {len(pending) - _LIST_LIMIT} more")
        if dashboard_url:
            lines.append(f"  Approve: {_link(dashboard_url, 'alert-approvals', 'show=pending')}")
        lines.append("")
    if soon:
        lines.append(f"* {len(soon)} campaign(s) with unresolved resources due within {SOON_DAYS} days"
                     f" ({within7} within 7 days):")
        lines += [_row_line(r) for r in soon[:_LIST_LIMIT]]
        if len(soon) > _LIST_LIMIT:
            lines.append(f"    and {len(soon) - _LIST_LIMIT} more")
        if dashboard_url:
            lines.append(f"  View: {_link(dashboard_url, 'dashboard', 'sort=deadline')}")
        lines.append("")
    if gaps:
        lines.append(f"* {gaps} resource(s) sent with no routing target (routing gaps).")
        if dashboard_url:
            lines.append(f"  View: {_link(dashboard_url, 'routing-health')}")
        lines.append("")
    if not (pending or soon or gaps):
        lines += ["Nothing needs attention.", ""]

    lines += ["THIS WEEK", ""]
    lines.append(f"* {len(new)} new campaign(s).")
    for r in new[:_LIST_LIMIT]:
        lines.append(f"    {r['service']}: {r['name']}{' [held back]' if r['heldBack'] else ''}")
    if len(new) > _LIST_LIMIT:
        lines.append(f"    and {len(new) - _LIST_LIMIT} more")
    lines.append(f"* {len(archived_week)} account(s) archived (left the organization).")
    open_unresolved = sum(r["unresolved"] for r in rows)
    lines += ["", f"Open campaigns: {len(rows)}, unresolved resources: {open_unresolved}.", "",
              "Sent by Compass. Change these emails in Configuration > Email notifications."]

    counts = {"pending": len(pending), "dueSoon": len(soon), "dueWithin7": within7,
              "newCampaigns": len(new), "archived": len(archived_week), "routingGaps": gaps or 0}
    attention = [f"{len(pending)} to approve" if pending else "", f"{len(soon)} due soon" if soon else ""]
    tail = ", ".join(a for a in attention if a) or "nothing needs attention"
    return _subject(f"Compass weekly summary: {tail}"), "\n".join(lines) + "\n", counts


def due_alerts(snap: Dict[str, Any], now: datetime, thresholds: Iterable[int]) -> List[Dict[str, Any]]:
    """Campaigns that crossed a threshold not yet alerted, with unticketed unresolved resources."""
    ths = sorted({int(t) for t in thresholds}, reverse=True)
    out = []
    for r in campaign_rows(snap, now):
        d = r["daysLeft"]
        if d is None or r["unticketedUnresolved"] <= 0:
            continue
        crossed = [t for t in ths if d <= t]
        new = [t for t in crossed if str(t) not in r["alerted"]]
        if new:
            out.append({**r, "thresholds": crossed})
    out.sort(key=lambda r: r["daysLeft"])
    return out


def build_deadline_alert(rows: List[Dict[str, Any]], now: datetime,
                         dashboard_url: str = "") -> Tuple[str, str]:
    overdue = sum(1 for r in rows if r["daysLeft"] < 0)
    lines = [f"Compass deadline alert - {now.strftime('%d %b %Y')}", "",
             f"{len(rows)} campaign(s) are close to their deadline (or past it) and still have "
             "unresolved resources with no ticket:", ""]
    lines += [_row_line(r, unticketed=True) for r in rows[:_ALERT_LIST_LIMIT]]
    if len(rows) > _ALERT_LIST_LIMIT:
        lines.append(f"    and {len(rows) - _ALERT_LIST_LIMIT} more")
    held = sum(1 for r in rows if r["heldBack"])
    if held:
        lines += ["", f"{held} of these are held back by the whitelist: approve their alert types"
                      " (Alert Approvals) and use Send now to ticket them."]
    if dashboard_url:
        lines += ["", f"View: {_link(dashboard_url, 'dashboard', 'sort=deadline')}"]
    lines += ["", "Each campaign is alerted once per threshold. Change these emails in "
                  "Configuration > Email notifications."]
    tail = f"{len(rows)} campaign(s) near deadline with nothing ticketed" + (f", {overdue} overdue" if overdue else "")
    return _subject(f"Compass deadline alert: {tail}"), "\n".join(lines) + "\n"


def mark_alerted(campaigns_table: Any, rows: List[Dict[str, Any]]) -> int:
    """Record the thresholds each campaign was alerted for. Returns how many were written."""
    n = 0
    for r in rows:
        try:
            campaigns_table.update_item(
                Key={"campaignId": r["campaignId"]},
                UpdateExpression="ADD deadlineAlerts :t",
                ExpressionAttributeValues={":t": {str(t) for t in r["thresholds"]}},
                ConditionExpression="attribute_exists(campaignId)",
            )
            n += 1
        except ClientError:
            logger.exception("Failed to record deadline alert for %s", r["campaignId"][:256])
    return n


def publish(sns_client: Any, topic_arn: str, subject: str, text: str) -> str:
    resp = sns_client.publish(TopicArn=topic_arn, Subject=subject, Message=text)
    return resp.get("MessageId", "")


def now_utc() -> datetime:
    return datetime.now(timezone.utc)
