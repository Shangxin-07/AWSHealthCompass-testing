"""GET /api/campaigns: held-back flag, event category and per-campaign accounts (with names)."""
import importlib.util
import json
import os
import sys
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lambdas/shared/python"))
sys.path.insert(0, os.path.join(ROOT, "lambdas/api"))
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

A, B, C = "600000000001", "600000000003", "600000000007"

CAMPAIGNS = [
    {"campaignId": "ACM:1", "service": "ACM", "eventTypeCode": "AWS_ACM_RENEWAL_STATE_CHANGE",
     "eventTypeCategory": "scheduledChange", "status": "ACTIVE", "dispatched": True,
     "affectedAccount": A, "createdAt": "2026-12-02"},
    {"campaignId": "RDS:HELD", "service": "RDS", "eventTypeCode": "AWS_RDS_ENGINE_UPGRADE",
     "eventTypeCategory": "scheduledChange", "status": "FILTERED", "dispatched": False,
     "affectedAccount": B, "createdAt": "2026-12-01"},
    {"campaignId": "EC2:HELD2", "service": "EC2", "eventTypeCode": "AWS_EC2_X",
     "status": "ACTIVE", "dispatched": False, "affectedAccount": C, "createdAt": "2026-11-30"},
    {"campaignId": "OLD:1", "service": "EKS", "eventTypeCode": "AWS_EKS_Y", "status": "ACTIVE",
     "affectedAccount": "not-an-account", "createdAt": "2026-11-01"},
]
STATS = [
    {"campaignId": "ACM:1", "accountId": A, "total": 3},
    {"campaignId": "ACM:1", "accountId": B, "total": 2},
    {"campaignId": "ACM:1", "accountId": C, "total": 0},        # no rows left — not listed
    {"campaignId": "ACM:1", "accountId": "unknown", "total": 1},
    {"campaignId": "RDS:HELD", "accountId": B, "total": 1},
]


@pytest.fixture()
def dh(monkeypatch):
    spec = importlib.util.spec_from_file_location("dh_list_t", os.path.join(ROOT, "lambdas/api/dashboard_handlers.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    camps = MagicMock(**{"scan.return_value": {"Items": CAMPAIGNS}})
    monkeypatch.setattr(m, "_dynamodb", MagicMock(**{"Table.return_value": camps}))
    stats = MagicMock(**{"scan.return_value": {"Items": STATS}})
    monkeypatch.setattr(m, "_stats_table", lambda: stats)
    names = {A: "lt-finance-prod", B: "lt-research-hpc"}
    calls = []
    monkeypatch.setattr(m, "_get_account_names", lambda ids: (calls.append(ids), {i: names[i] for i in ids if i in names})[1])
    return m, stats, calls


def _list(m):
    return {c["campaignId"]: c for c in json.loads(m.handle_campaigns_list({}, None)["body"])}


def test_held_back_and_category(dh):
    m, _, _ = dh
    out = _list(m)
    assert out["ACM:1"]["heldBack"] is False
    assert out["RDS:HELD"]["heldBack"] is True              # FILTERED
    assert out["EC2:HELD2"]["heldBack"] is True             # dispatched=false
    assert out["ACM:1"]["eventTypeCategory"] == "scheduledChange"


def test_accounts_from_stats_with_names(dh):
    m, _, calls = dh
    out = _list(m)
    assert out["ACM:1"]["accounts"] == [A, B]
    assert out["ACM:1"]["accountNames"] == {A: "lt-finance-prod", B: "lt-research-hpc"}
    assert out["RDS:HELD"]["accounts"] == [B]
    assert out["EC2:HELD2"]["accounts"] == [C]              # no stats: affectedAccount
    assert out["EC2:HELD2"]["accountNames"] == {}
    assert out["OLD:1"]["accounts"] == []                   # nothing valid to show
    assert len(calls) == 1                                  # one name lookup for the whole list


def test_stats_scan_failure_falls_back_to_affected_account(dh):
    m, stats, _ = dh
    stats.scan.side_effect = ClientError({"Error": {"Code": "AccessDenied"}}, "Scan")
    out = _list(m)
    assert out["ACM:1"]["accounts"] == [A]
