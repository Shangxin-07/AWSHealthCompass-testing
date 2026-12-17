"""Audit trail: who changed what, and when.

Entries live in the ``compass-audit`` table: one partition (``pk = "AUDIT"``)
with ``sk = <ISO time>#<id>`` so a Query reads newest first. Admin actions
are a few per day, so one partition is plenty.

The API router records every successful write request (see
``lambdas/api/handler.py``), and the daily job records what it archives.
Only body fields on ``SAFE_FIELDS`` are kept, so credentials (ServiceNow
passwords, Jira tokens) are never stored. Recording never raises: a failed
audit write is logged and the request still succeeds.
"""
from __future__ import annotations

import logging
import uuid
from decimal import Decimal
from typing import Any, Dict, List, Optional, Tuple

from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)

PK = "AUDIT"
SEED_MARKER_PK = "AUDIT_SEEDED"
_MAX_TEXT = 200
_MAX_LIST = 25
_MAX_DETAILS = 30

# Body / response fields worth keeping. Anything else (credentials, URLs,
# free text) is dropped. Values are trimmed; nested objects keep only
# these keys too.
SAFE_FIELDS = frozenset({
    # accounts / archive
    "accountId", "accountIds", "all", "accountName", "name",
    # alert approvals / dispatch
    "eventTypeCode", "eventTypeCategory", "enabled", "mode", "actionability_filter",
    "actionabilityFilter", "ruleId", "action", "whitelist", "sendNow", "campaignIds",
    # routing
    "service", "tagValue", "tagKey", "strategy", "platform", "jiraProject", "jira_project",
    "jiraIssueType", "jira_issue_type", "assignmentGroupId", "assignmentGroupName",
    "snow_assignment_group_id", "snow_assignment_group_name", "recordType", "snow_record_type",
    "routingStrategy", "rows", "count", "fallback",
    # tickets
    "groupKeys", "groupBy", "dryRun",
    # notifications
    "kind", "email", "digestEnabled", "deadlineAlertsEnabled", "deadlineDays",
    # results
    "archived", "alreadyArchived", "restored", "notArchived", "failed", "created", "skipped", "approved", "revoked",
    "sent", "dispatched", "updated", "deleted", "imported", "ticketsCreated", "status",
})


def _trim(value: Any, depth: int = 0) -> Any:
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, (int, float, Decimal)):
        return value if isinstance(value, Decimal) else Decimal(str(value))
    if isinstance(value, str):
        return value[:_MAX_TEXT]
    if isinstance(value, (list, tuple, set)):
        items = [_trim(v, depth + 1) for v in list(value)[:_MAX_LIST] if depth < 2]
        if len(value) > _MAX_LIST:
            items.append(f"... and {len(value) - _MAX_LIST} more")
        return items
    if isinstance(value, dict) and depth < 2:
        return safe_fields(value, depth + 1)
    return None


def safe_fields(obj: Any, depth: int = 0) -> Dict[str, Any]:
    """The SAFE_FIELDS of a dict, trimmed. Everything else is dropped."""
    if not isinstance(obj, dict):
        return {}
    out: Dict[str, Any] = {}
    for k, v in obj.items():
        if k in SAFE_FIELDS and len(out) < _MAX_DETAILS:
            t = _trim(v, depth)
            if t is not None and t != {} and t != []:
                out[k] = t
    return out


def record(table: Any, *, actor: str, action: str, target: str = "", details: Optional[dict] = None,
           now: str, source: str = "dashboard") -> bool:
    """Write one entry. Returns False (and logs) on failure; never raises."""
    if table is None:
        return False
    item = {"pk": PK, "sk": f"{now}#{uuid.uuid4().hex[:12]}", "at": now,
            "actor": str(actor or "unknown")[:256], "action": str(action)[:_MAX_TEXT],
            "source": source}
    if target:
        item["target"] = str(target)[:_MAX_TEXT]
    if details:
        item["details"] = details
    try:
        table.put_item(Item=item)
        return True
    except (ClientError, TypeError, ValueError):
        logger.exception("Audit write failed for %s", action[:64])
        return False


def query(table: Any, *, limit: int = 50, cursor: Optional[str] = None,
          since: Optional[str] = None, until: Optional[str] = None) -> Tuple[List[dict], Optional[str]]:
    """Newest first. ``cursor`` is the sk to continue after."""
    from boto3.dynamodb.conditions import Key
    cond = Key("pk").eq(PK)
    if since and until:
        cond = cond & Key("sk").between(since, until + "￿")
    elif since:
        cond = cond & Key("sk").gte(since)
    elif until:
        cond = cond & Key("sk").lte(until + "￿")
    kw: Dict[str, Any] = {"KeyConditionExpression": cond, "ScanIndexForward": False, "Limit": limit}
    if cursor:
        kw["ExclusiveStartKey"] = {"pk": PK, "sk": cursor}
    r = table.query(**kw)
    nxt = r.get("LastEvaluatedKey", {}).get("sk")
    return r.get("Items", []), nxt


# ---------------------------------------------------------------- seeding

def _scan_prefix(config_table: Any, prefix: str) -> List[dict]:
    out, kw = [], {"FilterExpression": "begins_with(pk, :p)", "ExpressionAttributeValues": {":p": prefix}}
    while True:
        r = config_table.scan(**kw)
        out += r.get("Items", [])
        if "LastEvaluatedKey" not in r:
            return out
        kw["ExclusiveStartKey"] = r["LastEvaluatedKey"]


def history_from_config(config_table: Any) -> List[dict]:
    """Entries rebuilt from what config items already record (who / when)."""
    out: List[dict] = []

    def add(at, actor, action, target="", details=None):
        if isinstance(at, str) and at:
            out.append({"at": at, "actor": actor or "unknown", "action": action, "target": target,
                        "details": details or {}})

    for it in _scan_prefix(config_table, "DISPATCH_RULE#"):
        code = it.get("event_type_pattern") or it["pk"].split("#", 1)[1]
        add(it.get("approved_at") or it.get("created_at"), it.get("approved_by") or it.get("created_by"),
            "Approved alert type", code)
        if it.get("revoked_at"):
            add(it["revoked_at"], it.get("revoked_by"), "Revoked alert type", code)
    for it in _scan_prefix(config_table, "ACCOUNT_ARCHIVE#"):
        acct = it.get("account_id") or it["pk"].split("#", 1)[1]
        add(it.get("archived_at"), it.get("archived_by"), "Archived account", acct,
            {"reason": it.get("reason", "")} if it.get("reason") else None)
        if it.get("restored_at"):
            add(it["restored_at"], it.get("restored_by"), "Restored account", acct)
    for pk, action in (("HEALTH_API_SETTINGS", "Changed Health API connection"),
                       ("NOTIFICATION_SETTINGS", "Changed email notification settings"),
                       ("DISPATCH_PRESET", "Changed alert approval mode")):
        it = config_table.get_item(Key={"pk": pk}).get("Item")
        if it:
            add(it.get("updated_at"), it.get("updated_by"), action)
    return out


def seed_once(audit_table: Any, config_table: Any, now: str) -> int:
    """Copy history_from_config into the trail the first time it's read."""
    if audit_table is None:
        return 0
    try:
        config_table.put_item(Item={"pk": SEED_MARKER_PK, "seeded_at": now},
                              ConditionExpression="attribute_not_exists(pk)")
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return 0
        raise
    # Only what happened before the trail's first entry: anything later was
    # recorded as it happened (e.g. an approval made before the page was opened).
    first = audit_table.query(KeyConditionExpression="pk = :p", ExpressionAttributeValues={":p": PK},
                              ScanIndexForward=True, Limit=1).get("Items", [])
    cutoff = first[0]["at"] if first else None
    n = 0
    for e in history_from_config(config_table):
        if cutoff and e["at"] >= cutoff:
            continue
        n += record(audit_table, actor=e["actor"], action=e["action"], target=e["target"],
                    details={**e["details"], "fromHistory": True}, now=e["at"], source="history")
    logger.info("Audit trail seeded with %d entries from config history", n)
    return n
