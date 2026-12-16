"""Accounts that left the organization: find, archive (button + daily job), restore, and hiding."""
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
moto = pytest.importorskip("moto")
import boto3  # noqa: E402

from resolve_core import account_archive as aa  # noqa: E402

LIVE, GONE, SUSP, QUIET = "111111111111", "222222222222", "333333333333", "444444444444"
NOW = "2026-12-16T02:00:00Z"
ORG = [{"Id": LIVE, "Status": "ACTIVE"}, {"Id": SUSP, "Status": "SUSPENDED"},
       {"Id": QUIET, "Status": "SUSPENDED"}]   # QUIET has no data: never listed
STATS = [
    {"campaignId": "ACM:1", "accountId": LIVE, "total": 3},
    {"campaignId": "ACM:1", "accountId": GONE, "total": 2},
    {"campaignId": "RDS:1", "accountId": GONE, "total": 4},
    {"campaignId": "RDS:1", "accountId": SUSP, "total": 1},
    {"campaignId": "EKS:1", "accountId": GONE, "total": 0},   # nothing left: not counted
]


def orgs(accounts=ORG, error=None):
    pager = MagicMock()
    if error:
        pager.paginate.side_effect = ClientError({"Error": {"Code": error, "Message": "x"}}, "ListAccounts")
    else:
        pager.paginate.return_value = [{"Accounts": accounts}]
    return MagicMock(get_paginator=lambda _n: pager)


@pytest.fixture()
def tables(monkeypatch):
    for k, v in {"AWS_DEFAULT_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "t",
                 "AWS_SECRET_ACCESS_KEY": "t", "AWS_REGION": "us-east-1"}.items():
        monkeypatch.setenv(k, v)
    with moto.mock_aws():
        r = boto3.resource("dynamodb", region_name="us-east-1")
        config = r.create_table(TableName="compass-config", BillingMode="PAY_PER_REQUEST",
                                KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
                                AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}])
        stats = r.create_table(TableName="compass-campaign-stats", BillingMode="PAY_PER_REQUEST",
                               KeySchema=[{"AttributeName": "campaignId", "KeyType": "HASH"},
                                          {"AttributeName": "accountId", "KeyType": "RANGE"}],
                               AttributeDefinitions=[{"AttributeName": "campaignId", "AttributeType": "S"},
                                                     {"AttributeName": "accountId", "AttributeType": "S"}])
        for it in STATS:
            stats.put_item(Item=it)
        config.put_item(Item={"pk": f"ROUTING#{GONE}", "account_name": "old-sandbox"})
        yield config, stats


# ---------------------------------------------------------------- module

def test_find_departed_missing_and_suspended_with_data_only(tables):
    config, stats = tables
    departed = aa.find_departed(aa.org_accounts(orgs()), aa.data_accounts(stats), [])
    assert departed == [
        {"accountId": GONE, "orgStatus": aa.NOT_IN_ORG, "campaigns": 2, "resources": 6},
        {"accountId": SUSP, "orgStatus": "SUSPENDED", "campaigns": 1, "resources": 1},
    ]


def test_state_field_wins_over_status():
    org = aa.org_accounts(orgs([{"Id": LIVE, "Status": "ACTIVE", "State": "PENDING_CLOSURE"}]))
    assert org == {LIVE: "PENDING_CLOSURE"}


def test_auto_archive_then_restore_is_not_rearchived(tables):
    config, stats = tables
    out = aa.auto_archive(orgs(), config, stats, NOW)
    assert out["status"] == "completed" and out["archived"] == 2 and out["departed"] == 2
    recs = aa.load_archived(config)
    assert set(recs) == {GONE, SUSP}
    assert recs[GONE]["archivedBy"] == aa.AUTO_BY and recs[GONE]["reason"] == aa.REASON_LEFT
    assert recs[GONE]["orgStatus"] == aa.NOT_IN_ORG
    # Name mapping untouched.
    assert config.get_item(Key={"pk": f"ROUTING#{GONE}"})["Item"]["account_name"] == "old-sandbox"

    assert aa.restore(config, [GONE, LIVE], "admin", NOW) == {"restored": 1, "notArchived": 1, "failed": 0}
    assert set(aa.load_archived(config)) == {SUSP}
    again = aa.auto_archive(orgs(), config, stats, NOW)
    assert again["archived"] == 0 and again["departed"] == 0       # restored stays restored
    # The button can archive a restored account again.
    assert aa.archive(config, [{"accountId": GONE}], "admin", aa.REASON_LEFT, NOW,
                      override_restored=True)["archived"] == 1
    assert set(aa.load_archived(config)) == {GONE, SUSP}


@pytest.mark.parametrize("client", [orgs(error="AccessDeniedException"), orgs(accounts=[])])
def test_auto_archive_does_nothing_without_an_org_listing(tables, client):
    config, stats = tables
    assert aa.auto_archive(client, config, stats, NOW)["status"] == "skipped"
    assert aa.load_archived(config) == {}


def test_auto_archive_is_capped(tables, monkeypatch):
    config, stats = tables
    monkeypatch.setattr(aa, "auto_cap", lambda org: 1)
    out = aa.auto_archive(orgs(), config, stats, NOW)
    assert out["archived"] == 1 and out["departed"] == 2 and out["cap"] == 1


def test_auto_cap_scales():
    assert aa.auto_cap({}) == 10
    assert aa.auto_cap({str(i): "ACTIVE" for i in range(400)}) == 40


# ---------------------------------------------------------------- API

@pytest.fixture()
def api(tables, monkeypatch):
    config, stats = tables
    monkeypatch.setenv("STATS_TABLE", "compass-campaign-stats")
    monkeypatch.setenv("CONFIG_TABLE", "compass-config")

    def load(name, path):
        spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, path))
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m
    dh = load("dashboard_handlers", "lambdas/api/dashboard_handlers.py")
    monkeypatch.setitem(sys.modules, "dashboard_handlers", dh)
    h = load("archive_h_t", "lambdas/api/account_archive_handlers.py")
    h.dh = dh
    monkeypatch.setattr(dh, "_get_account_names", lambda ids: {GONE: "old-sandbox"} if GONE in ids else {})
    monkeypatch.setattr(h, "_orgs", orgs())
    return h, dh, config


def ev(body=None):
    return {"body": json.dumps(body) if body is not None else None,
            "requestContext": {"authorizer": {"userId": "admin.user", "groups": "Admins"}}}


def call(fn, body=None):
    r = fn(ev(body), None)
    return r["statusCode"], json.loads(r["body"])


def test_departed_preview_and_archive_all(api):
    h, dh, config = api
    code, body = call(h.handle_departed_get)
    assert code == 200 and body["orgAvailable"] is True and body["orgAccounts"] == 3
    assert [d["accountId"] for d in body["departed"]] == [GONE, SUSP]
    assert body["departed"][0]["name"] == "old-sandbox" and body["archived"] == []

    code, body = call(h.handle_archive, {"all": True})
    assert code == 200 and body["archived"] == 2
    code, body = call(h.handle_departed_get)
    assert body["departed"] == []
    assert {a["accountId"]: a["archivedBy"] for a in body["archived"]} == {GONE: "admin.user", SUSP: "admin.user"}
    assert next(a for a in body["archived"] if a["accountId"] == GONE)["resources"] == 6


def test_archive_refuses_active_accounts(api):
    h, _, _ = api
    code, body = call(h.handle_archive, {"accountIds": [LIVE]})
    assert code == 400 and body["error"]["code"] == "NOT_DEPARTED"
    code, body = call(h.handle_archive, {"accountIds": ["nope"]})
    assert code == 400


def test_archive_needs_org_listing(api, monkeypatch):
    h, _, _ = api
    monkeypatch.setattr(h, "_orgs", orgs(error="AccessDeniedException"))
    code, body = call(h.handle_archive, {"all": True})
    assert code == 409 and body["error"]["code"] == "ORG_UNAVAILABLE"
    code, body = call(h.handle_departed_get)          # the archive list still shows
    assert code == 200 and body["orgAvailable"] is False and body["departed"] == []


def test_restore_then_preview_marks_restored(api):
    h, _, _ = api
    call(h.handle_archive, {"accountIds": [GONE]})
    code, body = call(h.handle_restore, {"accountIds": [GONE]})
    assert code == 200 and body["restored"] == 1
    _, body = call(h.handle_departed_get)
    gone = next(d for d in body["departed"] if d["accountId"] == GONE)
    assert gone["restored"] is True and body["archived"] == []


def test_campaign_list_hides_archived_accounts(api, monkeypatch):
    h, dh, config = api
    camps = [{"campaignId": c, "service": c.split(":")[0], "eventTypeCode": "AWS_X", "status": "ACTIVE",
              "createdAt": "2026-12-01"} for c in ("ACM:1", "RDS:1")]
    real_table = dh._dynamodb.Table
    monkeypatch.setattr(dh, "_dynamodb", MagicMock(Table=lambda n: MagicMock(
        **{"scan.return_value": {"Items": camps}}) if n == dh.CAMPAIGNS_TABLE else real_table(n)))
    call(h.handle_archive, {"all": True})
    out = {c["campaignId"]: c for c in json.loads(dh.handle_campaigns_list({}, None)["body"])}
    assert out["ACM:1"]["accounts"] == [LIVE] and out["ACM:1"]["archivedAccounts"] == [GONE]
    assert out["ACM:1"]["archived"] is False
    assert out["RDS:1"]["accounts"] == [] and out["RDS:1"]["archived"] is True


def test_stats_items_skip_archived(api):
    h, dh, config = api
    call(h.handle_archive, {"accountIds": [GONE]})
    items = dh._campaign_stats_items({"campaignId": "ACM:1", "statsVersion": 1})
    assert [i["accountId"] for i in items] == [LIVE]
    assert len(dh._campaign_stats_items({"campaignId": "ACM:1", "statsVersion": 1}, include_archived=True)) == 2


def test_create_tickets_skips_archived_accounts(api, monkeypatch):
    h, dh, config = api
    monkeypatch.setenv("INTEGRATION_TOPIC_ARN", "arn:aws:sns:us-east-1:123456789012:t")
    r = boto3.resource("dynamodb", region_name="us-east-1")
    camps = r.create_table(TableName=dh.CAMPAIGNS_TABLE, BillingMode="PAY_PER_REQUEST",
                           KeySchema=[{"AttributeName": "campaignId", "KeyType": "HASH"}],
                           AttributeDefinitions=[{"AttributeName": "campaignId", "AttributeType": "S"}])
    res = r.create_table(TableName=dh.RESOURCES_TABLE, BillingMode="PAY_PER_REQUEST",
                         KeySchema=[{"AttributeName": "campaignId", "KeyType": "HASH"},
                                    {"AttributeName": "trackingKey", "KeyType": "RANGE"}],
                         AttributeDefinitions=[{"AttributeName": "campaignId", "AttributeType": "S"},
                                               {"AttributeName": "trackingKey", "AttributeType": "S"}])
    camps.put_item(Item={"campaignId": "ACM:1", "service": "ACM", "eventTypeCode": "AWS_ACM_X",
                         "status": "ACTIVE", "eventArn": "arn:aws:health:us-east-1::event/ACM/X/1"})
    for acct, key in ((LIVE, "r-live"), (GONE, "r-gone")):
        res.put_item(Item={"campaignId": "ACM:1", "trackingKey": key, "accountId": acct,
                           "entityValue": key, "healthStatus": "PENDING"})
    config.put_item(Item={"pk": "ROUTING_DEFAULT", "jira_project": "OPS", "jira_issue_type": "Task"})
    call(h.handle_archive, {"accountIds": [GONE]})

    sns = MagicMock()
    real_client = dh.boto3.client
    monkeypatch.setattr(dh.boto3, "client", lambda n, *a, **k: sns if n in ("sns", "s3") else real_client(n, *a, **k))
    out = dh.handle_create_tickets({"pathParameters": {"id": "ACM:1"}, "body": json.dumps({}),
                                    "requestContext": {"authorizer": {"userId": "admin.user"}}}, None)
    assert out["statusCode"] < 300, out["body"]
    published = json.dumps([c.kwargs or c.args for c in sns.publish.call_args_list], default=str)
    assert "r-live" in published and "r-gone" not in published


def test_coverage_leaves_out_archived_accounts(tables, monkeypatch):
    config, _ = tables
    aa.archive(config, [{"accountId": GONE}], "admin", aa.REASON_LEFT, NOW)
    spec = importlib.util.spec_from_file_location("cov_arch_t", os.path.join(ROOT, "lambdas/api/coverage_handlers.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    resources = [{"campaignId": "EC2:X", "routedVia": "account", "accountId": LIVE, "entityValue": "a"},
                 {"campaignId": "EC2:X", "routedVia": "error", "accountId": GONE, "entityValue": "b"}]
    monkeypatch.setattr(m, "_resources_table", lambda: MagicMock(**{"scan.return_value": {"Items": resources}}))
    monkeypatch.setattr(m, "_campaigns_table", lambda: MagicMock(**{"scan.return_value": {"Items": []}}))
    monkeypatch.setattr(m, "_config_table", lambda: config)
    b = json.loads(m.handle_routing_coverage({}, None)["body"])
    assert b["totalResources"] == 1 and b["coveragePercent"] == 100.0
    assert json.loads(m.handle_unroutable({}, None)["body"])["unroutableCount"] == 0


def test_routes_and_api_resources_registered():
    src = open(os.path.join(ROOT, "lambdas/api/handler.py")).read()
    for route in ('("GET", "/api/accounts/departed")', '("POST", "/api/accounts/archive")',
                  '("POST", "/api/accounts/restore")'):
        assert route in src
    stack = open(os.path.join(ROOT, "stacks/api_stack.py")).read()
    for res in ('add_resource("departed")', 'add_resource("archive")', 'add_resource("restore")'):
        assert res in stack
    recon = open(os.path.join(ROOT, "lambdas/reconciliation/handler.py")).read()
    assert "auto_archive(_orgs, _config_table, _stats_table, now_iso)" in recon
