"""POST /api/routing/coverage/recheck re-routes stale failures with today's config."""
import importlib.util
import json
import os
import sys

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lambdas/shared/python"))
moto = pytest.importorskip("moto")
import boto3  # noqa: E402

GROUP = "6d92f3fddb8598105c7984a214961915"


@pytest.fixture()
def env(monkeypatch):
    for k, v in {"AWS_DEFAULT_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "t", "AWS_SECRET_ACCESS_KEY": "t"}.items():
        monkeypatch.setenv(k, v)
    with moto.mock_aws():
        d = boto3.resource("dynamodb", region_name="us-east-1")
        s = lambda n: {"AttributeName": n, "AttributeType": "S"}
        res = d.create_table(TableName="compass-resources", BillingMode="PAY_PER_REQUEST",
                             KeySchema=[{"AttributeName": "campaignId", "KeyType": "HASH"},
                                        {"AttributeName": "trackingKey", "KeyType": "RANGE"}],
                             AttributeDefinitions=[s("campaignId"), s("trackingKey")])
        camps = d.create_table(TableName="compass-campaigns", BillingMode="PAY_PER_REQUEST",
                               KeySchema=[{"AttributeName": "campaignId", "KeyType": "HASH"}],
                               AttributeDefinitions=[s("campaignId")])
        cfg = d.create_table(TableName="compass-config", BillingMode="PAY_PER_REQUEST",
                             KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}], AttributeDefinitions=[s("pk")])
        def row(cid, acct, i, **kw):
            res.put_item(Item={"campaignId": cid, "trackingKey": f"{cid}-{acct}-{i}", "accountId": acct, **kw})
        for i in range(3):
            row("EC2:OLD", "111111111111", i, routedVia="error", routingError="No routing rule matched")
        row("EC2:OLD", "222222222222", 0, routedVia="account")                  # already routed
        row("RDS:HELD", "333333333333", 0)                                       # held back
        # One account, one campaign: an earlier sent event failed, a later one was held back.
        row("LAMBDA:MIXED", "444444444444", 0, routedVia="error", routingError="No routing rule matched")
        row("LAMBDA:MIXED", "444444444444", 1)
        camps.put_item(Item={"campaignId": "EC2:OLD", "dispatched": True, "status": "ACTIVE"})
        camps.put_item(Item={"campaignId": "RDS:HELD", "dispatched": False, "status": "FILTERED"})
        camps.put_item(Item={"campaignId": "LAMBDA:MIXED", "dispatched": False, "status": "ACTIVE"})
        spec = importlib.util.spec_from_file_location("cov_rc", os.path.join(ROOT, "lambdas/api/coverage_handlers.py"))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        yield m, res, cfg


def _routed(res):
    return {i["trackingKey"]: i.get("routedVia") for i in res.scan()["Items"]}


def test_recheck_reroutes_with_todays_default(env):
    m, res, cfg = env
    cfg.put_item(Item={"pk": "ROUTING_DEFAULT", "snow_assignment_group_id": GROUP, "snow_record_type": "incident"})
    b = json.loads(m.handle_recheck_routing({}, None)["body"])
    assert b == {"checked": 4, "rerouted": 4, "stillFailing": 0, "byRoute": {"default": 4}, "partial": False}
    rv = _routed(res)
    assert [rv[f"EC2:OLD-111111111111-{i}"] for i in range(3)] == ["default"] * 3
    assert rv["EC2:OLD-222222222222-0"] == "account" and rv["RDS:HELD-333333333333-0"] is None   # untouched
    assert rv["LAMBDA:MIXED-444444444444-0"] == "default"
    assert rv["LAMBDA:MIXED-444444444444-1"] is None          # held-back row of the same account untouched
    assert all("routingError" not in i for i in res.scan()["Items"] if i.get("routedVia") == "default")
    cov = json.loads(m.handle_routing_coverage({}, None)["body"])
    assert cov["breakdown"]["failed"] == 0 and cov["breakdown"]["heldBack"] == 2


def test_recheck_leaves_failures_when_still_no_target(env):
    m, res, _ = env
    b = json.loads(m.handle_recheck_routing({}, None)["body"])
    assert b["rerouted"] == 0 and b["stillFailing"] == 4
    assert _routed(res)["EC2:OLD-111111111111-0"] == "error"
