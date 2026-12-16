"""AWS account IDs and the AWS Organizations account list — one place for both.

Used by the account name sync, the departed-account archive and the
Configuration "Load from Organizations" button.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List

# ASCII digits only (\d also matches other scripts' digits), whole string
# (fullmatch: "$" would let a trailing newline through).
ACCOUNT_ID_RE = re.compile(r"[0-9]{12}")


def valid_account(acct: Any) -> bool:
    """True for a 12-digit AWS account ID string."""
    return isinstance(acct, str) and ACCOUNT_ID_RE.fullmatch(acct) is not None


def list_org_accounts(orgs_client: Any) -> List[Dict[str, str]]:
    """Every account Organizations lists: [{id, name, status}]. Raises ClientError.

    ``status`` is ACTIVE / SUSPENDED / PENDING_CLOSURE (upper case). Newer
    API responses carry ``State``; ``Status`` is the older field. Rows
    without a valid account ID are dropped. Email is never returned.
    """
    out: List[Dict[str, str]] = []
    for page in orgs_client.get_paginator("list_accounts").paginate():
        for a in page.get("Accounts", []):
            acct = a.get("Id", "")
            if valid_account(acct):
                out.append({
                    "id": acct,
                    "name": (a.get("Name") or "").strip(),
                    "status": str(a.get("State") or a.get("Status") or "ACTIVE").upper(),
                })
    return out
