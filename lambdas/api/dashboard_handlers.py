"""Dashboard API handlers.

Implements 10 endpoints: campaigns, config, routing, dispatch, and operations.
Self-contained — no imports from handler.py to avoid circular dependency.
"""
from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timezone
from urllib.parse import unquote

import boto3
from botocore.exceptions import ClientError

from resolve_core import account_archive, campaign_stats, test_accounts

try:
    from resolve_core.grouping import group_resources
except ImportError:
    from lambdas.shared.python.resolve_core.grouping import group_resources

# shared platform-resolution seam (single source of truth).
try:
    from resolve_core.config_schema import operative_platform, resolve_platforms
except ImportError:
    from lambdas.shared.python.resolve_core.config_schema import (
        operative_platform,
        resolve_platforms,
    )

# this module
# reads/writes TWO independent status-like attributes on the SAME
# CampaignsTable item — `status` (the campaign state machine, owned by
# resolve_core.campaign / Processor / Reconciliation) and `campaignStatus`
# (the ticketing lock, owned exclusively by handle_create_tickets
# below). They are NOT the same concept and must never be conflated. See
# resolve_core.constants.CAMPAIGN_STATE_FIELD / TICKETING_LOCK_FIELD for the
# full writeup. Do not rename or merge either attribute — see tracker.
try:
    from resolve_core.constants import CAMPAIGN_STATE_FIELD, TICKETING_LOCK_FIELD
except ImportError:
    from lambdas.shared.python.resolve_core.constants import (
        CAMPAIGN_STATE_FIELD,
        TICKETING_LOCK_FIELD,
    )

logger = logging.getLogger(__name__)

# Environment variables
CONFIG_TABLE = os.environ.get("CONFIG_TABLE", "compass-config")
CAMPAIGNS_TABLE = os.environ.get("CAMPAIGNS_TABLE", "compass-campaigns")
RESOURCES_TABLE = os.environ.get("RESOURCES_TABLE", "compass-resources")
STATS_TABLE = os.environ.get("STATS_TABLE", "")

# Campaign detail embeds at most this many resources; the full list is paged
# via GET /api/campaigns/{id}/resources.
_DETAIL_RESOURCE_LIMIT = 100
JIRA_SECRET_ARN = os.environ.get("JIRA_SECRET_ARN", "")
RECONCILIATION_FUNCTION_NAME = os.environ.get("RECONCILIATION_FUNCTION_NAME", "")
SYNC_FUNCTION_NAME = os.environ.get("SYNC_FUNCTION_NAME", "")
JIRA_FUNCTION_NAME = os.environ.get("JIRA_FUNCTION_NAME", "")
CORS_ORIGIN = os.environ.get("CORS_ALLOW_ORIGIN", "*")

CORS_HEADERS = {
    "Access-Control-Allow-Origin": CORS_ORIGIN,
    "Access-Control-Allow-Headers": "Content-Type, x-api-key, Authorization",
    "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
}

# AWS SDK clients
_dynamodb = boto3.resource("dynamodb")
_lambda_client = boto3.client("lambda")
_orgs_client = boto3.client("organizations")
_secrets_client = boto3.client("secretsmanager")


# ===================================================================
# Response helpers (local copies to avoid circular import)
# ===================================================================

def _success(status_code: int, body) -> dict:
    return {
        "statusCode": status_code,
        "headers": {**CORS_HEADERS, "Content-Type": "application/json"},
        "body": json.dumps(body, default=str) if body is not None else "null",
    }


def _error(status_code: int, code: str, message: str, reason: str | None = None) -> dict:
    body = {"error": {"code": code, "message": message}}
    if reason:
        body["error"]["reason"] = reason
    return {
        "statusCode": status_code,
        "headers": {**CORS_HEADERS, "Content-Type": "application/json"},
        "body": json.dumps(body),
    }


def _parse_body(event: dict) -> dict | None:
    raw = event.get("body")
    if not raw:
        return None
    try:
        parsed = json.loads(raw)
        return parsed if isinstance(parsed, dict) else None
    except (json.JSONDecodeError, TypeError):
        return None


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# Stale lock threshold — a ticketing lock older than this is considered abandoned.
# API Gateway Lambda max execution is 29 seconds; 600s gives ~20x safety margin.
TICKETING_LOCK_TTL_SECONDS = 600  # 10 minutes


def _is_lock_stale(locked_at: str | None) -> bool:
    """Return True if the lock timestamp is absent or older than TICKETING_LOCK_TTL_SECONDS.

    Missing timestamp indicates a pre-fix stuck campaign (backward compat) — treat as stale.
    """
    if not locked_at:
        return True
    try:
        lock_time = datetime.fromisoformat(locked_at.replace("Z", "+00:00"))
        age = (datetime.now(timezone.utc) - lock_time).total_seconds()
        return age > TICKETING_LOCK_TTL_SECONDS
    except (ValueError, TypeError):
        return True  # Unparseable timestamp — treat as stale


def _lock_age_seconds(locked_at: str | None) -> float:
    """Return lock age in seconds, or -1 if unparseable/missing."""
    if not locked_at:
        return -1
    try:
        lock_time = datetime.fromisoformat(locked_at.replace("Z", "+00:00"))
        return (datetime.now(timezone.utc) - lock_time).total_seconds()
    except (ValueError, TypeError):
        return -1


def _config_table():
    return _dynamodb.Table(CONFIG_TABLE)


# Archived (departed) accounts — read on most requests, so cached briefly
# per warm Lambda. Archive/restore through this Lambda clears the cache.
_ARCHIVE_TTL_S = 30
_archive_cache: dict = {"at": 0.0, "ids": frozenset()}


def _archived_ids() -> frozenset:
    import time
    now = time.monotonic()
    if _archive_cache["at"] and now - _archive_cache["at"] < _ARCHIVE_TTL_S:
        return _archive_cache["ids"]
    try:
        ids = frozenset(account_archive.load_archived(_config_table()))
    except Exception:  # never let the archive break a page
        logger.exception("Failed to read archived accounts; none hidden")
        return frozenset()
    _archive_cache.update(at=now, ids=ids)
    return ids


def _clear_archive_cache() -> None:
    _archive_cache.update(at=0.0, ids=frozenset())


# ===================================================================
# Campaign Response Transformers
# ===================================================================

def _format_campaign(item: dict) -> dict:
    """Transform DynamoDB campaign item to dashboard Campaign schema."""
    total = int(item.get("totalResourceCount", 0) or 0)
    resolved = int(item.get("resolvedCount", 0) or 0)
    service = item.get("service", "")
    event_type = item.get("eventTypeCode", "")
    deprecated_version = item.get("deprecatedVersion", "")

    title = f"{service} {deprecated_version}" if deprecated_version else f"{service} {event_type}"

    return {
        "campaignId": item.get("campaignId", ""),
        "eventArn": item.get("eventArn", ""),
        "title": title.strip(),
        "service": service,
        "deprecatedVersion": deprecated_version,
        "eventTypeCode": event_type,
        "eventTypeCategory": item.get("eventTypeCategory", ""),
        "description": item.get("description", ""),
        "deadline": item.get("startTime", ""),
        "actionability": item.get("actionability", ""),
        # `status` — CAMPAIGN STATE MACHINE (ACTIVE/COMPLETED/PARTIAL/FILTERED).
        # See resolve_core.constants.CAMPAIGN_STATE_FIELD. Do NOT confuse with `campaignStatus` below.
        "status": (item.get(CAMPAIGN_STATE_FIELD, "active") or "active").lower(),
        "hasResources": item.get("campaignType") == "resource-level",
        "totalResources": total,
        "resolvedResources": resolved,
        # Legacy names: these hold ticket counts (distinct tickets), not resources.
        "ticketedResources": int(item.get("ticketsCreated", 0) or 0),
        "ticketsClosedResources": int(item.get("ticketsClosed", 0) or 0),
        "ticketsCreated": int(item.get("ticketsCreated", 0) or 0),
        "ticketsClosed": int(item.get("ticketsClosed", 0) or 0),
        "affectedAccount": item.get("affectedAccount", ""),
        "createdAt": item.get("createdAt", ""),
        # `campaignStatus` — TICKETING LOCK state
        # (TICKETING_IN_PROGRESS/TICKETED/TICKETING_FAILED), unrelated to the
        # `status` field above. Deliberately surfaced under a different API
        # response key ("ticketingStatus", not "status") so this same naming
        # collision doesn't leak into the dashboard contract. See
        # resolve_core.constants.TICKETING_LOCK_FIELD — accepted as tech debt, do not rename.
        "ticketingStatus": item.get(TICKETING_LOCK_FIELD),
        # Held back by the whitelist (dispatch rules) — same rule as Ticket
        # Delivery's coverage_handlers._held_back_campaigns.
        "heldBack": item.get("dispatched") is False or item.get(CAMPAIGN_STATE_FIELD) == "FILTERED",
    }


# platform resolution moved to the shared seam
# (resolve_core.config_schema.resolve_platforms / operative_platform).
# The former local _get_active_platform reader was retired; call-sites now
# call operative_platform(resolve_platforms(_config_table())) directly.


def _format_resource(item: dict, platform: str | None = None) -> dict:
    """Transform DynamoDB resource item to dashboard Resource schema."""
    ticket_id = item.get("ticketId") or item.get("jiraTicketKey") or ""
    ticket_status = item.get("ticketStatus", "none")
    ticket_status_name = item.get("jiraStatusName") or ""

    result = {
        "resourceArn": item.get("entityValue", item.get("resourceArn", "")),
        "accountId": item.get("accountId", ""),
        "region": item.get("region", ""),
        "healthStatus": item.get("status", item.get("healthStatus", "PENDING")),
        # Platform-agnostic fields
        "ticketId": ticket_id,
        "ticketStatus": ticket_status,
        "ticketPlatform": item.get("ticketPlatform") or platform or "jira",
        "ticketUrl": item.get("ticketUrl", ""),
        # Deprecated aliases (backward compat)
        "jiraTicketKey": ticket_id,
        "jiraStatusName": ticket_status_name,
        "tags": item.get("tags", {}),
        "lastUpdated": item.get("lastUpdatedTime", ""),
    }

    # Include per-platform tickets map if present
    tickets_map = item.get("tickets")
    if isinstance(tickets_map, dict) and tickets_map:
        result["tickets"] = tickets_map

    return result


# ===================================================================
# Campaign Handlers
# ===================================================================

def handle_campaigns_list(event, context):
    """GET /api/campaigns — list all campaigns sorted by createdAt desc."""
    try:
        table = _dynamodb.Table(CAMPAIGNS_TABLE)
        resp = table.scan()
        items = list(resp.get("Items", []))
        while "LastEvaluatedKey" in resp:
            resp = table.scan(ExclusiveStartKey=resp["LastEvaluatedKey"])
            items.extend(resp.get("Items", []))
    except ClientError:
        logger.exception("Failed to scan CampaignsTable")
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to read campaigns.")

    campaigns = [_format_campaign(item) for item in items]
    _add_campaign_accounts(campaigns)
    campaigns.sort(key=lambda c: c.get("createdAt", ""), reverse=True)
    return _success(200, campaigns)


def _campaign_accounts() -> dict:
    """campaignId -> sorted account IDs with resources, from the per-account stats.

    One projected scan of the (small) stats table. {} when there's no stats
    table or the scan fails: callers fall back to affectedAccount.
    """
    table = _stats_table()
    if table is None:
        return {}
    out: dict = {}
    kw = {"ProjectionExpression": "campaignId, accountId, #t", "ExpressionAttributeNames": {"#t": "total"}}
    try:
        while True:
            resp = table.scan(**kw)
            for it in resp.get("Items", []):
                acct = it.get("accountId", "")
                if acct and acct != "unknown" and int(it.get("total", 0) or 0) > 0:
                    out.setdefault(it.get("campaignId", ""), set()).add(acct)
            if "LastEvaluatedKey" not in resp:
                break
            kw["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
    except ClientError:
        logger.exception("Failed to scan campaign stats for account lists")
        return {}
    return {cid: sorted(a) for cid, a in out.items()}


def _add_campaign_accounts(campaigns: list) -> None:
    """Add accounts (IDs) and accountNames ({id: name}) to each campaign.

    Archived accounts move to archivedAccounts; a campaign whose accounts
    are all archived is marked archived (hidden by default in the UI).
    """
    by_campaign = _campaign_accounts()
    archived = _archived_ids()
    for c in campaigns:
        accts = by_campaign.get(c["campaignId"])
        if not accts:   # legacy / never-counted campaign
            accts = [c["affectedAccount"]] if re.fullmatch(r"\d{12}", c.get("affectedAccount") or "") else []
        c["accounts"] = [a for a in accts if a not in archived]
        c["archivedAccounts"] = [a for a in accts if a in archived]
        c["archived"] = bool(accts) and not c["accounts"]
    names = _get_account_names(sorted({a for c in campaigns for a in c["accounts"]}))
    for c in campaigns:
        c["accountNames"] = {a: names[a] for a in c["accounts"] if a in names}


def _with_account_names(resources: list) -> list:
    """Add accountName (from account mappings) to formatted resources."""
    names = _get_account_names(sorted({r.get("accountId") for r in resources if r.get("accountId")}))
    for r in resources:
        r["accountName"] = names.get(r.get("accountId", ""), "")
    return resources


def _stats_table():
    return _dynamodb.Table(STATS_TABLE) if STATS_TABLE else None


def _campaign_stats_items(campaign: dict, include_archived: bool = False) -> list:
    """Per-account stats for a campaign, recounting once if never tracked.

    Archived accounts are left out unless include_archived.
    """
    table = _stats_table()
    if table is None:
        return []
    try:
        items = campaign_stats.ensure_stats(
            _dynamodb.Table(RESOURCES_TABLE), table,
            _dynamodb.Table(CAMPAIGNS_TABLE), campaign, _now_iso(),
        )
        if include_archived:
            return items
        archived = _archived_ids()
        return [it for it in items if it.get("accountId") not in archived]
    except ClientError:
        logger.exception("Failed to read campaign stats for %s",
                         campaign.get("campaignId", "")[:256])
        return []


def handle_campaign_detail(event, context):
    """GET /api/campaigns/{id} — campaign detail with resources and breakdown."""
    campaign_id = unquote((event.get("pathParameters") or {}).get("id", ""))
    if not campaign_id:
        return _error(400, "INVALID_PARAM", "Campaign ID is required.")

    # Get campaign
    try:
        campaigns_table = _dynamodb.Table(CAMPAIGNS_TABLE)
        resp = campaigns_table.get_item(Key={"campaignId": campaign_id})
    except ClientError:
        logger.exception("Failed to get campaign %s", campaign_id)
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to read campaign.")

    campaign = resp.get("Item")
    if not campaign:
        return _error(404, "NOT_FOUND", f"Campaign '{campaign_id}' not found.")

    # First page of resources only; the full list is paged via /resources.
    try:
        from boto3.dynamodb.conditions import Key
        resources_table = _dynamodb.Table(RESOURCES_TABLE)
        res_resp = resources_table.query(
            KeyConditionExpression=Key("campaignId").eq(campaign_id),
            Limit=_DETAIL_RESOURCE_LIMIT,
        )
        resources = res_resp.get("Items", [])
        truncated = "LastEvaluatedKey" in res_resp
    except ClientError:
        logger.exception("Failed to query resources for %s", campaign_id)
        resources, truncated = [], False

    # Per-account breakdown from compass-campaign-stats (no full scan).
    stats = _campaign_stats_items(campaign, include_archived=True)
    archived = _archived_ids()
    archived_accounts = sorted({it.get("accountId") for it in stats if it.get("accountId") in archived})
    stats = [it for it in stats if it.get("accountId") not in archived]
    resources = [r for r in resources if r.get("accountId") not in archived]
    breakdown = {}
    ticketable_accounts = 0
    for it in stats:
        acct = campaign_stats.summarize_account(it)
        # Display semantics: anything not resolved is pending (incl. account-level rows).
        breakdown[acct["accountId"]] = {
            "total": acct["total"], "pending": acct["total"] - acct["resolved"],
            "resolved": acct["resolved"],
        }
        if acct["unticketedUnresolved"] > 0:
            ticketable_accounts += 1

    platform = operative_platform(resolve_platforms(_config_table()))
    result = _format_campaign(campaign)
    result["resources"] = _with_account_names([_format_resource(r, platform) for r in resources])
    result["resourcesTruncated"] = truncated
    result["groupBreakdown"] = breakdown
    # Accounts with unticketed, unresolved resources. Ticket statuses are
    # refreshed by the hourly Sync, so this can briefly overstate.
    result["ticketableAccounts"] = ticketable_accounts
    result["archivedAccounts"] = archived_accounts
    return _success(200, result)


# ===================================================================
# Campaign Grouping
# ===================================================================

_VALID_GROUP_STRATEGIES = ("per-account", "per-tag-value", "single")
_TAG_KEY_PATTERN = re.compile(r"^[a-zA-Z0-9_-]{1,128}$")


def _resolve_group_routing_target(group: dict, config_table) -> str:
    """Resolve JIRA project for a group using first account in the group."""
    account_ids = list(group.get("account_ids") or [])
    if not account_ids:
        return "UNKNOWN"
    first_account = account_ids[0]
    try:
        item = config_table.get_item(Key={"pk": f"ROUTING#{first_account}"}).get("Item")
        if item:
            return item.get("jira_project", "UNKNOWN")
    except ClientError:
        pass
    try:
        default = config_table.get_item(Key={"pk": "ROUTING_DEFAULT"}).get("Item")
        return (default or {}).get("jira_project", "UNKNOWN")
    except ClientError:
        return "UNKNOWN"


_ALL_ARCHIVED_MESSAGE = ("Every account in this campaign with unticketed resources has left the "
                         "organization and is archived. Restore an account in Configuration to ticket it.")


def handle_group_preview(event, context):
    """GET /api/campaigns/{id}/group-preview — preview ticket grouping."""
    campaign_id = unquote((event.get("pathParameters") or {}).get("id", ""))
    if not campaign_id:
        return _error(400, "INVALID_PARAM", "Campaign ID is required.")

    params = event.get("queryStringParameters") or {}
    strategy = params.get("strategy", "")
    tag_key = params.get("tagKey")

    # Validate strategy
    if strategy not in _VALID_GROUP_STRATEGIES:
        return _error(400, "INVALID_PARAM",
                      f"strategy must be one of: {', '.join(_VALID_GROUP_STRATEGIES)}")

    # Validate tagKey requirement and format
    if strategy == "per-tag-value":
        if not tag_key:
            return _error(400, "INVALID_PARAM", "tagKey is required for per-tag-value strategy.")
        if not _TAG_KEY_PATTERN.match(tag_key):
            return _error(400, "INVALID_PARAM",
                          "tagKey must be alphanumeric, hyphens, or underscores (max 128 chars).")

    # Query resources for campaign
    try:
        from boto3.dynamodb.conditions import Key
        resources_table = _dynamodb.Table(RESOURCES_TABLE)
        resources = []
        query_kwargs = {"KeyConditionExpression": Key("campaignId").eq(campaign_id)}
        while True:
            resp = resources_table.query(**query_kwargs)
            resources.extend(resp.get("Items", []))
            last_key = resp.get("LastEvaluatedKey")
            if not last_key:
                break
            query_kwargs["ExclusiveStartKey"] = last_key
    except ClientError:
        logger.exception("Failed to query resources for %s", campaign_id)
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to read resources.")

    if not resources:
        return _error(404, "NOT_FOUND", f"Campaign '{campaign_id}' has no resources.")
    # Archived accounts are never ticketed, so they're not in the preview.
    archived = _archived_ids()
    resources = [r for r in resources if r.get("accountId") not in archived]
    if not resources:
        return _error(400, "ALL_ARCHIVED", _ALL_ARCHIVED_MESSAGE)

    # Group resources
    try:
        groups = group_resources(resources, strategy, tag_key)
    except ValueError as e:
        return _error(400, "GROUPING_ERROR", str(e))

    # Check if tag-based grouping produced only 'untagged' results
    if strategy == "per-tag-value" and len(groups) == 1 and groups[0]["label"] == "untagged":
        return _error(400, "TAG_KEY_NOT_FOUND",
                      f"Tag key '{tag_key}' has no values on any resources in this campaign")

    # Resolve routing targets
    config = _config_table()
    preview_groups = []
    total_resources = 0
    for g in groups:
        resource_count = len(g["resources"])
        total_resources += resource_count
        preview_groups.append({
            "label": g["label"],
            "routingTarget": _resolve_group_routing_target(g, config),
            "resourceCount": resource_count,
            "accountIds": sorted(g["account_ids"]),
        })

    return _success(200, {
        "groups": preview_groups,
        "totalGroups": len(preview_groups),
        "totalResources": total_resources,
    })


def handle_create_tickets(event, context):
    """POST /api/campaigns/{id}/create-tickets — publish to SNS Integration Topic.

    BUG-S23-017: Replaced direct JIRA Lambda invoke with SNS publish.
    Integration Lambdas (JIRA, ServiceNow) subscribe to the topic and
    handle ticket creation independently via their SQS queues.
    """
    campaign_id = unquote((event.get("pathParameters") or {}).get("id", ""))
    if not campaign_id:
        return _error(400, "INVALID_PARAM", "Campaign ID is required.")

    integration_topic_arn = os.environ.get("INTEGRATION_TOPIC_ARN", "")
    payload_bucket = os.environ.get("PAYLOAD_BUCKET", "")
    if not integration_topic_arn:
        return _error(500, "SYS_CONFIG_ERROR", "Integration topic not configured.")

    # Validate campaign exists
    try:
        campaigns_table = _dynamodb.Table(CAMPAIGNS_TABLE)
        resp = campaigns_table.get_item(Key={"campaignId": campaign_id})
    except ClientError:
        logger.exception("Failed to get campaign %s", campaign_id)
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to read campaign.")

    campaign = resp.get("Item")
    if not campaign:
        return _error(404, "NOT_FOUND", f"Campaign '{campaign_id}' not found.")

    # Idempotency guard: reject if ticketing is actively in progress (non-stale lock)

    # this checks `campaignStatus`
    # (TICKETING_LOCK_FIELD) — the ticketing lock — NOT `status`
    # (CAMPAIGN_STATE_FIELD), the campaign state machine written by
    # resolve_core.campaign / Processor / Reconciliation. The two are
    # unrelated despite the similar names; see resolve_core/constants.py.
    is_stale_override = False
    if campaign.get(TICKETING_LOCK_FIELD) == "TICKETING_IN_PROGRESS":
        locked_at = campaign.get("ticketingLockedAt")
        if _is_lock_stale(locked_at):
            # Stale lock detected — log and allow override via compare-and-swap
            logger.info(json.dumps({
                "event": "stale_lock_override",
                "campaignId": campaign_id,
                "originalLockedAt": locked_at or "missing",
                "staleLockAge": _lock_age_seconds(locked_at),
            }))
            is_stale_override = True
        else:
            return _error(
                409, "CONFLICT",
                "Ticket creation is currently in progress for this campaign. Please wait.",
                reason="TICKETING_IN_PROGRESS",
            )

    # Validate at least one ITSM platform is configured
    config = _config_table()
    try:
        integ_item = config.get_item(Key={"pk": "INTEGRATIONS_ENABLED"}).get("Item")
    except ClientError:
        integ_item = None
    enabled_platforms = (integ_item.get("platforms") if integ_item else None) or ["jira"]

    # Validate routing exists
    try:
        routing_default = config.get_item(Key={"pk": "ROUTING_DEFAULT"}).get("Item")
    except ClientError:
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to read routing config.")

    if not routing_default:
        return _error(400, "ROUTING_NOT_CONFIGURED", "Default routing not configured.")

    # Get resources
    try:
        from boto3.dynamodb.conditions import Key as DDBKey
        resources_table = _dynamodb.Table(RESOURCES_TABLE)
        resources = []
        query_kwargs = {"KeyConditionExpression": DDBKey("campaignId").eq(campaign_id)}
        while True:
            res_resp = resources_table.query(**query_kwargs)
            resources.extend(res_resp.get("Items", []))
            last_key = res_resp.get("LastEvaluatedKey")
            if not last_key:
                break
            query_kwargs["ExclusiveStartKey"] = last_key
    except ClientError:
        logger.exception("Failed to query resources for %s", campaign_id)
        resources = []

    # Parse grouping from request body (optional)
    body = _parse_body(event) or {}
    grouping = body.get("grouping") or {"strategy": "per-account"}
    strategy = grouping.get("strategy", "per-account")
    tag_key = grouping.get("tagKey")

    if strategy not in _VALID_GROUP_STRATEGIES:
        return _error(400, "INVALID_PARAM",
                      f"grouping.strategy must be one of: {', '.join(_VALID_GROUP_STRATEGIES)}")

    if strategy == "per-tag-value":
        if not tag_key:
            return _error(400, "INVALID_PARAM", "grouping.tagKey is required for per-tag-value strategy.")
        if not _TAG_KEY_PATTERN.match(tag_key):
            return _error(400, "INVALID_PARAM",
                          "grouping.tagKey must be alphanumeric, hyphens, or underscores (max 128 chars).")

    # Group resources
    try:
        groups = group_resources(resources, strategy, tag_key)
    except ValueError as e:
        return _error(400, "GROUPING_ERROR", str(e))

    # Archived accounts are never ticketed. If they're all that's left to
    # ticket, say so rather than reporting "all ticketed" with nothing sent.
    archived = _archived_ids()
    unticketed_all = [r for r in resources if not r.get("ticketId") or r.get("ticketId") == "none"]
    if unticketed_all and all(r.get("accountId") in archived for r in unticketed_all):
        return _error(400, "ALL_ARCHIVED", _ALL_ARCHIVED_MESSAGE)

    # Acquire ticketing lock — branched ConditionExpression:
    #   Normal path: reject if another request holds an active lock
    #   Stale override path: compare-and-swap confirms stale value unchanged

    # the attribute name here
    # is `campaignStatus` (TICKETING_LOCK_FIELD), NOT `status`
    # (CAMPAIGN_STATE_FIELD, the campaign state machine field owned by
    # resolve_core.campaign). They coexist on the same CampaignsTable item
    # but track unrelated concerns. Do not rename either — see
    # resolve_core/constants.py for the full explanation. The f-strings below
    # produce byte-identical expression text to the literal "campaignStatus"
    # used previously; only the source-of-truth moved to a named
    # constant.
    lock_time = _now_iso()
    try:
        if is_stale_override:
            # Compare-and-swap: confirm the value is still TICKETING_IN_PROGRESS
            # (hasn't been freshly re-acquired by another concurrent request)
            condition = f"{TICKETING_LOCK_FIELD} = :expected"
            expr_values = {
                ":expected": "TICKETING_IN_PROGRESS",
                ":s": "TICKETING_IN_PROGRESS",
                ":lt": lock_time,
                ":ua": lock_time,
            }
        else:
            # Normal acquisition: reject if already locked
            condition = f"attribute_not_exists({TICKETING_LOCK_FIELD}) OR {TICKETING_LOCK_FIELD} <> :s"
            expr_values = {
                ":s": "TICKETING_IN_PROGRESS",
                ":lt": lock_time,
                ":ua": lock_time,
            }

        campaigns_table.update_item(
            Key={"campaignId": campaign_id},
            UpdateExpression=f"SET {TICKETING_LOCK_FIELD} = :s, ticketingLockedAt = :lt, updatedAt = :ua",
            ConditionExpression=condition,
            ExpressionAttributeValues=expr_values,
        )
        logger.info(json.dumps({
            "event": "ticketing_lock_acquired",
            "campaignId": campaign_id,
            "lockedAt": lock_time,
            "staleOverride": is_stale_override,
        }))
    except ClientError as e:
        if e.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
            return _error(
                409, "CONFLICT",
                "Ticket creation is currently in progress for this campaign. Please wait.",
                reason="TICKETING_IN_PROGRESS",
            )
        logger.exception("Failed to set ticketing lock on campaign %s", campaign_id)
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to lock campaign for ticketing.")

    # === BEGIN LOCK-PROTECTED SECTION ===
    # Default to failed; set to TICKETED on success path
    terminal_status = "TICKETING_FAILED"
    published_groups = []
    errors = []

    try:
        # Build routing config cache for account lookups
        routing_cache = _build_routing_cache(config, groups)

        # Publish one SNS message per group
        from resolve_core.routing import resolve_account_routing
        from resolve_core.payload import publish_or_offload

        sns_client = boto3.client("sns")
        s3_client = boto3.client("s3")
        now = _now_iso()

        for g in groups:
            # Idempotency: filter out resources that already have a ticket
            # Archived accounts (left the organization) are never ticketed.
            unticketed = [r for r in g["resources"]
                          if (not r.get("ticketId") or r.get("ticketId") == "none")
                          and r.get("accountId") not in archived]
            if not unticketed:
                reason = "all_ticketed"
                if any((not r.get("ticketId") or r.get("ticketId") == "none") for r in g["resources"]):
                    reason = "archived"   # what's left belongs to archived accounts
                published_groups.append({"label": g["label"], "skipped": True, "reason": reason})
                continue

            # Resolve routing for this group's first account
            account_ids = sorted(a for a in (g.get("account_ids") or set()) if a not in archived)
            first_account = account_ids[0] if account_ids else campaign.get("affectedAccount", "")
            routing_result = resolve_account_routing(first_account, routing_cache)

            if routing_result.get("resolvedBy") == "error":
                errors.append({"group": g["label"], "error": "No routing configured"})
                continue

            # Build standardized event payload (v2.1 schema)
            std_event = {
                "timestamp": now,
                "source": "compass",
                "version": "2.1",
                "event": {
                    "eventArn": campaign.get("eventArn", ""),
                    "eventTypeCode": campaign.get("eventTypeCode", ""),
                    "eventTypeCategory": campaign.get("eventTypeCategory", ""),
                    "service": campaign.get("service", ""),
                    "region": campaign.get("region", ""),
                    "affectedAccount": first_account,
                    "startTime": campaign.get("startTime", ""),
                    "endTime": campaign.get("endTime", ""),
                    "description": campaign.get("latestDescription", ""),
                    "statusCode": campaign.get("statusCode", "open"),
                    "actionability": campaign.get("actionability", "ACTION_REQUIRED"),
                    "actionabilityInferred": False,
                    "campaignId": campaign_id,
                    "campaignType": campaign.get("campaignType", "resource-level"),
                    "action": "CREATE",
                },
                "resources": [
                    {
                        "arn": r.get("resourceArn", r.get("entityValue", "")),
                        "entityValue": r.get("entityValue", ""),
                        "trackingKey": r.get("trackingKey", ""),
                        "accountId": r.get("accountId", ""),
                        # Rows store healthStatus; "status" is a legacy field name.
                        "status": r.get("healthStatus") or r.get("status", "PENDING"),
                        "lastUpdatedTime": r.get("lastUpdatedTime", ""),
                        "resourceTags": r.get("resourceTags", {}),
                    }
                    for r in unticketed
                ],
                "accountTags": campaign.get("accountTags", {}),
                "routing": routing_result,
                "dispatch": {"dispatched": True, "mode": "dashboard", "matchedRule": None},
                "metadata": {
                    "originalEventId": campaign.get("eventArn", ""),
                    "originalEventTime": campaign.get("startTime", ""),
                    "processingTime": now,
                    "schemaVersion": "2.1",
                },
            }

            # SNS message attributes for integration filtering
            has_jira = bool(routing_result.get("platforms", {}).get("jira"))
            has_snow = bool(routing_result.get("platforms", {}).get("servicenow"))
            message_attributes = {
                "service": {"DataType": "String", "StringValue": campaign.get("service", "UNKNOWN") or "UNKNOWN"},
                "eventTypeCategory": {"DataType": "String", "StringValue": campaign.get("eventTypeCategory", "scheduledChange") or "scheduledChange"},
                "actionability": {"DataType": "String", "StringValue": campaign.get("actionability", "ACTION_REQUIRED") or "ACTION_REQUIRED"},
                "hasResources": {"DataType": "String", "StringValue": str(bool(unticketed)).lower()},
                "action": {"DataType": "String", "StringValue": "CREATE"},
                "hasJiraRouting": {"DataType": "String", "StringValue": str(has_jira).lower()},
                "hasServicenowRouting": {"DataType": "String", "StringValue": str(has_snow).lower()},
            }

            try:
                publish_or_offload(
                    sns_client=sns_client,
                    s3_client=s3_client,
                    topic_arn=integration_topic_arn,
                    bucket=payload_bucket,
                    event_dict=std_event,
                    message_attributes=message_attributes,
                )
                published_groups.append({"label": g["label"], "resourceCount": len(unticketed)})
            except (ClientError, Exception) as e:
                logger.exception("Failed to publish SNS for group %s", g["label"])
                errors.append({"group": g["label"], "error": str(type(e).__name__)})

        # Determine terminal status based on results:
        # Any published group (even partial) = TICKETED; all-skipped also = TICKETED
        if published_groups:
            terminal_status = "TICKETED"
        elif not errors:
            # No publishes but also no errors — all groups were skipped (already ticketed)
            terminal_status = "TICKETED"
        else:
            # Zero groups published and at least one error
            terminal_status = "TICKETING_FAILED"

        # Update each resource's ticketGroupKey
        try:
            for g in groups:
                for r in g["resources"]:
                    if r.get("accountId") in archived:
                        continue
                    tracking_key = r.get("trackingKey") or r.get("resourceArn") or r.get("entityValue", "")
                    if tracking_key:
                        resources_table.update_item(
                            Key={"campaignId": campaign_id, "trackingKey": tracking_key},
                            UpdateExpression="SET ticketGroupKey = :gk",
                            ExpressionAttributeValues={":gk": g["label"]},
                        )
        except ClientError:
            logger.exception("Failed to update resource ticketGroupKey fields")

    except Exception:
        logger.exception("Unhandled error during ticketing for campaign %s", campaign_id)
        terminal_status = "TICKETING_FAILED"

    finally:
        # ALWAYS release the lock with a terminal state + grouping metadata

        # writes `campaignStatus`
        # (TICKETING_LOCK_FIELD) only. The unrelated `status` state-machine
        # field (CAMPAIGN_STATE_FIELD, owned by resolve_core.campaign) is
        # never touched by the ticketing lock lifecycle — this finally block
        # must stay scoped to the lock field.
        try:
            update_expr = f"SET {TICKETING_LOCK_FIELD} = :cs, updatedAt = :ua"
            expr_values = {":cs": terminal_status, ":ua": _now_iso()}

            # Include grouping metadata if we computed it
            if groups is not None:
                update_expr += ", groupingStrategy = :gs, groupCount = :gc"
                expr_values[":gs"] = strategy
                expr_values[":gc"] = len(groups)
                if tag_key:
                    update_expr += ", groupingTagKey = :gtk"
                    expr_values[":gtk"] = tag_key

            campaigns_table.update_item(
                Key={"campaignId": campaign_id},
                UpdateExpression=update_expr,
                ExpressionAttributeValues=expr_values,
            )
            logger.info(json.dumps({
                "event": "ticketing_lock_released",
                "campaignId": campaign_id,
                "terminalStatus": terminal_status,
            }))
        except ClientError:
            logger.exception(
                "CRITICAL: Failed to release ticketing lock on campaign %s", campaign_id
            )
    # === END LOCK-PROTECTED SECTION ===

    return _success(200, {
        "published": len(published_groups),
        "groups": published_groups,
        "errors": errors,
    })


def _build_routing_cache(config_table, groups: list) -> dict:
    """Load routing config items for all accounts referenced by groups.

    Returns a dict keyed by DynamoDB pk (e.g. "ROUTING#111111111111",
    "ROUTING_DEFAULT") suitable for resolve_account_routing().
    """
    cache = {}
    # Load default routing
    try:
        default = config_table.get_item(Key={"pk": "ROUTING_DEFAULT"}).get("Item")
        if default:
            cache["ROUTING_DEFAULT"] = default
    except ClientError:
        pass

    # Load per-account routing for all accounts in all groups
    seen_accounts = set()
    for g in groups:
        for aid in (g.get("account_ids") or []):
            seen_accounts.add(aid)

    for account_id in seen_accounts:
        pk = f"ROUTING#{account_id}"
        try:
            item = config_table.get_item(Key={"pk": pk}).get("Item")
            if item:
                cache[pk] = item
        except ClientError:
            pass

    # Load routing strategy (for tag routing awareness)
    try:
        strategy = config_table.get_item(Key={"pk": "ROUTING_STRATEGY"}).get("Item")
        if strategy:
            cache["ROUTING_STRATEGY"] = strategy
    except ClientError:
        pass

    return cache


# ===================================================================
# Config Summary Helpers
# ===================================================================

def _derive_setup_complete(jira_item, snow_item, routing_item, dispatch_item) -> bool:
    """Setup is complete when: ≥1 validated ITSM + routing default + dispatch preset.

    Returns True only when all three conditions are met:
    (a) At least one ITSM connection validated (JIRA or ServiceNow)
    (b) ROUTING_DEFAULT item exists
    (c) DISPATCH_PRESET item exists
    """
    itsm_validated = (
        (jira_item.get("validated", False) if jira_item else False)
        or (snow_item.get("validated", False) if snow_item else False)
    )
    routing_configured = routing_item is not None
    dispatch_configured = dispatch_item is not None
    return itsm_validated and routing_configured and dispatch_configured


def _derive_last_modified(*items) -> str:
    """Return the most recent timestamp across all config items.

    Checks 'updated_at', 'validated_at', and 'consented_at' fields on each item.
    ISO 8601 timestamps are lexicographically sortable (YYYY-MM-DDTHH:MM:SSZ).
    Returns empty string if no valid timestamps are found.
    """
    timestamps = []
    timestamp_fields = ("updated_at", "validated_at", "consented_at")
    for item in items:
        if not item:
            continue
        for field in timestamp_fields:
            val = item.get(field)
            if val and isinstance(val, str) and val.strip():
                timestamps.append(val)
    if not timestamps:
        return ""
    return max(timestamps)


# ===================================================================
# Config Handlers
# ===================================================================

def handle_config_summary(event, context):
    """GET /api/config/summary — aggregated configuration status.

    Returns a single response containing all configuration state needed
    by the dashboard summary page. Each DynamoDB read is
    independently wrapped in try/except — a failure on any single item
    degrades that section to safe defaults without failing the request.
    """
    config = _config_table()

    # --- Existing reads ---

    # ITSM platform selection
    try:
        platform_item = config.get_item(Key={"pk": "ITSM_PLATFORM"}).get("Item")
    except ClientError:
        platform_item = None
    platform = (platform_item.get("platform") if platform_item else None) or "jira"

    # authoritative platforms array sourced from the same
    # INTEGRATIONS_ENABLED store that GET /config/integrations reads, via the
    # shared seam. resolve_platforms never raises and fails safe to ["jira"] on
    # ClientError — so this must NOT be able to 500 the endpoint.
    # The legacy scalar `platform` above is retained unchanged.
    platforms = resolve_platforms(config)

    # JIRA connection
    try:
        jira_item = config.get_item(Key={"pk": "JIRA_CONNECTION"}).get("Item")
    except ClientError:
        jira_item = None

    # Routing default
    try:
        routing_item = config.get_item(Key={"pk": "ROUTING_DEFAULT"}).get("Item")
    except ClientError:
        routing_item = None

    # Dispatch preset
    try:
        dispatch_item = config.get_item(Key={"pk": "DISPATCH_PRESET"}).get("Item")
    except ClientError:
        dispatch_item = None

    # Count routing mappings
    try:
        from boto3.dynamodb.conditions import Attr
        count_resp = config.scan(
            FilterExpression=Attr("pk").begins_with("ROUTING#"),
            Select="COUNT",
        )
        account_mapping_count = count_resp.get("Count", 0)
    except ClientError:
        account_mapping_count = 0

    # credentialsConfigured reflects onboarding state, NOT the mere
    # existence of the auto-generated Secrets Manager secret resource (which CDK
    # creates unconditionally at deploy — core_stack.py:256-259). It is true only
    # when a JIRA_CONNECTION item exists AND that connection has been validated
    # ("connected" == passed Test Connection). Reuses jira_item
    # already fetched above; adds no AWS call and no IAM surface.
    credentials_configured = bool(jira_item and jira_item.get("validated") is True)

    # --- New reads ---

    # ServiceNow connection
    # SECURITY: Only extract allowlisted fields from SNOW_CONNECTION.
    # This item contains `secret_arn` pointing to ServiceNow credentials.
    # Never spread, dump, or iterate over the raw item.
    try:
        snow_item = config.get_item(Key={"pk": "SNOW_CONNECTION"}).get("Item")
    except ClientError:
        logger.warning("Failed to read SNOW_CONNECTION from ConfigTable")
        snow_item = None

    # Routing strategy (tag routing configuration)
    try:
        strategy_item = config.get_item(Key={"pk": "ROUTING_STRATEGY"}).get("Item")
    except ClientError:
        logger.warning("Failed to read ROUTING_STRATEGY from ConfigTable")
        strategy_item = None

    # Telemetry consent
    try:
        telemetry_item = config.get_item(Key={"pk": "TELEMETRY"}).get("Item")
    except ClientError:
        logger.warning("Failed to read TELEMETRY from ConfigTable")
        telemetry_item = None

    # Count dispatch rules (total and enabled)
    # At expected volume (<50 rules), no pagination handling needed.
    try:
        from boto3.dynamodb.conditions import Attr  # noqa: F811 — may re-import if first scan succeeded
        rules_resp = config.scan(
            FilterExpression=Attr("pk").begins_with("DISPATCH_RULE#"),
            ProjectionExpression="pk, enabled",
        )
        dispatch_rules = rules_resp.get("Items", [])
        custom_rule_count = len(dispatch_rules)
        enabled_rule_count = sum(
            1 for r in dispatch_rules if r.get("enabled", False)
        )
    except ClientError:
        logger.warning("Failed to scan DISPATCH_RULE# items from ConfigTable")
        custom_rule_count = 0
        enabled_rule_count = 0

    # --- Response assembly ---

    return _success(200, {
        "platforms": platforms,
        "platform": platform,
        "jira": {
            "baseUrl": jira_item.get("jira_base_url", "") if jira_item else "",
            "validated": jira_item.get("validated", False) if jira_item else False,
            "validatedAt": jira_item.get("validated_at", "") if jira_item else "",
            "credentialsConfigured": credentials_configured,
            # JIRA validated user email
            "validatedUserEmail": jira_item.get("validated_user_email", "") if jira_item else "",
            # Non-secret connection fields, so Edit Connections can pre-fill them.
            "email": jira_item.get("jira_email", "") if jira_item else "",
            "validatedUser": jira_item.get("validated_user", "") if jira_item else "",
        },
        # ServiceNow connection status
        # SECURITY: Allowlist extraction only — see the security note.
        "servicenow": {
            "instanceUrl": snow_item.get("instance_url", "") if snow_item else "",
            "validated": snow_item.get("validated", False) if snow_item else False,
            "validatedAt": snow_item.get("validated_at", "") if snow_item else "",
            "authType": snow_item.get("auth_type", "") if snow_item else "",
            # Non-secret connection fields, so Edit Connections can pre-fill
            # them (the client secret and password stay in Secrets Manager).
            "clientId": snow_item.get("client_id", "") if snow_item else "",
            "username": snow_item.get("username", "") if snow_item else "",
            "validatedUser": snow_item.get("validated_user", "") if snow_item else "",
            "credentialsConfigured": bool(snow_item and snow_item.get("secret_arn")
                                          and snow_item.get("validated") is True),
        },
        "routing": {
            "defaultProject": routing_item.get("jira_project", "") if routing_item else "",
            "snowAssignmentGroupId": routing_item.get("snow_assignment_group_id", "") if routing_item else "",
            "snowRecordType": routing_item.get("snow_record_type", "") if routing_item else "",
            "accountMappingCount": account_mapping_count,
            # Tag routing status
            "tagRouting": {
                "enabled": (strategy_item.get("mode") == "tag") if strategy_item else False,
                "tagKey": strategy_item.get("tag_key", "") if strategy_item else "",
                # additive sibling — surfaces the persisted
                # tag source (resource / account / both) so the wizard + modal
                # selection round-trips truthfully. Absent/empty -> "account",
                # matching the engine's default. Does NOT alter the
                # the enabled/tagKey shape.
                "tagSource": strategy_item.get("tag_source", "account") if strategy_item else "account",
            },
        },
        "dispatch": {
            "mode": dispatch_item.get("mode", "") if dispatch_item else "",
            # Dispatch window detail
            "actionabilityFilter": dispatch_item.get("actionability_filter", "") if dispatch_item else "",
            "customRuleCount": custom_rule_count,
            "enabledRuleCount": enabled_rule_count,
        },
        # System info
        "system": {
            "setupComplete": _derive_setup_complete(jira_item, snow_item, routing_item, dispatch_item),
            "telemetryConsent": telemetry_item.get("consent", False) if telemetry_item else False,
            "lastModified": _derive_last_modified(
                jira_item, snow_item, routing_item, dispatch_item, telemetry_item, strategy_item
            ),
        },
    })


def handle_routing_default(event, context):
    """POST /api/config/routing/default — save default routing project."""
    body = _parse_body(event)
    if body is None:
        return _error(400, "INVALID_REQUEST", "Request body must be valid JSON.")

    jira_project = (body.get("jiraProject") or "").strip()
    if not jira_project:
        return _error(400, "INVALID_PARAM", "jiraProject is required and must be non-empty.")

    jira_issue_type = (body.get("jiraIssueType") or "Task").strip()

    try:
        _config_table().put_item(Item={
            "pk": "ROUTING_DEFAULT",
            "jira_project": jira_project,
            "jira_issue_type": jira_issue_type,
            "updated_at": _now_iso(),
        })
    except ClientError:
        logger.exception("Failed to write ROUTING_DEFAULT")
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to save routing default.")

    return _success(200, {"jiraProject": jira_project, "jiraIssueType": jira_issue_type})


def handle_routing_discover(event, context):
    """POST /api/config/routing/discover — list AWS Organizations accounts."""
    accounts = []
    try:
        paginator = _orgs_client.get_paginator("list_accounts")
        for page in paginator.paginate():
            for acct in page.get("Accounts", []):
                accounts.append({
                    "accountId": acct.get("Id", ""),
                    "accountName": acct.get("Name", ""),
                    "status": acct.get("Status", ""),
                })
    except ClientError as e:
        logger.exception("Failed to list organizations accounts")
        return _error(502, "ORGS_ERROR", f"Failed to list accounts: {e.response['Error']['Message']}")

    return _success(200, accounts)


def handle_routing_import(event, context):
    """POST /api/config/routing/import — bulk import account-to-project mappings."""
    body = _parse_body(event)
    if body is None:
        return _error(400, "INVALID_REQUEST", "Request body must be valid JSON.")

    mappings = body.get("mappings", [])
    replace = body.get("replace", False)

    if not isinstance(mappings, list) or not mappings:
        return _error(400, "INVALID_PARAM", "mappings must be a non-empty array.")

    # Validate mappings
    valid = []
    errors = []
    for i, m in enumerate(mappings):
        acct_id = str(m.get("accountId", "")).strip()
        project = (m.get("jiraProject") or "").strip()

        if not re.match(r"^\d{12}$", acct_id):
            errors.append({"index": i, "reason": f"Invalid accountId: '{acct_id}' (must be 12 digits)"})
            continue
        if not project:
            errors.append({"index": i, "reason": "jiraProject is required"})
            continue
        valid.append({"accountId": acct_id, "jiraProject": project})

    config = _config_table()

    # If replace, delete existing ROUTING# items
    if replace:
        try:
            from boto3.dynamodb.conditions import Attr
            scan_resp = config.scan(
                FilterExpression=Attr("pk").begins_with("ROUTING#"),
                ProjectionExpression="pk",
            )
            for item in scan_resp.get("Items", []):
                config.delete_item(Key={"pk": item["pk"]})
        except ClientError:
            logger.exception("Failed to delete existing routing items")
            errors.append({"index": -1, "reason": "Failed to delete existing mappings"})

    # Batch write valid mappings
    imported = 0
    now = _now_iso()
    for i in range(0, len(valid), 25):
        batch = valid[i:i + 25]
        try:
            with config.batch_writer() as writer:
                for m in batch:
                    writer.put_item(Item={
                        "pk": f"ROUTING#{m['accountId']}",
                        "account_id": m["accountId"],
                        "jira_project": m["jiraProject"],
                        "jira_issue_type": "Task",
                        "updated_at": now,
                    })
            imported += len(batch)
        except ClientError:
            logger.exception("Batch write failed for routing import")
            for m in batch:
                errors.append({"index": -1, "reason": f"Write failed for account {m['accountId']}"})

    return _success(200, {
        "imported": imported,
        "failed": len(errors),
        "errors": errors,
    })


def handle_dispatch_save(event, context):
    """POST /api/config/dispatch — save dispatch window configuration."""
    body = _parse_body(event)
    if body is None:
        return _error(400, "INVALID_REQUEST", "Request body must be valid JSON.")

    mode = (body.get("mode") or "").strip()
    if mode not in ("all", "ple_only", "custom"):
        return _error(400, "INVALID_PARAM", "mode must be one of: all, ple_only, custom")

    rules = body.get("rules", [])
    config = _config_table()

    # Write dispatch preset
    try:
        config.put_item(Item={
            "pk": "DISPATCH_PRESET",
            "mode": mode,
            "updated_at": _now_iso(),
        })
    except ClientError:
        logger.exception("Failed to write DISPATCH_PRESET")
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to save dispatch preset.")

    rules_written = 0
    errors = []

    # If custom mode with rules, replace existing rules
    if mode == "custom" and rules:
        # Delete existing DISPATCH_RULE# items
        try:
            from boto3.dynamodb.conditions import Attr
            scan_resp = config.scan(
                FilterExpression=Attr("pk").begins_with("DISPATCH_RULE#"),
                ProjectionExpression="pk",
            )
            for item in scan_resp.get("Items", []):
                config.delete_item(Key={"pk": item["pk"]})
        except ClientError:
            logger.exception("Failed to delete existing dispatch rules")
            errors.append({"reason": "Failed to delete existing rules"})

        # Write new rules
        now = _now_iso()
        for i, rule in enumerate(rules):
            rule_id = f"rule-{i + 1:03d}"
            try:
                config.put_item(Item={
                    "pk": f"DISPATCH_RULE#{rule_id}",
                    "rule_id": rule_id,
                    "event_type_pattern": rule.get("eventTypePattern", ""),
                    "event_categories": rule.get("eventCategories", []),
                    "enabled": rule.get("enabled", True),
                    "updated_at": now,
                })
                rules_written += 1
            except ClientError:
                logger.exception("Failed to write dispatch rule %s", rule_id)
                errors.append({"index": i, "reason": f"Failed to write rule {rule_id}"})

    return _success(200, {
        "mode": mode,
        "rulesWritten": rules_written,
        "errors": errors,
    })


# ===================================================================
# Operations Handlers
# ===================================================================

def handle_reconcile(event, context):
    """POST /api/reconcile — trigger reconciliation Lambda async."""
    if not RECONCILIATION_FUNCTION_NAME:
        return _error(500, "SYS_CONFIG_ERROR", "Reconciliation function not configured.")
    try:
        setting = _config_table().get_item(Key={"pk": "HEALTH_API_SETTINGS"}).get("Item") or {}
    except ClientError:
        logger.exception("Failed to read Health API setting")
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to read the Health API setting.")
    if not setting.get("enabled"):
        return _error(409, "HEALTH_API_DISABLED",
                      "Connection to Health API disabled. Turn on 'Read Health API events' in Configuration.")

    try:
        _lambda_client.invoke(
            FunctionName=RECONCILIATION_FUNCTION_NAME,
            InvocationType="Event",
            Payload=json.dumps({"source": "dashboard", "triggeredAt": _now_iso()}).encode("utf-8"),
        )
    except ClientError:
        logger.exception("Failed to invoke reconciliation Lambda")
        return _error(502, "INVOKE_FAILED", "Failed to trigger reconciliation.")

    return _success(202, {"status": "triggered", "functionName": RECONCILIATION_FUNCTION_NAME})


def handle_sync(event, context):
    """POST /api/sync — trigger sync Lambda async."""
    if not SYNC_FUNCTION_NAME:
        return _error(500, "SYS_CONFIG_ERROR", "Sync function not configured.")

    try:
        _lambda_client.invoke(
            FunctionName=SYNC_FUNCTION_NAME,
            InvocationType="Event",
            Payload=json.dumps({"source": "dashboard", "triggeredAt": _now_iso()}).encode("utf-8"),
        )
    except ClientError:
        logger.exception("Failed to invoke sync Lambda")
        return _error(502, "INVOKE_FAILED", "Failed to trigger sync.")

    return _success(202, {"status": "triggered", "functionName": SYNC_FUNCTION_NAME})


# ===================================================================
# Test Tools Handlers
# ===================================================================

def handle_campaign_resources(event, context):
    """GET /api/campaigns/{id}/resources — paginated, filtered resource list."""
    import base64

    campaign_id = unquote((event.get("pathParameters") or {}).get("id", ""))
    if not campaign_id:
        return _error(400, "INVALID_PARAM", "Campaign ID is required.")

    params = event.get("queryStringParameters") or {}

    # Validate limit
    raw_limit = params.get("limit", "50")
    try:
        limit = int(raw_limit)
    except (ValueError, TypeError):
        return _error(400, "INVALID_PARAM", "limit must be an integer.")
    if limit < 1 or limit > 200:
        return _error(400, "INVALID_PARAM", "limit must be between 1 and 200.")

    # Validate status filter
    status_filter = params.get("status")
    if status_filter and status_filter not in ("PENDING", "RESOLVED", "IMPAIRED", "UNKNOWN"):
        return _error(400, "INVALID_PARAM", "status must be one of: PENDING, RESOLVED, IMPAIRED, UNKNOWN.")

    # Validate accountId filter
    account_filter = params.get("accountId")
    if account_filter and not re.match(r"^\d{12}$", account_filter):
        return _error(400, "INVALID_PARAM", "accountId must be exactly 12 digits.")

    # Validate nextToken (base64url JSON of DynamoDB's LastEvaluatedKey)
    start_key = None
    raw_token = params.get("nextToken")
    if raw_token:
        try:
            start_key = json.loads(base64.urlsafe_b64decode(raw_token).decode("utf-8"))
        except (ValueError, TypeError, UnicodeDecodeError):
            return _error(400, "INVALID_PARAM", "nextToken is invalid.")
        if (not isinstance(start_key, dict) or set(start_key) != {"campaignId", "trackingKey"}
                or start_key.get("campaignId") != campaign_id
                or not isinstance(start_key.get("trackingKey"), str)):
            return _error(400, "INVALID_PARAM", "nextToken is invalid.")

    # Verify campaign exists
    try:
        campaigns_table = _dynamodb.Table(CAMPAIGNS_TABLE)
        resp = campaigns_table.get_item(Key={"campaignId": campaign_id})
    except ClientError:
        logger.exception("Failed to get campaign %s", campaign_id)
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to read campaign.")

    campaign = resp.get("Item")
    if not campaign:
        return _error(404, "NOT_FOUND", f"Campaign '{campaign_id}' not found.")

    total_count = int(campaign.get("totalResourceCount", 0) or 0)
    # Archived accounts' resources are hidden here too (and in the count).
    archived = _archived_ids()
    if archived:
        hidden = sum(int(i.get("total", 0) or 0)
                     for i in _campaign_stats_items(campaign, include_archived=True)
                     if i.get("accountId") in archived)
        total_count = max(0, total_count - hidden)

    # One page via DynamoDB pagination. DynamoDB applies Limit before the
    # filter, so ask for exactly what is still missing each round; the last
    # evaluated key then marks precisely where the page ended.
    from boto3.dynamodb.conditions import Attr, Key
    filt = None
    if status_filter:
        filt = Attr("healthStatus").eq(status_filter)
    if account_filter:
        cond = Attr("accountId").eq(account_filter)
        filt = cond if filt is None else filt & cond
    page, last_key = [], start_key
    try:
        resources_table = _dynamodb.Table(RESOURCES_TABLE)
        for _ in range(_RESOURCE_PAGE_MAX_ROUNDS):
            kw = {"KeyConditionExpression": Key("campaignId").eq(campaign_id),
                  "Limit": limit - len(page)}
            if filt is not None:
                kw["FilterExpression"] = filt
            if last_key:
                kw["ExclusiveStartKey"] = last_key
            res_resp = resources_table.query(**kw)
            page.extend(r for r in res_resp.get("Items", []) if r.get("accountId") not in archived)
            last_key = res_resp.get("LastEvaluatedKey")
            if not last_key or len(page) >= limit:
                break
    except ClientError:
        logger.exception("Failed to query resources for %s", campaign_id)
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to read resources.")

    next_token = None
    if last_key:
        next_token = base64.urlsafe_b64encode(
            json.dumps({"campaignId": last_key["campaignId"],
                        "trackingKey": last_key["trackingKey"]}).encode("utf-8")
        ).decode("utf-8")

    # filteredCount from per-account stats where derivable, else None.
    filtered_count = total_count
    if status_filter or account_filter:
        filtered_count = _filtered_count(campaign, status_filter, account_filter)

    platform = operative_platform(resolve_platforms(_config_table()))

    return _success(200, {
        "campaignId": campaign_id,
        "resources": _with_account_names([_format_resource(r, platform) for r in page]),
        "nextToken": next_token,
        "totalCount": total_count,
        "filteredCount": filtered_count,
    })


# Upper bound on filtered query rounds per page (each round reads at most
# `limit` rows), so a sparse filter cannot run a request into the timeout.
_RESOURCE_PAGE_MAX_ROUNDS = 25


def _filtered_count(campaign: dict, status_filter, account_filter):
    """Count for the active filters from per-account stats, or None."""
    if status_filter not in (None, "PENDING", "RESOLVED"):
        return None  # stats track pending/resolved only
    items = _campaign_stats_items(campaign)
    if account_filter:
        items = [i for i in items if i.get("accountId") == account_filter]
    field = {"PENDING": "pending", "RESOLVED": "resolved", None: "total"}[status_filter]
    return sum(int(i.get(field, 0) or 0) for i in items)


def handle_campaign_breakdown(event, context):
    """GET /api/campaigns/{id}/breakdown — team/status breakdown for a campaign."""
    campaign_id = unquote((event.get("pathParameters") or {}).get("id", ""))
    if not campaign_id:
        return _error(400, "INVALID_PARAM", "Campaign ID is required.")

    # Validate groupBy param
    params = event.get("queryStringParameters") or {}
    group_by = params.get("groupBy", "accountId")
    if group_by not in ("accountId", "ticketStatus"):
        return _error(400, "INVALID_PARAM", "groupBy must be one of: accountId, ticketStatus")

    # Verify campaign exists
    try:
        campaigns_table = _dynamodb.Table(CAMPAIGNS_TABLE)
        resp = campaigns_table.get_item(Key={"campaignId": campaign_id})
    except ClientError:
        logger.exception("Failed to get campaign %s", campaign_id)
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to read campaign.")

    campaign = resp.get("Item")
    if not campaign:
        return _error(404, "NOT_FOUND", f"Campaign '{campaign_id}' not found.")

    campaign_type = campaign.get("campaignType", "resource-level")
    stats = [campaign_stats.summarize_account(i) for i in _campaign_stats_items(campaign)]

    total_resources = sum(a["total"] for a in stats)
    resolved_resources = sum(a["resolved"] for a in stats)
    completion_pct = round((resolved_resources / total_resources) * 100, 1) if total_resources > 0 else 0.0

    if group_by == "accountId":
        groups = _breakdown_by_account(stats)
    else:
        groups = _breakdown_by_ticket_status(_campaign_stats_items(campaign))

    return _success(200, {
        "campaignId": campaign_id,
        "campaignType": campaign_type,
        "totalResources": total_resources,
        "resolvedResources": resolved_resources,
        "completionPct": completion_pct,
        "groups": groups,
    })


def _breakdown_by_account(accounts: list) -> list:
    """Per-account groups from summarized stats, named, sorted by pending desc."""
    account_names = _get_account_names([a["accountId"] for a in accounts if a["accountId"] != "unknown"])
    result = []
    for a in accounts:
        total, resolved = a["total"], a["resolved"]
        result.append({
            "groupKey": a["accountId"],
            "groupLabel": account_names.get(a["accountId"], a["accountId"]),
            "total": total,
            "pending": total - resolved,  # not resolved (incl. account-level rows)
            "resolved": resolved,
            "completionPct": round((resolved / total) * 100, 1) if total > 0 else 0.0,
            "ticketStatus": a["ticketStatus"],
        })
    result.sort(key=lambda g: (-g["pending"], -g["total"], g["groupKey"]))
    return result


def _breakdown_by_ticket_status(stats_items: list) -> list:
    """Groups per ticket status, summed across accounts from stats."""
    label_map = {"none": "No Ticket", "Created": "Created", "In Progress": "In Progress", "Closed": "Closed"}
    result = []
    for ts_key, g in campaign_stats.ticket_status_groups(stats_items).items():
        total, resolved = g["total"], g["resolved"]
        result.append({
            "groupKey": ts_key,
            "groupLabel": label_map.get(ts_key, ts_key),
            "total": total,
            "pending": g["pending"],
            "resolved": resolved,
            "completionPct": round((resolved / total) * 100, 1) if total > 0 else 0.0,
            "ticketStatus": {ts_key: total},
        })
    result.sort(key=lambda g: (-g["pending"], -g["total"], g["groupKey"]))
    return result


def _get_account_names(account_ids: list) -> dict:
    """BatchGetItem from ConfigTable to resolve account IDs to names."""
    if not account_ids:
        return {}
    names = {}
    config_table_name = CONFIG_TABLE
    # BatchGetItem supports max 100 keys per call
    for i in range(0, len(account_ids), 100):
        batch = account_ids[i:i + 100]
        keys = [{"pk": f"ROUTING#{acct}"} for acct in batch]
        try:
            resp = boto3.client("dynamodb").batch_get_item(
                RequestItems={
                    config_table_name: {
                        "Keys": [{"pk": {"S": f"ROUTING#{acct}"}} for acct in batch],
                        "ProjectionExpression": "pk, account_name",
                    }
                }
            )
            for item in resp.get("Responses", {}).get(config_table_name, []):
                pk = item.get("pk", {}).get("S", "")
                acct_id = pk.replace("ROUTING#", "") if pk.startswith("ROUTING#") else ""
                name = item.get("account_name", {}).get("S", "")
                if acct_id and name:
                    names[acct_id] = name
        except ClientError:
            logger.exception("BatchGetItem failed for account names")
    return names


def handle_generate_events(event, context):
    """POST /api/generate-events — trigger event generator Lambda async."""
    body = _parse_body(event)
    if body is None:
        return _error(400, "INVALID_REQUEST", "Request body must be valid JSON.")

    single_event = body.get("singleEvent")
    count = body.get("count")

    if single_event is None and count not in (10, 100, 1000):
        return _error(400, "INVALID_PARAM", "count must be one of: 10, 100, 1000")
    if single_event is not None and not isinstance(single_event, dict):
        return _error(400, "INVALID_PARAM", "singleEvent must be an object")

    generator_fn = os.environ.get("EVENT_GENERATOR_FUNCTION_NAME", "")
    if not generator_fn:
        return _error(400, "NOT_CONFIGURED", "Event generator not configured")

    # Bulk events use the named test accounts; a single event defaults to the
    # first one. Register names for any catalogue account used (never
    # overwriting an existing mapping) so tickets and breakdowns show them.
    if single_event:
        single_event = dict(single_event)
        single_event["accountId"] = single_event.get("accountId") or test_accounts.TEST_ACCOUNT_IDS[0]
        used = [single_event["accountId"]]
        payload = {"count": 1, "singleEvent": single_event}
    else:
        used = test_accounts.TEST_ACCOUNT_IDS
        payload = {"count": count, "accounts": used}
    try:
        registered = test_accounts.ensure_registered(_config_table(), used, _now_iso())
    except ClientError:
        logger.exception("Failed to register test account names")
        registered = 0

    try:
        _lambda_client.invoke(
            FunctionName=generator_fn,
            InvocationType="Event",
            Payload=json.dumps(payload).encode("utf-8"),
        )
    except ClientError:
        logger.exception("Failed to invoke event generator Lambda")
        return _error(502, "INVOKE_FAILED", "Failed to trigger event generator.")

    return _success(202, {"status": "triggered", "count": 1 if single_event else count,
                          "published": 1 if single_event else count,
                          "accounts": len(used), "namesRegistered": registered})


def handle_test_accounts(event, context):
    """GET /api/test/accounts — the named test accounts and their mappings."""
    try:
        return _success(200, {"accounts": test_accounts.list_accounts(_config_table())})
    except ClientError:
        logger.exception("Failed to read test accounts")
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to read test accounts.")


# ===================================================================
# POST /api/test/resource-status — Resource Lifecycle test controls
# ===================================================================

_LIFECYCLE_STATUSES = ("PENDING", "RESOLVED")
_LIFECYCLE_MAX_ARNS = 200
_LIFECYCLE_MAX_CHANGED = 5000
_LIFECYCLE_ENTITIES_PER_EVENT = 200   # roughly a real Health event page
_LIFECYCLE_ENTITIES_PER_INVOKE = 1000


def handle_test_resource_status(event, context):
    """Re-report existing resources with a new health status (test tools only).

    Body: {campaignId, status: PENDING|RESOLVED, accountId?, resourceArns?}
    (at least one of accountId / resourceArns). Builds Health events with the
    campaign's identity and the selected resources' ARNs, and sends them via
    the test Event Generator through the normal ingestion pipeline, exactly
    like an AWS Health update would arrive.
    """
    body = _parse_body(event)
    if not isinstance(body, dict):
        return _error(400, "INVALID_REQUEST", "Request body must be a JSON object.")
    generator_fn = os.environ.get("EVENT_GENERATOR_FUNCTION_NAME", "")
    if not generator_fn:
        return _error(400, "NOT_CONFIGURED", "Test tools not deployed (deploy_test_tools=true).")

    campaign_id = body.get("campaignId")
    status = body.get("status")
    account_id = body.get("accountId")
    arns = body.get("resourceArns")
    if not isinstance(campaign_id, str) or not campaign_id:
        return _error(400, "INVALID_PARAM", "campaignId is required.")
    if status not in _LIFECYCLE_STATUSES:
        return _error(400, "INVALID_PARAM", "status must be PENDING or RESOLVED.")
    if account_id is not None and not (isinstance(account_id, str) and re.match(r"^\d{12}$", account_id)):
        return _error(400, "INVALID_PARAM", "accountId must be exactly 12 digits.")
    if arns is not None and not (isinstance(arns, list) and 0 < len(arns) <= _LIFECYCLE_MAX_ARNS
                                 and all(isinstance(a, str) and 0 < len(a) <= 2048 for a in arns)):
        return _error(400, "INVALID_PARAM", f"resourceArns must be a list of 1-{_LIFECYCLE_MAX_ARNS} ARNs.")
    if account_id is None and arns is None:
        return _error(400, "INVALID_PARAM", "Provide accountId and/or resourceArns.")

    try:
        campaign = _dynamodb.Table(CAMPAIGNS_TABLE).get_item(Key={"campaignId": campaign_id}).get("Item")
    except ClientError:
        logger.exception("Failed to get campaign %s", campaign_id[:256])
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to read campaign.")
    if not campaign:
        return _error(404, "NOT_FOUND", "Campaign not found.")
    if campaign.get("campaignType") != "resource-level":
        return _error(400, "INVALID_PARAM", "Only resource-level campaigns have resources to change.")

    from boto3.dynamodb.conditions import Attr, Key
    kw = {"KeyConditionExpression": Key("campaignId").eq(campaign_id),
          "ProjectionExpression": "entityValue, accountId, healthStatus, #r",
          "ExpressionAttributeNames": {"#r": "region"}}
    if account_id:
        kw["FilterExpression"] = Attr("accountId").eq(account_id)
    wanted = set(arns) if arns else None
    rows = []
    try:
        table = _dynamodb.Table(RESOURCES_TABLE)
        while True:
            resp = table.query(**kw)
            rows.extend(r for r in resp.get("Items", []) if r.get("entityValue")
                        and (wanted is None or r["entityValue"] in wanted))
            if "LastEvaluatedKey" not in resp:
                break
            kw["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
    except ClientError:
        logger.exception("Failed to query resources for %s", campaign_id[:256])
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to read resources.")

    changed = [r for r in rows if (r.get("healthStatus") or "").upper() != status]
    if len(changed) > _LIFECYCLE_MAX_CHANGED:
        return _error(400, "TOO_MANY", f"{len(changed)} resources would change; limit is {_LIFECYCLE_MAX_CHANGED}.")
    result = {"selected": len(rows), "changed": len(changed), "eventsSent": 0,
              "accounts": len({r["accountId"] for r in changed})}
    if not changed:
        return _success(200, result)

    by_acct = {}
    for r in changed:
        by_acct.setdefault(r["accountId"], []).append(r)
    specs = []
    for acct, acct_rows in sorted(by_acct.items()):
        for i in range(0, len(acct_rows), _LIFECYCLE_ENTITIES_PER_EVENT):
            chunk = acct_rows[i:i + _LIFECYCLE_ENTITIES_PER_EVENT]
            specs.append({
                "service": campaign.get("service", ""),
                "eventTypeCode": campaign.get("eventTypeCode", ""),
                "eventArn": campaign.get("eventArn", ""),
                "affectedAccount": acct,
                "region": chunk[0].get("region") or "us-east-1",
                "entities": [{"entityValue": r["entityValue"], "status": status} for r in chunk],
            })

    # Group specs into generator invocations under its per-request limits.
    batches, cur, n = [], [], 0
    for spec in specs:
        k = len(spec["entities"])
        if cur and (n + k > _LIFECYCLE_ENTITIES_PER_INVOKE or len(cur) >= 50):
            batches.append(cur)
            cur, n = [], 0
        cur.append(spec)
        n += k
    if cur:
        batches.append(cur)

    for batch in batches:
        try:
            resp = _lambda_client.invoke(
                FunctionName=generator_fn, InvocationType="RequestResponse",
                Payload=json.dumps({"replay": batch}).encode("utf-8"))
            out = json.loads(resp["Payload"].read() or b"{}")
        except (ClientError, ValueError):
            logger.exception("Event generator replay failed")
            return _error(502, "INVOKE_FAILED", "Event generator replay failed.")
        if out.get("statusCode") not in (200, 207):
            return _error(502, "INVOKE_FAILED", str(out.get("errorMessage", "replay rejected"))[:200])
        result["eventsSent"] += int(out.get("published", 0))

    logger.info("Resource lifecycle replay — campaign_id=%s status=%s changed=%d events=%d",
                campaign_id[:256], status, len(changed), result["eventsSent"])
    return _success(202, result)


# ===================================================================
# PUT /api/config/platform — Switch active ITSM platform
# ===================================================================

_VALID_PLATFORMS = frozenset({"jira", "servicenow"})


def handle_platform_switch(event, context):
    """Switch the active ITSM platform.

    Pre-condition: target platform's connection must be validated.
    Security C-4: audit log entry for every switch attempt.
    """
    body = _parse_body(event)
    if not body or not isinstance(body, dict):
        return _error(400, "CFG_INVALID_REQUEST", "Request body must be valid JSON")

    target_platform = body.get("platform", "").strip().lower()
    if target_platform not in _VALID_PLATFORMS:
        return _error(400, "CFG_INVALID_PLATFORM",
                      f"platform must be one of: {', '.join(sorted(_VALID_PLATFORMS))}")

    config = _config_table()
    source_ip = event.get("requestContext", {}).get("identity", {}).get("sourceIp", "")
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    # Pre-condition: target platform connection must be validated
    if target_platform == "jira":
        try:
            item = config.get_item(Key={"pk": "JIRA_CONNECTION"}).get("Item")
        except ClientError:
            item = None
        if not item or not item.get("validated"):
            logger.warning(json.dumps({
                "audit": True,
                "action": "PLATFORM_SWITCH",
                "source_ip": source_ip,
                "target_platform": target_platform,
                "result": "rejected_not_validated",
                "timestamp": now,
            }))
            return _error(400, "CFG_PLATFORM_NOT_VALIDATED",
                          "JIRA connection must be validated before switching.")
    elif target_platform == "servicenow":
        try:
            item = config.get_item(Key={"pk": "SNOW_CONNECTION"}).get("Item")
        except ClientError:
            item = None
        if not item or not item.get("validated"):
            logger.warning(json.dumps({
                "audit": True,
                "action": "PLATFORM_SWITCH",
                "source_ip": source_ip,
                "target_platform": target_platform,
                "result": "rejected_not_validated",
                "timestamp": now,
            }))
            return _error(400, "CFG_PLATFORM_NOT_VALIDATED",
                          "ServiceNow connection must be validated before switching.")

    # Write platform selection
    try:
        config.put_item(Item={
            "pk": "ITSM_PLATFORM",
            "platform": target_platform,
            "switched_at": now,
        })
    except ClientError:
        logger.exception("DynamoDB write failed for ITSM_PLATFORM")
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to switch platform.")

    # Security C-4: audit log
    logger.warning(json.dumps({
        "audit": True,
        "action": "PLATFORM_SWITCH",
        "source_ip": source_ip,
        "target_platform": target_platform,
        "result": "success",
        "timestamp": now,
    }))

    return _success(200, {"platform": target_platform, "switchedAt": now})


# ===================================================================
# Setup Timer Handlers
# ===================================================================

def handle_setup_timer_start(event, context):
    """POST /api/config/setup-timer/start — record setup start (once only)."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        _config_table().put_item(
            Item={"pk": "SETUP_TIMER", "setup_started_at": now},
            ConditionExpression="attribute_not_exists(pk)",
        )
    except ClientError as e:
        if e.response["Error"]["Code"] == "ConditionalCheckFailedException":
            pass  # Already started, ignore
        else:
            raise
    return _success(200, {"started": True})


def handle_setup_timer_complete(event, context):
    """POST /api/config/setup-timer/complete — record setup completion."""
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        _config_table().update_item(
            Key={"pk": "SETUP_TIMER"},
            UpdateExpression="SET setup_completed_at = :t",
            ExpressionAttributeValues={":t": now},
        )
    except ClientError:
        logger.exception("Failed to update setup timer")
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to update timer.")
    return _success(200, {"completed": True})


def handle_setup_timer_get(event, context):
    """GET /api/config/setup-timer — read timer and compute duration."""
    try:
        item = _config_table().get_item(Key={"pk": "SETUP_TIMER"}).get("Item")
    except ClientError:
        logger.exception("Failed to read setup timer")
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to read timer.")
    if not item:
        return _success(200, {"started": False, "completed": False, "durationMinutes": None})
    started = item.get("setup_started_at")
    completed = item.get("setup_completed_at")
    duration = None
    if started and completed:
        s = datetime.fromisoformat(started.replace("Z", "+00:00"))
        c = datetime.fromisoformat(completed.replace("Z", "+00:00"))
        duration = round((c - s).total_seconds() / 60, 1)
    return _success(200, {
        "started": bool(started),
        "completed": bool(completed),
        "startedAt": started,
        "completedAt": completed,
        "durationMinutes": duration,
    })


# ===================================================================
# Telemetry Status Handler
# ===================================================================

def handle_telemetry_status(event, context):
    """GET /api/config/telemetry — read latest telemetry payload."""
    try:
        item = _config_table().get_item(Key={"pk": "TELEMETRY_LATEST"}).get("Item")
    except ClientError:
        logger.exception("Failed to read telemetry status")
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to read telemetry.")
    if not item:
        return _success(200, {"collected": False})
    item.pop("pk", None)
    return _success(200, {"collected": True, **item})


# ===================================================================
# CMDB Routing Config
# ===================================================================

def handle_cmdb_config_get(event, context):
    """GET /api/config/cmdb-routing — read CMDB routing configuration."""
    try:
        item = _config_table().get_item(Key={"pk": "CMDB_ROUTING"}).get("Item")
    except ClientError:
        logger.exception("Failed to read CMDB routing config")
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to read CMDB config.")
    if not item:
        return _success(200, {
            "enabled": False,
            "ciClass": "cmdb_ci",
            "lookupField": "object_id",
            "cacheTtlHours": 24,
        })
    return _success(200, {
        "enabled": item.get("enabled", False),
        "ciClass": item.get("ci_class", "cmdb_ci"),
        "lookupField": item.get("lookup_field", "object_id"),
        "cacheTtlHours": item.get("cache_ttl_hours", 24),
    })


def handle_cmdb_config_save(event, context):
    """POST /api/config/cmdb-routing — save CMDB routing configuration."""
    body = _parse_body(event)
    if not body:
        return _error(400, "INVALID_PARAM", "Request body required")

    item = {
        "pk": "CMDB_ROUTING",
        "enabled": bool(body.get("enabled", False)),
        "ci_class": body.get("ciClass", "cmdb_ci"),
        "lookup_field": body.get("lookupField", "object_id"),
        "cache_ttl_hours": int(body.get("cacheTtlHours", 24)),
        "platform": "servicenow",
    }
    try:
        _config_table().put_item(Item=item)
    except ClientError:
        logger.exception("Failed to save CMDB routing config")
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to save CMDB config.")
    return _success(200, {"saved": True})


# ===================================================================
# Service-Based Routing Config
# ===================================================================

def handle_service_routing_get(event, context):
    """GET /api/config/routing/services — list service routing rules."""
    try:
        resp = _config_table().scan(
            FilterExpression="begins_with(pk, :prefix)",
            ExpressionAttributeValues={":prefix": "SERVICE_ROUTING#"},
            ProjectionExpression="pk, service, routing_target, issue_type",
        )
        items = [
            {
                "service": item.get("service", ""),
                "routingTarget": item.get("routing_target", ""),
                "issueType": item.get("issue_type", "Task"),
            }
            for item in resp.get("Items", [])
        ]
    except ClientError:
        logger.exception("Failed to read service routing config")
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to read service routing.")
    return _success(200, {"services": items})


def handle_service_routing_save(event, context):
    """POST /api/config/routing/services — save a service routing rule."""
    body = _parse_body(event)
    if not body or not body.get("service") or not body.get("routingTarget"):
        return _error(400, "INVALID_PARAM", "service and routingTarget required")
    service = body["service"].upper().strip()
    target = body["routingTarget"].strip()
    issue_type = body.get("issueType", "Task").strip() or "Task"
    try:
        _config_table().put_item(Item={
            "pk": f"SERVICE_ROUTING#{service}",
            "service": service,
            "routing_target": target,
            "issue_type": issue_type,
        })
    except ClientError:
        logger.exception("Failed to save service routing config")
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to save service routing.")
    return _success(200, {"saved": True, "service": service, "routingTarget": target})


def handle_service_routing_delete(event, context):
    """DELETE /api/config/routing/services/{service} — delete a service routing rule."""
    service = (event.get("pathParameters") or {}).get("service", "").upper().strip()
    if not service:
        return _error(400, "INVALID_PARAM", "Service name required")
    try:
        _config_table().delete_item(Key={"pk": f"SERVICE_ROUTING#{service}"})
    except ClientError:
        logger.exception("Failed to delete service routing config")
        return _error(500, "SYS_INTERNAL_ERROR", "Failed to delete service routing.")
    return _success(200, {"deleted": True})


# ===================================================================
# GET /api/routing/orphans
# ===================================================================

def handle_orphan_metrics(event, context):
    """Return orphan queue metrics and routing suggestions."""
    resources_table = _dynamodb.Table(RESOURCES_TABLE)

    # Scan for resources routed via default (orphan queue)
    orphan_accounts = {}  # {account_id: {count, firstSeen}}
    scan_kwargs = {
        "ProjectionExpression": "accountId, routedVia, createdAt",
        "FilterExpression": "routedVia = :d",
        "ExpressionAttributeValues": {":d": "default"},
    }
    pages = 0
    while pages < 10:
        resp = resources_table.scan(**scan_kwargs)
        pages += 1
        for item in resp.get("Items", []):
            aid = item.get("accountId", "unknown")
            if aid not in orphan_accounts:
                orphan_accounts[aid] = {"count": 0, "firstSeen": item.get("createdAt", "")}
            orphan_accounts[aid]["count"] += 1
        if "LastEvaluatedKey" not in resp:
            break
        scan_kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]

    accounts = []
    for aid, data in sorted(orphan_accounts.items(), key=lambda x: x[1]["count"], reverse=True):
        accounts.append({
            "accountId": aid,
            # this is a per-account count of
            # ResourcesTable rows with routedVia == "default" (a RESOURCE
            # tally, one increment per resource row above), not a ticket
            # count. Renamed from the misleading "ticketCount".
            "resourceCount": data["count"],
            "firstSeen": data["firstSeen"],
        })

    # Read suggestions from ConfigTable (populated by sync Lambda)
    suggestions = []
    try:
        suggestion_resp = _config_table().scan(
            FilterExpression="begins_with(pk, :prefix)",
            ExpressionAttributeValues={":prefix": "ROUTING_SUGGESTION#"},
        )
        for item in suggestion_resp.get("Items", []):
            suggestions.append({
                "accountId": item.get("account_id", ""),
                "suggestedTarget": item.get("suggested_target", ""),
                "reason": item.get("reason", ""),
            })
    except ClientError:
        logger.exception("Failed to read routing suggestions")

    return _success(200, {
        # this endpoint is the per-account
        # RESOURCE breakdown for the "which accounts to map" workflow — it is
        # NOT the headline orphan count. The headline TICKET count is served by
        # GET /api/config/routing/orphan-status (orphan_handlers.handle_orphan_status),
        # which the dashboard card/banner consume. The top-level sum here is a
        # count of default-routed RESOURCE rows; renamed from the ticket-implying
        # "orphanCount".
        "defaultRoutedResourceCount": sum(d["count"] for d in orphan_accounts.values()),
        "accounts": accounts[:50],
        "suggestions": suggestions,
    })