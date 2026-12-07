"""Routing coverage: resources held back by dispatch rules aren't routing failures."""
import importlib.util
import json
import os
import sys
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lambdas/shared/python"))
os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")


@pytest.fixture()
def cov(monkeypatch):
    spec = importlib.util.spec_from_file_location("coverage_t", os.path.join(ROOT, "lambdas/api/coverage_handlers.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    resources = [
        {"campaignId": "EC2:X", "routedVia": "account", "accountId": "1", "entityValue": "a"},
        {"campaignId": "EC2:X", "routedVia": "default", "accountId": "1", "entityValue": "b"},
        {"campaignId": "RDS:HELD", "accountId": "2", "entityValue": "c"},          # held back, no routedVia
        {"campaignId": "RDS:HELD", "accountId": "2", "entityValue": "d"},
        {"campaignId": "LAMBDA:Y", "routedVia": "error", "accountId": "3", "entityValue": "e",
         "routingError": "No routing rule matched for account 3"},
    ]
    campaigns = [{"campaignId": "EC2:X", "dispatched": True, "status": "ACTIVE"},
                 {"campaignId": "RDS:HELD", "dispatched": False, "status": "FILTERED", "dispatchMode": "custom"},
                 {"campaignId": "LAMBDA:Y", "dispatched": True, "status": "ACTIVE"}]
    monkeypatch.setattr(m, "_resources_table", lambda: MagicMock(**{"scan.return_value": {"Items": resources}}))
    ct = MagicMock(**{"scan.return_value": {"Items": campaigns}})
    monkeypatch.setattr(m, "_campaigns_table", lambda: ct)
    return m, ct


def test_coverage_counts_held_back_separately(cov):
    m, _ = cov
    b = json.loads(m.handle_routing_coverage({}, None)["body"])
    assert b["breakdown"]["heldBack"] == 2 and b["breakdown"]["failed"] == 1
    assert b["totalResources"] == 5 and b["sentResources"] == 3 and b["routedResources"] == 2
    assert b["coveragePercent"] == 66.7 and b["heldBackCampaigns"] == 1


def test_unroutable_excludes_held_back(cov):
    m, _ = cov
    b = json.loads(m.handle_unroutable({}, None)["body"])
    assert b["unroutableCount"] == 1 and b["heldBackCount"] == 2
    assert [r["accountId"] for r in b["resources"]] == ["3"]


def test_campaign_scan_failure_falls_back(cov):
    m, ct = cov
    ct.scan.side_effect = ClientError({"Error": {"Code": "AccessDenied"}}, "Scan")
    b = json.loads(m.handle_routing_coverage({}, None)["body"])
    assert b["breakdown"]["failed"] == 3 and b["breakdown"]["heldBack"] == 0
