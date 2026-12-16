"""Keep account display names in step with AWS Organizations.

Names live on ``ROUTING#<account>`` config items (``account_name``), the
same place routing reads them from for ticket titles and the dashboard.
An account with no mapping gets a name-only item: it has no routing
target, so routing falls through to the default (see routing.py).

Only ``account_name``/``account_id`` are ever written, with UpdateItem, so
existing routing targets are never touched. Accounts that left the
organization are left alone (their mappings may still matter).
"""
from __future__ import annotations

import logging
import re
from typing import Any, Dict

from botocore.exceptions import ClientError

logger = logging.getLogger(__name__)

_ACCOUNT_RE = re.compile(r"^\d{12}$")
_MAX_NAME = 128          # resolve_core.routing._MAX_ACCOUNT_NAME_LEN
_PREFIX = "ROUTING#"


def _org_names(orgs_client: Any) -> Dict[str, str]:
    names: Dict[str, str] = {}
    for page in orgs_client.get_paginator("list_accounts").paginate():
        for a in page.get("Accounts", []):
            acct, name = a.get("Id", ""), (a.get("Name") or "").strip()[:_MAX_NAME]
            if _ACCOUNT_RE.match(acct) and name:
                names[acct] = name
    return names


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
