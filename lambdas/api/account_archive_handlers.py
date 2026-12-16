"""Accounts that left the AWS Organization: preview, archive, restore.

GET  /api/accounts/departed  departed accounts not yet archived + the archive
POST /api/accounts/archive   {"accountIds": [...]} or {"all": true}
POST /api/accounts/restore   {"accountIds": [...]}

Archiving hides an account's resources from campaigns, per-account views,
routing coverage and ticketing (see resolve_core.account_archive). Only
accounts Organizations doesn't list as ACTIVE can be archived. POSTs need
the Admins group (handler RBAC).
"""
from __future__ import annotations

import logging
from typing import Any, Dict, List

import boto3
from botocore.exceptions import ClientError

try:
    from lambdas.api import dashboard_handlers as dh  # pragma: no cover
except ImportError:  # Lambda runtime layout
    import dashboard_handlers as dh

from resolve_core import account_archive as aa

logger = logging.getLogger(__name__)

_orgs = boto3.client("organizations")
_MAX_IDS = 1000


def _actor(event: dict) -> str:
    auth = (event.get("requestContext") or {}).get("authorizer") or {}
    return str(auth.get("userId") or auth.get("principalId") or "unknown")[:256]


def _org_or_none():
    try:
        return aa.org_accounts(_orgs), None
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "") or "organizations_error"
        logger.info("Organizations unavailable for departed accounts (%s)", code)
        return None, code


def _data():
    table = dh._stats_table()
    return aa.data_accounts(table) if table is not None else {}


def handle_departed_get(event, context):
    org, org_error = _org_or_none()
    try:
        data = _data()
        records = aa.load_records(dh._config_table())
    except ClientError:
        logger.exception("Failed to read departed accounts")
        return dh._error(500, "SYS_INTERNAL_ERROR", "Failed to read accounts.")

    departed: List[dict] = []
    if org:   # an empty or failed listing can't tell us who left
        archived_ids = [a for a, r in records.items() if r["state"] != aa.RESTORED]
        departed = aa.find_departed(org, data, archived_ids)
        for d in departed:
            d["restored"] = d["accountId"] in records
    archived = []
    for acct, r in records.items():
        if r["state"] == aa.RESTORED:
            continue
        archived.append({**{k: v for k, v in r.items() if k not in ("restoredAt", "restoredBy")},
                         **data.get(acct, {"campaigns": 0, "resources": 0})})
    archived.sort(key=lambda r: (r["archivedAt"], r["accountId"]), reverse=True)

    names = dh._get_account_names(sorted({r["accountId"] for r in departed + archived}))
    for r in departed + archived:
        r["name"] = names.get(r["accountId"], "")
    return dh._success(200, {
        "orgAvailable": bool(org),
        "orgError": org_error if org is None else ("empty" if not org else None),
        "orgAccounts": len(org or {}),
        "autoCap": aa.auto_cap(org or {}),
        "departed": departed,
        "archived": archived,
    })


def _ids(body: Dict[str, Any]):
    ids = body.get("accountIds")
    if not isinstance(ids, list) or not ids or len(ids) > _MAX_IDS:
        return None
    if not all(aa.valid_account(a) for a in ids):
        return None
    return sorted(set(ids))


def handle_archive(event, context):
    body = dh._parse_body(event)
    if body is None:
        return dh._error(400, "INVALID_REQUEST", "Request body must be valid JSON.")
    archive_all = body.get("all") is True
    ids = None if archive_all else _ids(body)
    if not archive_all and ids is None:
        return dh._error(400, "INVALID_PARAM",
                         f"Give all: true, or accountIds: 1-{_MAX_IDS} 12-digit account IDs.")

    org, org_error = _org_or_none()
    if not org:
        return dh._error(409, "ORG_UNAVAILABLE",
                         "Can't list AWS Organizations accounts, so departed accounts can't be confirmed.",
                         reason=org_error or "empty")
    try:
        records = aa.load_records(dh._config_table())
        archived_ids = [a for a, r in records.items() if r["state"] != aa.RESTORED]
        departed = aa.find_departed(org, _data(), archived_ids)
    except ClientError:
        logger.exception("Failed to read accounts for archive")
        return dh._error(500, "SYS_INTERNAL_ERROR", "Failed to read accounts.")

    by_id = {d["accountId"]: d for d in departed}
    if archive_all:
        # A restored account was kept visible on purpose: only its own
        # Archive action archives it again, never the bulk one.
        targets = [d for d in departed if d["accountId"] not in records]
    else:
        targets = [by_id[a] for a in ids if a in by_id]
        refused = [a for a in ids if a not in by_id and a not in archived_ids]
        if refused:
            return dh._error(400, "NOT_DEPARTED",
                             "Only accounts that have left the organization can be archived: "
                             + ", ".join(refused[:10]) + ("…" if len(refused) > 10 else ""))
    result = aa.archive(dh._config_table(), targets, _actor(event), aa.REASON_LEFT,
                        dh._now_iso(), override_restored=True)
    dh._clear_archive_cache()
    logger.info("Accounts archived from the dashboard — %s", result)
    return dh._success(200, result)


def handle_restore(event, context):
    body = dh._parse_body(event)
    if body is None:
        return dh._error(400, "INVALID_REQUEST", "Request body must be valid JSON.")
    ids = _ids(body)
    if ids is None:
        return dh._error(400, "INVALID_PARAM", f"accountIds: 1-{_MAX_IDS} 12-digit account IDs.")
    result = aa.restore(dh._config_table(), ids, _actor(event), dh._now_iso())
    dh._clear_archive_cache()
    logger.info("Accounts restored from the dashboard — %s", result)
    return dh._success(200, result)
