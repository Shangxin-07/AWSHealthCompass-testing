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


@pytest.fixture()
def campaign(api, monkeypatch):
    """ACM:1 with one live and one archived account's resource, ITSM routing, SNS stubbed."""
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
                         "status": "ACTIVE", "eventArn": "arn:aws:health:us-east-1::event/ACM/X/1",
                         "totalResourceCount": 5, "statsVersion": 1})
    for acct, key in ((LIVE, "r-live"), (GONE, "r-gone")):
        res.put_item(Item={"campaignId": "ACM:1", "trackingKey": key, "accountId": acct,
                           "entityValue": key, "healthStatus": "PENDING"})
    config.put_item(Item={"pk": "ROUTING_DEFAULT", "jira_project": "OPS", "jira_issue_type": "Task"})
    call(h.handle_archive, {"accountIds": [GONE]})
    sns = MagicMock()
    real_client = dh.boto3.client
    monkeypatch.setattr(dh.boto3, "client", lambda n, *a, **k: sns if n in ("sns", "s3") else real_client(n, *a, **k))
    return h, dh, res, camps, sns


def _create(dh):
    out = dh.handle_create_tickets({"pathParameters": {"id": "ACM:1"}, "body": json.dumps({}),
                                    "requestContext": {"authorizer": {"userId": "admin.user"}}}, None)
    return out["statusCode"], json.loads(out["body"])


def test_create_tickets_skips_archived_accounts(campaign):
    h, dh, res, _, sns = campaign
    code, body = _create(dh)
    assert code < 300, body
    published = json.dumps([c.kwargs or c.args for c in sns.publish.call_args_list], default=str)
    assert "r-live" in published and "r-gone" not in published
    gone = res.get_item(Key={"campaignId": "ACM:1", "trackingKey": "r-gone"})["Item"]
    assert "ticketGroupKey" not in gone                       # archived rows untouched


def test_create_tickets_refuses_when_only_archived_accounts_are_left(campaign):
    h, dh, res, camps, sns = campaign
    res.update_item(Key={"campaignId": "ACM:1", "trackingKey": "r-live"},
                    UpdateExpression="SET ticketId = :t", ExpressionAttributeValues={":t": "INC1"})
    code, body = _create(dh)
    assert code == 400 and body["error"]["code"] == "ALL_ARCHIVED"
    assert sns.publish.call_count == 0
    assert "campaignStatus" not in camps.get_item(Key={"campaignId": "ACM:1"})["Item"]   # never locked


def test_group_preview_leaves_out_archived_accounts(campaign):
    h, dh, *_ = campaign
    out = dh.handle_group_preview({"pathParameters": {"id": "ACM:1"}, "queryStringParameters": {"strategy": "per-account"}}, None)
    body = json.loads(out["body"])
    assert out["statusCode"] == 200, body
    assert body["totalResources"] == 1 and [g["accountIds"] for g in body["groups"]] == [[LIVE]]
    call(h.handle_restore, {"accountIds": [GONE]})
    for acct in (LIVE, GONE):
        aa.archive(dh._config_table(), [{"accountId": acct}], "t", aa.REASON_LEFT, NOW, override_restored=True)
    dh._clear_archive_cache()
    out = dh.handle_group_preview({"pathParameters": {"id": "ACM:1"}, "queryStringParameters": {"strategy": "per-account"}}, None)
    assert out["statusCode"] == 400 and json.loads(out["body"])["error"]["code"] == "ALL_ARCHIVED"


def test_resources_list_hides_archived_accounts(campaign):
    h, dh, *_ = campaign
    out = dh.handle_campaign_resources({"pathParameters": {"id": "ACM:1"}, "queryStringParameters": {}}, None)
    body = json.loads(out["body"])
    assert out["statusCode"] == 200, body
    assert [r["accountId"] for r in body["resources"]] == [LIVE]
    assert body["totalCount"] == 5 - 2                        # GONE's 2 ACM:1 resources (stats) hidden


def test_archive_all_leaves_restored_accounts_alone(api):
    h, _, _ = api
    call(h.handle_archive, {"accountIds": [GONE]})
    call(h.handle_restore, {"accountIds": [GONE]})
    code, body = call(h.handle_archive, {"all": True})
    assert code == 200 and body["archived"] == 1              # SUSP only
    assert set(aa.load_archived(h.dh._config_table())) == {SUSP}
    code, body = call(h.handle_archive, {"accountIds": [GONE]})   # its own Archive still works
    assert body["archived"] == 1


def test_is_archived(tables):
    config, _ = tables
    assert aa.is_archived(config, GONE) is False
    aa.archive(config, [{"accountId": GONE}], "t", aa.REASON_LEFT, NOW)
    assert aa.is_archived(config, GONE) is True
    aa.restore(config, [GONE], "t", NOW)
    assert aa.is_archived(config, GONE) is False
    assert aa.is_archived(config, "not-an-account") is False
    broken = MagicMock(**{"get_item.side_effect": ClientError({"Error": {"Code": "Throttling"}}, "GetItem")})
    assert aa.is_archived(broken, GONE) is False             # ingestion fails open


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
    assert "if is_archived(_config_table, affected_account):" in recon
    proc = open(os.path.join(ROOT, "lambdas/processor/handler.py")).read()
    assert proc.index("if is_archived(_config_table, affected_account):") < proc.index("_publish_to_sns(std_event, campaign_id)\n")


# ---------------------------------------------------------------- hardening (fail closed, totals)

def test_create_tickets_fails_closed_when_archive_unreadable(campaign, monkeypatch):
    h, dh, res, camps, sns = campaign

    def boom(_table):
        raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}}, "Scan")
    dh._clear_archive_cache()
    monkeypatch.setattr(dh.account_archive, "load_archived", boom)
    code, body = _create(dh)
    assert code == 503 and body["error"]["code"] == "ARCHIVE_UNAVAILABLE"
    assert sns.publish.call_count == 0
    assert "campaignStatus" not in camps.get_item(Key={"campaignId": "ACM:1"})["Item"]   # never locked
    # Pages still work (and show everything) when the archive can't be read.
    assert dh._archived_ids() == frozenset()


def test_create_tickets_sees_archive_made_in_another_instance(campaign):
    import time
    h, dh, res, _, sns = campaign
    # This instance cached "nothing archived" 5 s ago (fresh for pages, stale for ticketing).
    dh._archive_cache.update(at=time.monotonic() - 5, ids=frozenset())
    assert dh._archived_ids() == frozenset()
    code, body = _create(dh)
    assert code < 300, body
    published = json.dumps([c.kwargs or c.args for c in sns.publish.call_args_list], default=str)
    assert "r-live" in published and "r-gone" not in published


def test_alert_approvals_counts_leave_out_archived_accounts(campaign, monkeypatch):
    h, dh, res, camps, sns = campaign
    stats = boto3.resource("dynamodb", region_name="us-east-1").Table("compass-campaign-stats")
    stats.put_item(Item={"campaignId": "LAM:1", "accountId": GONE, "total": 3})
    camps.put_item(Item={"campaignId": "LAM:1", "service": "LAMBDA", "eventTypeCode": "AWS_LAMBDA_X",
                         "eventTypeCategory": "scheduledChange", "status": "FILTERED", "dispatched": False,
                         "totalResourceCount": 3, "statsVersion": 1})
    camps.update_item(Key={"campaignId": "ACM:1"}, UpdateExpression="SET eventTypeCategory = :c",
                      ExpressionAttributeValues={":c": "scheduledChange"})
    spec = importlib.util.spec_from_file_location("alert_h_t", os.path.join(ROOT, "lambdas/api/alert_handlers.py"))
    ah = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(ah)
    ah.dh = dh
    body = json.loads(ah.handle_alerts_list({}, None)["body"])
    types = {t["eventTypeCode"]: t for t in body["types"]}
    assert "AWS_LAMBDA_X" not in types                        # only an archived account
    acm = types["AWS_ACM_X"]
    assert (acm["campaigns"], acm["accounts"], acm["resources"]) == (1, 1, 3)   # GONE's 2 left out


def test_campaign_list_totals_leave_out_archived_accounts(api, monkeypatch):
    h, dh, config = api
    stats = boto3.resource("dynamodb", region_name="us-east-1").Table("compass-campaign-stats")
    stats.update_item(Key={"campaignId": "ACM:1", "accountId": GONE}, UpdateExpression="SET resolved = :r",
                      ExpressionAttributeValues={":r": 1})
    camps = [{"campaignId": "ACM:1", "service": "ACM", "eventTypeCode": "AWS_X", "status": "ACTIVE",
              "createdAt": "2026-12-01", "totalResourceCount": 5, "resolvedCount": 2}]
    real_table = dh._dynamodb.Table
    monkeypatch.setattr(dh, "_dynamodb", MagicMock(Table=lambda n: MagicMock(
        **{"scan.return_value": {"Items": camps}}) if n == dh.CAMPAIGNS_TABLE else real_table(n)))
    before = json.loads(dh.handle_campaigns_list({}, None)["body"])[0]
    assert (before["totalResources"], before["resolvedResources"]) == (5, 2)
    call(h.handle_archive, {"accountIds": [GONE]})
    after = json.loads(dh.handle_campaigns_list({}, None)["body"])[0]
    assert (after["totalResources"], after["resolvedResources"]) == (3, 1)   # GONE: 2 total, 1 resolved
