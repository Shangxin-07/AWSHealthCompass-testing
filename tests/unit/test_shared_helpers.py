"""Shared helpers that replaced copies: account IDs, the Organizations list, held-back, request actor."""
import json
import os
import re
import sys
from collections import Counter
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lambdas/shared/python"))
sys.path.insert(0, os.path.join(ROOT, "lambdas/api"))
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from resolve_core.accounts import list_org_accounts, valid_account  # noqa: E402
from resolve_core.dispatch import is_held_back  # noqa: E402


@pytest.mark.parametrize("value,ok", [
    ("123456789012", True), ("12345678901", False), ("1234567890123", False),
    ("123456789012\n", False),            # "$" alone would accept this
    ("١٢٣٤٥٦٧٨٩٠١٢", False),              # non-ASCII digits match \d
    (123456789012, False), (None, False), ("", False), ("12345678901a", False),
])
def test_valid_account(value, ok):
    assert valid_account(value) is ok


def test_list_org_accounts_pages_status_and_no_email():
    pager = MagicMock()
    pager.paginate.return_value = [
        {"Accounts": [{"Id": "111111111111", "Name": " Audit ", "Status": "ACTIVE", "Email": "x@example.com"}]},
        {"Accounts": [{"Id": "222222222222", "Name": "old", "Status": "ACTIVE", "State": "PENDING_CLOSURE"},
                      {"Id": "bad", "Name": "junk"}, {"Id": "333333333333"}]},
    ]
    out = list_org_accounts(MagicMock(get_paginator=lambda _n: pager))
    assert out == [{"id": "111111111111", "name": "Audit", "status": "ACTIVE"},
                   {"id": "222222222222", "name": "old", "status": "PENDING_CLOSURE"},
                   {"id": "333333333333", "name": "", "status": "ACTIVE"}]
    assert "x@example.com" not in repr(out)


@pytest.mark.parametrize("campaign,held", [
    ({"dispatched": False, "status": "ACTIVE"}, True),
    ({"dispatched": True, "status": "FILTERED"}, True),
    ({"status": "ACTIVE"}, False),          # legacy: no dispatched flag
    ({"dispatched": True, "status": "ACTIVE"}, False),
])
def test_is_held_back(campaign, held):
    assert is_held_back(campaign) is held


def test_actor_is_shared():
    import importlib.util
    spec = importlib.util.spec_from_file_location("dh_actor_t", os.path.join(ROOT, "lambdas/api/dashboard_handlers.py"))
    dh = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(dh)
    ev = {"requestContext": {"authorizer": {"userId": "a.user@example.org", "principalId": "p"}}}
    assert dh._actor(ev) == "a.user@example.org"
    assert dh._actor({"requestContext": {"authorizer": {"principalId": "p"}}}) == "p"
    assert dh._actor({}) == "unknown"
    for f in ("alert_handlers", "snow_defaults_handlers", "status_handlers"):
        src = open(os.path.join(ROOT, f"lambdas/api/{f}.py")).read()
        assert "def _actor" not in src and 'auth.get("userId")' not in src


def test_no_api_route_is_registered_twice():
    """A later registration silently replaced an earlier handler (dead code)."""
    src = open(os.path.join(ROOT, "lambdas/api/handler.py")).read()
    routes = re.findall(r'_ROUTES\[\(("\w+"), ("[^"]+")\)\] = ', src)
    routes += re.findall(r'@_route\(("\w+"), ("[^"]+")\)', src)
    dupes = [r for r, n in Counter(routes).items() if n > 1]
    assert dupes == []


def test_template_b_builds_with_the_account_routing_name():
    """Account-level Jira tickets: _build_metadata_b used `routing` without being given it (NameError)."""
    from resolve_core.ticket_builder import build_template_b
    event = {"service": "IAM", "eventTypeCode": "AWS_IAM_X", "affectedAccount": "111111111111",
             "region": "us-east-1", "startTime": "2027-01-01T00:00:00Z", "campaignId": "IAM:X"}
    ticket = build_template_b(event, {"accountName": "lt-finance-prod"})
    assert "description_adf" in ticket and ticket["summary"]
    assert "111111111111" in json.dumps(ticket["description_adf"])
