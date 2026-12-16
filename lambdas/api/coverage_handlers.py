"""Routing coverage API handlers.

Implements 2 endpoints for routing coverage metrics:
  GET /api/routing/coverage             — Aggregated routing coverage breakdown
  GET /api/routing/coverage/unroutable  — List of unroutable resources
  GET /api/metrics/routing-coverage     — Alias for coverage endpoint (CDK route)
"""
from __future__ import annotations

import json
import logging
import os
import time

import boto3
from botocore.exceptions import ClientError

try:
    from resolve_core import account_archive
    from resolve_core.dispatch import is_held_back
except ImportError:  # pragma: no cover — test path fallback
    from lambdas.shared.python.resolve_core import account_archive
    from lambdas.shared.python.resolve_core.dispatch import is_held_back

logger = logging.getLogger(__name__)

RESOURCES_TABLE = os.environ.get("RESOURCES_TABLE", "compass-resources")
CAMPAIGNS_TABLE = os.environ.get("CAMPAIGNS_TABLE", "compass-campaigns")
CONFIG_TABLE = os.environ.get("CONFIG_TABLE", "compass-config")
CORS_ORIGIN = os.environ.get("CORS_ALLOW_ORIGIN", "*")

CORS_HEADERS = {
    "Access-Control-Allow-Origin": CORS_ORIGIN,
    "Access-Control-Allow-Headers": "Content-Type, x-api-key, Authorization",
    "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS",
}

# Scans are bounded by wall-clock time (not a fixed page count) so results
# stay correct for large tables while still finishing inside the API
# Lambda's timeout. If the budget is hit, responses carry partial=True.
_SCAN_TIME_BUDGET_S = 20.0
_UNROUTABLE_LIMIT = 100

_dynamodb = boto3.resource("dynamodb")


def _resources_table():
    return _dynamodb.Table(RESOURCES_TABLE)


def _campaigns_table():
    return _dynamodb.Table(CAMPAIGNS_TABLE)


def _config_table():
    return _dynamodb.Table(CONFIG_TABLE)


def _success(status_code: int, body) -> dict:
    return {
        "statusCode": status_code,
        "headers": {**CORS_HEADERS, "Content-Type": "application/json"},
        "body": json.dumps(body) if body is not None else "null",
    }


def _error(status_code: int, code: str, message: str) -> dict:
    return {
        "statusCode": status_code,
        "headers": {**CORS_HEADERS, "Content-Type": "application/json"},
        "body": json.dumps({"error": {"code": code, "message": message}}),
    }


# ===================================================================
# GET /api/routing/coverage
# ===================================================================

_ROUTED = ("resourceTag", "accountTag", "account", "service", "default")


def _held_back_campaigns() -> dict:
    """campaignId -> dispatchMode for campaigns the dispatch rules held back.

    The Processor stops before routing a held-back event, so its resources
    have no routedVia. They weren't sent, which isn't a routing failure.
    """
    held = {}
    kw = {"ProjectionExpression": "campaignId, dispatched, #s, dispatchMode",
          "ExpressionAttributeNames": {"#s": "status"}}
    while True:
        try:
            resp = _campaigns_table().scan(**kw)
        except ClientError:   # degrade to the old counting rather than fail the page
            logger.exception("Campaign scan failed; held-back resources count as unrouted")
            return {}
        for c in resp.get("Items", []):
            if is_held_back(c):
                held[c.get("campaignId", "")] = c.get("dispatchMode", "")
        if "LastEvaluatedKey" not in resp:
            return held
        kw["ExclusiveStartKey"] = resp["LastEvaluatedKey"]


def _archived() -> frozenset:
    """Archived accounts (left the organization): left out of coverage."""
    try:
        return frozenset(account_archive.load_archived(_config_table()))
    except Exception:  # never let the archive break a page
        logger.exception("Failed to read archived accounts; none excluded")
        return frozenset()


def _is_held_back(item: dict, held: dict) -> bool:
    return item.get("routedVia") not in _ROUTED and item.get("routedVia") != "error" \
        and item.get("campaignId", "") in held


def handle_routing_coverage(event, context):
    """Scan ResourcesTable and aggregate routedVia field values.

    Resources of held-back campaigns (Alert Approvals whitelist or another
    dispatch filter) are counted as heldBack, not failed, and coverage is
    the share of *sent* resources that routed.
    """
    breakdown = {
        "resourceTag": 0,
        "accountTag": 0,
        "account": 0,
        "service": 0,
        "default": 0,
        "failed": 0,
        "heldBack": 0,
    }
    total = 0
    partial = False
    held_campaigns = set()

    try:
        held = _held_back_campaigns()
        archived = _archived()
        scan_kwargs = {
            "ProjectionExpression": "routedVia, campaignId, accountId",
        }
        deadline = time.monotonic() + _SCAN_TIME_BUDGET_S
        while True:
            resp = _resources_table().scan(**scan_kwargs)
            for item in resp.get("Items", []):
                if item.get("accountId") in archived:
                    continue
                total += 1
                routed_via = item.get("routedVia")
                if routed_via in _ROUTED:
                    breakdown[routed_via] += 1
                elif _is_held_back(item, held):
                    breakdown["heldBack"] += 1
                    held_campaigns.add(item.get("campaignId", ""))
                else:
                    # error, missing, null → failed
                    breakdown["failed"] += 1

            if "LastEvaluatedKey" not in resp:
                break
            if time.monotonic() >= deadline:
                partial = True
                logger.warning("Routing coverage scan hit time budget — total_so_far=%d", total)
                break
            scan_kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]

    except ClientError:
        logger.exception("DynamoDB scan failed for routing coverage")
        return _error(500, "SYS_INTERNAL_ERROR", "An internal error occurred.")

    if total == 0:
        return _success(200, {
            "coveragePercent": 0,
            "totalResources": 0,
            "routedResources": 0,
            "sentResources": 0,
            "heldBackCampaigns": 0,
            "breakdown": breakdown,
            "message": "No resources tracked yet. Ingest Health events to see routing coverage.",
            "partial": partial,
        })

    sent = total - breakdown["heldBack"]
    routed = sent - breakdown["failed"]
    coverage_pct = round((routed / sent) * 100, 1) if sent else 0

    return _success(200, {
        "coveragePercent": coverage_pct,
        "totalResources": total,
        "routedResources": routed,
        "sentResources": sent,
        "heldBackCampaigns": len(held_campaigns),
        "breakdown": breakdown,
        "message": None,
        "partial": partial,
    })


# ===================================================================
# GET /api/routing/coverage/unroutable
# ===================================================================

def handle_unroutable(event, context):
    """Scan ResourcesTable for resources with routedVia=error or missing.

    Resources of held-back campaigns are not unroutable; they're counted
    separately as heldBackCount.
    """
    resources = []
    total_unroutable = 0
    held_count = 0
    partial = False

    try:
        held = _held_back_campaigns()
        archived = _archived()
        scan_kwargs = {
            "ProjectionExpression": "campaignId, trackingKey, entityValue, accountId, routedVia, routingError",
        }
        deadline = time.monotonic() + _SCAN_TIME_BUDGET_S
        while True:
            resp = _resources_table().scan(**scan_kwargs)
            for item in resp.get("Items", []):
                if item.get("accountId") in archived:
                    continue
                routed_via = item.get("routedVia")
                if _is_held_back(item, held):
                    held_count += 1
                elif routed_via not in _ROUTED:
                    total_unroutable += 1
                    if len(resources) < _UNROUTABLE_LIMIT:
                        resources.append({
                            "resourceArn": _resource_label(item),
                            "accountId": item.get("accountId", ""),
                            "campaignId": item.get("campaignId", ""),
                            "reason": item.get("routingError") or _default_reason(item),
                            "service": _extract_service(item.get("campaignId", "")),
                        })

            if "LastEvaluatedKey" not in resp:
                break
            if time.monotonic() >= deadline:
                partial = True
                logger.warning("Unroutable scan hit time budget — total_so_far=%d", total_unroutable)
                break
            scan_kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]

    except ClientError:
        logger.exception("DynamoDB scan failed for unroutable resources")
        return _error(500, "SYS_INTERNAL_ERROR", "An internal error occurred.")

    return _success(200, {
        "unroutableCount": total_unroutable,
        "heldBackCount": held_count,
        "resources": resources,
        "partial": partial,
    })


def _resource_label(item: dict) -> str:
    """Display value for the Resource ARN column.

    Account-level rows (account notifications with no specific resource)
    have tracking key ``ACCOUNT#<id>`` and no entityValue; show that plainly
    instead of leaking the internal key.
    """
    entity = item.get("entityValue")
    if isinstance(entity, str) and entity:
        return entity
    tracking_key = item.get("trackingKey", "") or ""
    if tracking_key.startswith("ACCOUNT#"):
        return "(account-level)"
    return tracking_key


def _default_reason(item: dict) -> str:
    """Generate a default reason string for unroutable resources."""
    account_id = item.get("accountId", "unknown")
    return f"No routing rule matched for account {account_id}"


def _extract_service(campaign_id: str) -> str:
    """Extract the service name from a campaignId.

    PLE campaigns use ``SERVICE:eventTypeCode``; every other campaign is keyed
    by its Health event ARN (``arn:aws:health:<region>::event/<SERVICE>/...``),
    where the first ``:``-segment is just ``arn``.
    """
    if not isinstance(campaign_id, str):
        return ""
    if campaign_id.startswith("arn:"):
        _, sep, rest = campaign_id.partition(":event/")
        return rest.split("/", 1)[0].upper() if sep and rest else ""
    if ":" in campaign_id:
        return campaign_id.split(":")[0].upper()
    return ""


# ===================================================================
# POST /api/routing/coverage/recheck
# ===================================================================

def handle_recheck_routing(event, context):
    """Re-run routing for sent-but-unrouted resources with today's config.

    Resources keep the routing result from when their event was processed.
    Ones recorded before routing was configured stay "failed" until their
    campaign is dispatched again, which a held-back type never is. This
    re-resolves each (campaign, account) with the same resolve_routing() the
    Processor uses and updates routedVia where a target now exists.

    Labels only: no ticket is created and nothing is sent to the ITSM
    (Alert Approvals "Send now" does that). Account and resource tags aren't
    stored, so tag routing isn't re-evaluated; such rows fall through to the
    account, service and default mappings.
    """
    from resolve_core.routing import derive_routed_via, resolve_routing

    held = _held_back_campaigns()
    archived = _archived()
    pairs: dict = {}
    partial = False
    deadline = time.monotonic() + _SCAN_TIME_BUDGET_S
    try:
        kw = {"ProjectionExpression": "campaignId, trackingKey, accountId, routedVia"}
        while True:
            resp = _resources_table().scan(**kw)
            for item in resp.get("Items", []):
                if (item.get("routedVia") in _ROUTED or _is_held_back(item, held)
                        or item.get("accountId") in archived):
                    continue
                # Exact rows: a campaign can hold one account's sent (failed)
                # rows and later held-back rows; only the former are re-checked.
                key = (item.get("campaignId", ""), item.get("accountId", ""))
                pairs.setdefault(key, []).append(item["trackingKey"])
            if "LastEvaluatedKey" not in resp:
                break
            if time.monotonic() >= deadline:
                partial = True
                break
            kw["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
    except ClientError:
        logger.exception("Resource scan failed for routing re-check")
        return _error(500, "SYS_INTERNAL_ERROR", "An internal error occurred.")

    cache: dict = {}

    def cfg(pk):
        if pk not in cache:
            cache[pk] = _config_table().get_item(Key={"pk": pk}).get("Item")
        return cache[pk]

    now = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    checked = rerouted = still = 0
    by_via: dict = {}
    deadline = time.monotonic() + _SCAN_TIME_BUDGET_S
    try:
        strategy = cfg("ROUTING_STRATEGY")
        table = _resources_table()
        for (campaign_id, account_id), tracking_keys in sorted(pairs.items()):
            if time.monotonic() >= deadline:
                partial = True
                break
            count = len(tracking_keys)
            checked += count
            service = _extract_service(campaign_id)
            keys = ("ROUTING_STRATEGY", "ROUTING_DEFAULT", f"ROUTING#{account_id}", f"SERVICE_ROUTING#{service}")
            config_cache = {k: v for k in keys if (v := cfg(k))}
            result = resolve_routing({"affectedAccount": account_id, "service": service},
                                     {"account": account_id}, {}, [], config_cache)
            if not result.get("platforms"):
                still += count
                continue
            routed_via = derive_routed_via(result, strategy)
            for tk in tracking_keys:
                table.update_item(
                    Key={"campaignId": campaign_id, "trackingKey": tk},
                    UpdateExpression="SET routedVia = :rv, updatedAt = :ua REMOVE routingError",
                    ConditionExpression="attribute_exists(campaignId)",
                    ExpressionAttributeValues={":rv": routed_via, ":ua": now},
                )
            rerouted += count
            by_via[routed_via] = by_via.get(routed_via, 0) + count
    except ClientError:
        logger.exception("Config read failed for routing re-check")
        return _error(500, "SYS_INTERNAL_ERROR", "An internal error occurred.")

    logger.info("Routing re-check — checked=%d rerouted=%d still_failing=%d partial=%s",
                checked, rerouted, still, partial)
    return _success(200, {"checked": checked, "rerouted": rerouted, "stillFailing": still,
                          "byRoute": by_via, "partial": partial})
