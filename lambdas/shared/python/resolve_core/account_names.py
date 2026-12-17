"""Keep account display names in step with AWS Organizations.

Names live on ``ROUTING#<account>`` config items (``account_name``), the
same place routing reads them from for ticket titles and the dashboard.
An account with no mapping gets a name-only item: it has no routing
target, so routing falls through to the default (see routing.py).

Only ``account_name``/``account_id`` are ever written, with UpdateItem, so
existing routing targets are never touched. Accounts that left the
organization are left alone (their mappings may still matter).

``sync_account_owners`` does the same for each account's owner and
description tags (shown on Campaigns > By Account).
"""
from __future__ import annotations

import logging
import time
from typing import Any, Dict, List, Tuple

from botocore.exceptions import ClientError

from resolve_core.accounts import list_org_accounts

logger = logging.getLogger(__name__)

_MAX_NAME = 128          # resolve_core.routing._MAX_ACCOUNT_NAME_LEN
_PREFIX = "ROUTING#"


def _org_names(orgs_client: Any) -> Dict[str, str]:
    return {a["id"]: a["name"][:_MAX_NAME] for a in list_org_accounts(orgs_client) if a["name"]}


def _current_names(config_table: Any) -> Dict[str, str]:
    current: Dict[str, str] = {}
    kw: Dict[str, Any] = {
        "FilterExpression": "begins_with(pk, :p)",
        "ExpressionAttributeValues": {":p": _PREFIX},
        "ProjectionExpression": "pk, account_name",
    }
    while True:
        resp = config_table.scan(**kw)
        for it in resp.get("Items", []):
            current[it["pk"][len(_PREFIX):]] = it.get("account_name") or ""
        if "LastEvaluatedKey" not in resp:
            return current
        kw["ExclusiveStartKey"] = resp["LastEvaluatedKey"]


def sync_account_names(orgs_client: Any, config_table: Any, now: str) -> Dict[str, Any]:
    """Write changed / missing names. Returns counts; never raises ClientError."""
    try:
        org = _org_names(orgs_client)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        # Expected outside the management / delegated-admin account.
        logger.info("Account name sync skipped — Organizations unavailable (%s)", code)
        return {"status": "skipped", "reason": code or "organizations_error"}
    try:
        current = _current_names(config_table)
    except ClientError:
        logger.exception("Account name sync failed reading config")
        return {"status": "failed", "reason": "config_read"}

    added = renamed = failed = 0
    for acct, name in sorted(org.items()):
        have = current.get(acct)
        if have == name:
            continue
        try:
            config_table.update_item(
                Key={"pk": f"{_PREFIX}{acct}"},
                UpdateExpression="SET account_name = :n, account_id = :a, name_synced_at = :u",
                ExpressionAttributeValues={":n": name, ":a": acct, ":u": now},
            )
        except ClientError:
            failed += 1
            continue
        if have is None:
            added += 1
        else:
            renamed += 1
    result = {"status": "completed", "orgAccounts": len(org), "added": added,
              "renamed": renamed, "failed": failed}
    logger.info("Account name sync — %s", result)
    return result


# ---------------------------------------------------------------- owners

_MAX_TAG = 256
_OWNER_BUDGET_S = 300.0   # ~385 accounts took 170 s in prod; the rest carry over


def pick_owner_tags(tags: List[dict]) -> Tuple[str, str]:
    """(owner, description) from an account's Organizations tags.

    Owner: a key containing "owner", preferring one that also says "email"
    or holds an address (e.g. ``curtin:primary-contact-owner-email``).
    Description: a key containing "description" (``curtin:description``).
    """
    owners, desc = [], ""
    for t in tags or []:
        key, value = str(t.get("Key", "")), str(t.get("Value", "")).strip()
        if not value:
            continue
        low = key.lower()
        if "owner" in low:
            rank = (0 if "email" in low else 1, 0 if "@" in value else 1, low)
            owners.append((rank, value))
        elif "description" in low and not desc:
            desc = value
    owner = min(owners)[1] if owners else ""
    return owner[:_MAX_TAG], desc[:_MAX_TAG]


def _owner_state(config_table: Any) -> Dict[str, dict]:
    state: Dict[str, dict] = {}
    kw: Dict[str, Any] = {
        "FilterExpression": "begins_with(pk, :p)",
        "ExpressionAttributeValues": {":p": _PREFIX},
        "ProjectionExpression": "pk, #o, account_description, owner_synced_at",
        "ExpressionAttributeNames": {"#o": "owner"},   # OWNER is a reserved word
    }
    while True:
        resp = config_table.scan(**kw)
        for it in resp.get("Items", []):
            state[it["pk"][len(_PREFIX):]] = it
        if "LastEvaluatedKey" not in resp:
            return state
        kw["ExclusiveStartKey"] = resp["LastEvaluatedKey"]


def _tags(orgs_client: Any, account_id: str) -> List[dict]:
    out, kw = [], {"ResourceId": account_id}
    while True:
        r = orgs_client.list_tags_for_resource(**kw)
        out += r.get("Tags", [])
        if not r.get("NextToken"):
            return out
        kw["NextToken"] = r["NextToken"]


def sync_account_owners(orgs_client: Any, config_table: Any, now: str,
                        budget_s: float = _OWNER_BUDGET_S) -> Dict[str, Any]:
    """Copy owner / description tags onto ROUTING# items. Never raises ClientError.

    Active accounts, least recently checked first, until the time budget
    runs out; the next run carries on. Only owner, account_description and
    owner_synced_at are written.
    """
    try:
        org = [a["id"] for a in list_org_accounts(orgs_client) if (a.get("status") or "ACTIVE") == "ACTIVE"]
        state = _owner_state(config_table)
    except ClientError as exc:
        code = exc.response.get("Error", {}).get("Code", "")
        logger.info("Account owner sync skipped (%s)", code)
        return {"status": "skipped", "reason": code or "error"}
    org.sort(key=lambda a: (state.get(a, {}).get("owner_synced_at") or "", a))
    deadline = time.monotonic() + budget_s
    checked = changed = failed = 0
    for acct in org:
        if time.monotonic() > deadline:
            break
        have = state.get(acct, {})
        try:
            owner, desc = pick_owner_tags(_tags(orgs_client, acct))
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "")
            if code == "AccessDeniedException":
                logger.info("Account owner sync skipped — no organizations:ListTagsForResource")
                return {"status": "skipped", "reason": code}
            failed += 1
            continue
        sets, removes, values = ["owner_synced_at = :u", "account_id = :a"], [], {":u": now, ":a": acct}
        names: Dict[str, str] = {}
        for attr, ref, val in (("owner", "#o", owner), ("account_description", "#d", desc)):
            if val:
                sets.append(f"{ref} = :{attr}")
                values[f":{attr}"] = val
                names[ref] = attr
            elif have.get(attr):
                removes.append(ref)
                names[ref] = attr
        expr = "SET " + ", ".join(sets) + (" REMOVE " + ", ".join(removes) if removes else "")
        kw: Dict[str, Any] = {"ExpressionAttributeNames": names} if names else {}   # unused names are rejected
        try:
            config_table.update_item(Key={"pk": f"{_PREFIX}{acct}"}, UpdateExpression=expr,
                                     ExpressionAttributeValues=values, **kw)
        except ClientError:
            logger.exception("Account owner write failed for %s", acct)
            failed += 1
            continue
        checked += 1
        if owner != (have.get("owner") or "") or desc != (have.get("account_description") or ""):
            changed += 1
    result = {"status": "completed", "orgAccounts": len(org), "checked": checked,
              "changed": changed, "failed": failed, "remaining": len(org) - checked - failed}
    logger.info("Account owner sync — %s", result)
    return result
