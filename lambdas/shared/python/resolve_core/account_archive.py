"""Archive accounts that have left the AWS Organization.

Large organisations turn accounts over all the time. Health events for a
closed account stay in Compass forever (named only by ID, never ticketable
in any useful way), so a departed account can be *archived*:

* ``ACCOUNT_ARCHIVE#<id>`` config item: archived_at, archived_by, reason,
  org_status. Nothing else is changed or deleted, so archiving is fully
  reversible.
* Restoring keeps the item with ``state = "restored"`` (restored_at/by), so
  the daily job doesn't archive the account again; the dashboard button can.
* Readers (campaign list, per-account stats, Create Tickets / Send now,
  routing coverage) skip archived accounts.

"Departed" = an account with tracked resources (campaign stats) that
Organizations doesn't list as ACTIVE: missing (closed and removed),
SUSPENDED or PENDING_CLOSURE.

The daily job archives departed accounts automatically, with two guards:
it does nothing if Organizations can't be listed (or lists no accounts),
and it archives at most ``auto_cap(org)`` accounts in one run, so a bad
listing can't archive the estate. The dashboard button has no cap.
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict, Iterable, List, Optional

from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)

PREFIX = "ACCOUNT_ARCHIVE#"
_ACCOUNT_RE = re.compile(r"^\d{12}$")
REASON_LEFT = "left-organization"
AUTO_BY = "daily job"
NOT_IN_ORG = "NOT_IN_ORGANIZATION"
_MAX_TEXT = 256


def valid_account(acct: Any) -> bool:
    return isinstance(acct, str) and bool(_ACCOUNT_RE.match(acct))


def org_accounts(orgs_client: Any) -> Dict[str, str]:
    """account ID -> status (ACTIVE / SUSPENDED / PENDING_CLOSURE). Raises ClientError."""
    out: Dict[str, str] = {}
    for page in orgs_client.get_paginator("list_accounts").paginate():
        for a in page.get("Accounts", []):
            acct = a.get("Id", "")
            if valid_account(acct):
                # Newer API responses carry State; Status is the older field.
                out[acct] = str(a.get("State") or a.get("Status") or "ACTIVE").upper()
    return out


RESTORED = "restored"


def load_archived(config_table: Any) -> Dict[str, dict]:
    """account ID -> archive record (archived accounts only). Raises ClientError."""
    return {a: r for a, r in load_records(config_table).items() if r["state"] != RESTORED}


def load_records(config_table: Any) -> Dict[str, dict]:
    """account ID -> record, archived or restored. Raises ClientError."""
    out: Dict[str, dict] = {}
    kw: Dict[str, Any] = {
        "FilterExpression": "begins_with(pk, :p)",
        "ExpressionAttributeValues": {":p": PREFIX},
    }
    while True:
        resp = config_table.scan(**kw)
        for it in resp.get("Items", []):
            pk = it.get("pk") or ""
            acct = pk[len(PREFIX):]
            if pk.startswith(PREFIX) and valid_account(acct):
                out[acct] = {
                    "accountId": acct,
                    "state": it.get("state") or "archived",
                    "restoredAt": it.get("restored_at", ""),
                    "restoredBy": it.get("restored_by", ""),
                    "archivedAt": it.get("archived_at", ""),
                    "archivedBy": it.get("archived_by", ""),
                    "reason": it.get("reason", ""),
                    "orgStatus": it.get("org_status", ""),
                }
        if "LastEvaluatedKey" not in resp:
            return out
        kw["ExclusiveStartKey"] = resp["LastEvaluatedKey"]


def is_archived(config_table: Any, account_id: str) -> bool:
    """One account, for ingestion (Processor / Reconciliation) before publishing.

    False when the read fails: a closed account's ticket is less harmful
    than a dropped Health event for a live one.
    """
    if not valid_account(account_id):
        return False
    try:
        item = config_table.get_item(Key={"pk": f"{PREFIX}{account_id}"}).get("Item")
    except ClientError:
        logger.exception("Archive lookup failed for %s; treated as live", account_id)
        return False
    return bool(item) and (item.get("state") or "archived") != RESTORED


def data_accounts(stats_table: Any) -> Dict[str, dict]:
    """account ID -> {campaigns, resources} for accounts with tracked resources."""
    out: Dict[str, dict] = {}
    kw: Dict[str, Any] = {"ProjectionExpression": "accountId, #t",
                          "ExpressionAttributeNames": {"#t": "total"}}
    while True:
        resp = stats_table.scan(**kw)
        for it in resp.get("Items", []):
            acct = it.get("accountId", "")
            n = int(it.get("total", 0) or 0)
            if valid_account(acct) and n > 0:
                d = out.setdefault(acct, {"campaigns": 0, "resources": 0})
                d["campaigns"] += 1
                d["resources"] += n
        if "LastEvaluatedKey" not in resp:
            return out
        kw["ExclusiveStartKey"] = resp["LastEvaluatedKey"]


def find_departed(org: Dict[str, str], data: Dict[str, dict],
                  archived: Iterable[str]) -> List[dict]:
    """Accounts with data, not ACTIVE in the organization, not yet archived."""
    done = set(archived)
    out = []
    for acct in sorted(data):
        status = org.get(acct, NOT_IN_ORG)
        if status != "ACTIVE" and acct not in done:
            out.append({"accountId": acct, "orgStatus": status, **data[acct]})
    return out


def auto_cap(org: Dict[str, str]) -> int:
    """Most accounts the daily job may archive in one run."""
    return max(10, len(org) // 10)


def archive(config_table: Any, accounts: Iterable[dict], by: str, reason: str,
            now: str, override_restored: bool = False) -> Dict[str, int]:
    """Write archive records; an account already archived is left as it was.

    A restored account is archived again only with override_restored (the
    dashboard button), never by the daily job.
    """
    cond = "attribute_not_exists(pk)"
    names: Dict[str, str] = {}
    values: Dict[str, str] = {}
    if override_restored:
        cond += " OR #st = :restored"
        names, values = {"#st": "state"}, {":restored": RESTORED}
    archived = skipped = failed = 0
    for a in accounts:
        acct = a.get("accountId", "")
        if not valid_account(acct):
            failed += 1
            continue
        kw: Dict[str, Any] = {"ConditionExpression": cond}
        if names:
            kw.update(ExpressionAttributeNames=names, ExpressionAttributeValues=values)
        try:
            config_table.put_item(
                Item={"pk": f"{PREFIX}{acct}", "account_id": acct, "archived_at": now,
                      "archived_by": str(by)[:_MAX_TEXT], "reason": str(reason)[:_MAX_TEXT],
                      "org_status": str(a.get("orgStatus") or "")[:64]},
                **kw,
            )
            archived += 1
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                skipped += 1
            else:
                logger.exception("Failed to archive account %s", acct)
                failed += 1
    return {"archived": archived, "alreadyArchived": skipped, "failed": failed}


def restore(config_table: Any, account_ids: Iterable[str], by: str,
            now: str) -> Dict[str, int]:
    """Un-archive: the account shows again, and the daily job leaves it be."""
    restored = not_archived = failed = 0
    for acct in account_ids:
        if not valid_account(acct):
            failed += 1
            continue
        try:
            config_table.update_item(
                Key={"pk": f"{PREFIX}{acct}"},
                UpdateExpression="SET #st = :r, restored_at = :t, restored_by = :b",
                ConditionExpression="attribute_exists(pk) AND (attribute_not_exists(#st) OR #st <> :r)",
                ExpressionAttributeNames={"#st": "state"},
                ExpressionAttributeValues={":r": RESTORED, ":t": now, ":b": str(by)[:_MAX_TEXT]},
            )
            restored += 1
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                not_archived += 1
            else:
                logger.exception("Failed to restore account %s", acct)
                failed += 1
    return {"restored": restored, "notArchived": not_archived, "failed": failed}


def auto_archive(orgs_client: Any, config_table: Any, stats_table: Optional[Any],
                 now: str) -> Dict[str, Any]:
    """Daily job: archive departed accounts. Never raises ClientError."""
    if stats_table is None:
        return {"status": "skipped", "reason": "no_stats_table"}
    try:
        org = org_accounts(orgs_client)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        logger.info("Account archive skipped — Organizations unavailable (%s)", code)
        return {"status": "skipped", "reason": code or "organizations_error"}
    if not org:
        logger.warning("Account archive skipped — Organizations listed no accounts")
        return {"status": "skipped", "reason": "empty_organization"}
    try:
        # Restored accounts count as done: someone chose to keep them visible.
        departed = find_departed(org, data_accounts(stats_table), load_records(config_table))
    except ClientError:
        logger.exception("Account archive failed reading tables")
        return {"status": "failed", "reason": "table_read"}
    cap = auto_cap(org)
    if len(departed) > cap:
        logger.warning("Account archive capped — %d departed, archiving %d; "
                       "use Configuration to archive the rest", len(departed), cap)
    result = archive(config_table, departed[:cap], AUTO_BY, REASON_LEFT, now)
    result.update({"status": "completed", "departed": len(departed), "cap": cap})
    logger.info("Account archive — %s", result)
    return result
