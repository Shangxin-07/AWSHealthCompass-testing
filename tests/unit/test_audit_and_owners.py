"""Audit trail (record, router hook, page, seeding) and account owner tags (moto)."""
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

from resolve_core import audit  # noqa: E402
from resolve_core.account_names import pick_owner_tags, sync_account_owners  # noqa: E402

NOW = "2026-12-16T02:00:00Z"
A, B, C = "111111111111", "222222222222", "333333333333"
ADMIN = {"authorizer": {"userId": "admin@example.org", "groups": "Admins"}}


@pytest.fixture()
def tables(monkeypatch):
    for k, v in {"AWS_DEFAULT_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "t", "AWS_SECRET_ACCESS_KEY": "t",
                 "AUDIT_TABLE": "compass-audit"}.items():
        monkeypatch.setenv(k, v)
    with moto.mock_aws():
        r = boto3.resource("dynamodb", region_name="us-east-1")
        s = lambda n: {"AttributeName": n, "AttributeType": "S"}
        for name, keys in (("compass-config", ("pk",)), ("compass-audit", ("pk", "sk")),
                           ("compass-campaigns", ("campaignId",)), ("compass-resources", ("campaignId", "trackingKey"))):
            ks = [{"AttributeName": keys[0], "KeyType": "HASH"}] + \
                 ([{"AttributeName": keys[1], "KeyType": "RANGE"}] if len(keys) > 1 else [])
            r.create_table(TableName=name, BillingMode="PAY_PER_REQUEST", KeySchema=ks,
                           AttributeDefinitions=[s(k) for k in keys])
        yield r


def entries(r):
    return r.Table("compass-audit").query(
        KeyConditionExpression=boto3.dynamodb.conditions.Key("pk").eq("AUDIT"), ScanIndexForward=False)["Items"]


# ---------------------------------------------------------------- module

def test_safe_fields_drop_credentials_and_trim():
    body = {"instanceUrl": "https://x.service-now.com", "username": "svc", "password": "hunter2",
            "apiToken": "t0k", "clientSecret": "s", "eventTypeCode": "AWS_X", "accountIds": [str(i) for i in range(40)],
            "nested": {"password": "p"}, "mode": "custom", "service": "x" * 500,
            "mappings": [{"accountId": A, "jiraProject": "OPS", "apiKey": "k"}]}
    out = audit.safe_fields(body)
    flat = json.dumps(out, default=str)
    for secret in ("hunter2", "t0k", "svc", "service-now", '"s"', '"k"', '"p"'):
        assert secret not in flat
    assert out["eventTypeCode"] == "AWS_X" and out["mode"] == "custom"
    assert len(out["accountIds"]) == 26 and out["accountIds"][-1] == "... and 15 more"
    assert len(out["service"]) == 200
    assert "nested" not in out and "mappings" not in out


def test_record_query_newest_first_and_paging(tables):
    t = tables.Table("compass-audit")
    for i in range(5):
        assert audit.record(t, actor="a", action=f"act{i}", now=f"2026-12-1{i}T00:00:00Z")
    items, nxt = audit.query(t, limit=2)
    assert [i["action"] for i in items] == ["act4", "act3"] and nxt
    items2, _ = audit.query(t, limit=10, cursor=nxt)
    assert [i["action"] for i in items2] == ["act2", "act1", "act0"]
    items3, _ = audit.query(t, since="2026-12-11", until="2026-12-13")
    assert [i["action"] for i in items3] == ["act3", "act2", "act1"]


def test_record_never_raises():
    bad = MagicMock()
    bad.put_item.side_effect = ClientError({"Error": {"Code": "X", "Message": "x"}}, "PutItem")
    assert audit.record(bad, actor="a", action="b", now=NOW) is False
    assert audit.record(None, actor="a", action="b", now=NOW) is False


def test_seed_once_from_config_history(tables):
    cfg, t = tables.Table("compass-config"), tables.Table("compass-audit")
    cfg.put_item(Item={"pk": "DISPATCH_RULE#r1", "event_type_pattern": "AWS_ACM_X", "approved_by": "ann",
                       "approved_at": "2026-12-01T00:00:00Z", "revoked_by": "bob", "revoked_at": "2026-12-02T00:00:00Z"})
    cfg.put_item(Item={"pk": f"ACCOUNT_ARCHIVE#{A}", "account_id": A, "archived_by": "daily job",
                       "archived_at": "2026-12-03T00:00:00Z", "reason": "left-organization",
                       "restored_by": "cat", "restored_at": "2026-12-04T00:00:00Z"})
    cfg.put_item(Item={"pk": "HEALTH_API_SETTINGS", "enabled": True, "updated_by": "dan", "updated_at": "2026-12-05T00:00:00Z"})
    assert audit.seed_once(t, cfg, NOW) == 5
    assert audit.seed_once(t, cfg, NOW) == 0          # only once
    got = [(e["action"], e["actor"], e.get("target", "")) for e in entries(tables)]
    assert got == [("Changed Health API connection", "dan", ""), ("Restored account", "cat", A),
                   ("Archived account", "daily job", A), ("Revoked alert type", "bob", "AWS_ACM_X"),
                   ("Approved alert type", "ann", "AWS_ACM_X")]
    assert all(e["details"]["fromHistory"] for e in entries(tables))


# ---------------------------------------------------------------- router hook + page

def load_api(monkeypatch):
    spec = importlib.util.spec_from_file_location("dashboard_handlers", os.path.join(ROOT, "lambdas/api/dashboard_handlers.py"))
    dh = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, "dashboard_handlers", dh)
    spec.loader.exec_module(dh)
    spec2 = importlib.util.spec_from_file_location("api_handler_t", os.path.join(ROOT, "lambdas/api/handler.py"))
    h = importlib.util.module_from_spec(spec2)
    spec2.loader.exec_module(h)
    return h


def ev(method, path, body=None, params=None, ctx=ADMIN, qs=None):
    return {"httpMethod": method, "resource": path, "body": json.dumps(body) if body is not None else None,
            "pathParameters": params, "queryStringParameters": qs, "requestContext": ctx}


def test_router_records_successful_writes_only(tables, monkeypatch):
    h = load_api(monkeypatch)
    calls = {"code": 200}
    fake = lambda e, c: {"statusCode": calls["code"], "body": json.dumps({"archived": 2, "failed": 0, "secret": "x"})}
    monkeypatch.setitem(h._ROUTES, ("POST", "/api/accounts/archive"), fake)
    monkeypatch.setitem(h._ROUTES, ("POST", "/api/notifications/preview"), fake)
    monkeypatch.setitem(h._ROUTES, ("POST", "/api/config/servicenow"), fake)

    h.lambda_handler(ev("POST", "/api/accounts/archive", {"accountIds": [A, B]}), None)
    h.lambda_handler(ev("POST", "/api/notifications/preview", {"kind": "digest"}), None)      # not audited
    h.lambda_handler(ev("POST", "/api/config/servicenow",
                        {"instanceUrl": "https://x", "username": "u", "password": "hunter2"}), None)
    calls["code"] = 400
    h.lambda_handler(ev("POST", "/api/accounts/archive", {"accountIds": [C]}), None)          # failed: not recorded
    viewer = {"authorizer": {"userId": "v", "groups": "Viewers"}}
    h.lambda_handler(ev("POST", "/api/accounts/archive", {"accountIds": [C]}, ctx=viewer), None)  # 403: not recorded

    got = {e["action"]: e for e in entries(tables)}
    assert sorted(got) == ["Archived accounts", "Changed ServiceNow connection"]
    snow, arch = got["Changed ServiceNow connection"], got["Archived accounts"]
    assert "hunter2" not in json.dumps(snow, default=str) and "https://x" not in json.dumps(snow, default=str)
    assert arch["actor"] == "admin@example.org" and arch["target"] == f"{A}, {B}"
    assert arch["details"]["accountIds"] == [A, B] and arch["details"]["result"]["archived"] == 2
    assert "secret" not in arch["details"]["result"]


def test_router_audit_failure_does_not_fail_request(tables, monkeypatch):
    h = load_api(monkeypatch)
    monkeypatch.setitem(h._ROUTES, ("POST", "/api/alerts/approve"), lambda e, c: {"statusCode": 200, "body": "{}"})
    broken = MagicMock()
    broken.put_item.side_effect = ClientError({"Error": {"Code": "AccessDenied", "Message": "x"}}, "PutItem")
    monkeypatch.setattr(h, "_audit_table", broken)
    out = h.lambda_handler(ev("POST", "/api/alerts/approve", {"eventTypeCode": "AWS_X"}), None)
    assert out["statusCode"] == 200


def test_audited_routes_exist():
    h_src = open(os.path.join(ROOT, "lambdas/api/handler.py")).read()
    spec = importlib.util.spec_from_file_location("h_src_only", os.path.join(ROOT, "lambdas/api/handler.py"))
    assert spec  # AUDITED keys must be real routes
    import re
    routes = set(re.findall(r'_ROUTES\[\("([A-Z]+)", "([^"]+)"\)\]', h_src)) | \
        set(re.findall(r'@_route\("([A-Z]+)", "([^"]+)"\)', h_src))
    audited = set(re.findall(r'\("([A-Z]+)", "(/api/[^"]+)"\): "', h_src))
    assert audited and audited <= routes, sorted(audited - routes)


def test_audit_page_lists_seeds_and_validates(tables, monkeypatch):
    h = load_api(monkeypatch)
    tables.Table("compass-config").put_item(Item={"pk": "HEALTH_API_SETTINGS", "enabled": True,
                                                  "updated_by": "dan", "updated_at": "2026-12-05T00:00:00Z"})
    monkeypatch.setitem(h._ROUTES, ("POST", "/api/alerts/approve"),
                        lambda e, c: {"statusCode": 200, "body": json.dumps({"approved": True})})
    h.lambda_handler(ev("POST", "/api/alerts/approve", {"eventTypeCode": "AWS_X", "eventTypeCategory": "issue"}), None)

    viewer = {"authorizer": {"userId": "v", "groups": "Viewers"}}
    out = h.lambda_handler(ev("GET", "/api/audit", ctx=viewer, qs={"limit": "1"}), None)
    assert out["statusCode"] == 200
    b = json.loads(out["body"])
    assert [e["action"] for e in b["entries"]] == ["Approved alert type"] and b["nextCursor"]
    assert b["entries"][0]["details"] == {"eventTypeCode": "AWS_X", "eventTypeCategory": "issue",
                                          "result": {"approved": True}}
    b2 = json.loads(h.lambda_handler(ev("GET", "/api/audit", ctx=viewer, qs={"cursor": b["nextCursor"]}), None)["body"])
    assert [e["action"] for e in b2["entries"]] == ["Changed Health API connection"]
    for qs in ({"since": "yesterday"}, {"cursor": "nope"}, {"limit": "x"}):
        assert h.lambda_handler(ev("GET", "/api/audit", ctx=viewer, qs=qs), None)["statusCode"] == 400


# ---------------------------------------------------------------- owners

def test_pick_owner_tags():
    tags = [{"Key": "curtin:description", "Value": "Payments app"},
            {"Key": "curtin:primary-contact-owner-name", "Value": "Pat Doe"},
            {"Key": "curtin:primary-contact-owner-email", "Value": "pat.doe@example.org"},
            {"Key": "cost-centre", "Value": "123"}]
    assert pick_owner_tags(tags) == ("pat.doe@example.org", "Payments app")
    assert pick_owner_tags([{"Key": "Owner", "Value": "Team Rocket"}]) == ("Team Rocket", "")
    assert pick_owner_tags([{"Key": "owner", "Value": ""}]) == ("", "")
    assert pick_owner_tags([]) == ("", "")


def orgs(tags_by_acct, accounts=(A, B, C), status=None, deny=False):
    m = MagicMock()
    pager = MagicMock()
    pager.paginate.return_value = [{"Accounts": [{"Id": a, "Name": a, "Status": (status or {}).get(a, "ACTIVE")}
                                                 for a in accounts]}]
    m.get_paginator.return_value = pager

    def tags(ResourceId, NextToken=None):
        if deny:
            raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": "x"}}, "ListTagsForResource")
        return {"Tags": tags_by_acct.get(ResourceId, [])}
    m.list_tags_for_resource.side_effect = tags
    return m


def test_owner_sync_writes_updates_and_removes(tables):
    cfg = tables.Table("compass-config")
    cfg.put_item(Item={"pk": f"ROUTING#{A}", "account_name": "app", "jira_project": "OPS"})
    cfg.put_item(Item={"pk": f"ROUTING#{B}", "account_name": "b", "owner": "old@example.org",
                       "account_description": "old", "owner_synced_at": "2026-12-01T00:00:00Z"})
    tags = {A: [{"Key": "curtin:primary-contact-owner-email", "Value": "pat@example.org"},
                {"Key": "curtin:description", "Value": "Payments"}],
            B: []}
    out = sync_account_owners(orgs(tags, status={C: "SUSPENDED"}), cfg, NOW)
    assert out["status"] == "completed" and out["orgAccounts"] == 2 and out["checked"] == 2 and out["changed"] == 2
    a = cfg.get_item(Key={"pk": f"ROUTING#{A}"})["Item"]
    assert (a["owner"], a["account_description"], a["jira_project"], a["account_name"]) == \
        ("pat@example.org", "Payments", "OPS", "app")      # routing untouched
    b = cfg.get_item(Key={"pk": f"ROUTING#{B}"})["Item"]
    assert "owner" not in b and "account_description" not in b and b["owner_synced_at"] == NOW
    assert "Item" not in cfg.get_item(Key={"pk": f"ROUTING#{C}"})   # suspended: skipped


def test_owner_sync_budget_and_order(tables):
    cfg = tables.Table("compass-config")
    cfg.put_item(Item={"pk": f"ROUTING#{A}", "owner_synced_at": "2026-12-10T00:00:00Z"})
    o = orgs({})
    out = sync_account_owners(o, cfg, NOW, budget_s=-1)
    assert out["checked"] == 0 and out["remaining"] == 3
    out = sync_account_owners(o, cfg, NOW)
    first = [c.kwargs["ResourceId"] for c in o.list_tags_for_resource.call_args_list]
    assert first == [B, C, A]                               # never-checked first


def test_owner_sync_without_permission_skips(tables):
    out = sync_account_owners(orgs({}, deny=True), tables.Table("compass-config"), NOW)
    assert out == {"status": "skipped", "reason": "AccessDeniedException"}


def test_seed_skips_history_already_recorded(tables):
    cfg, t = tables.Table("compass-config"), tables.Table("compass-audit")
    cfg.put_item(Item={"pk": "DISPATCH_RULE#old", "event_type_pattern": "AWS_OLD", "approved_by": "ann",
                       "approved_at": "2026-12-01T00:00:00Z"})
    cfg.put_item(Item={"pk": "DISPATCH_RULE#new", "event_type_pattern": "AWS_NEW", "approved_by": "bob",
                       "approved_at": "2026-12-16T03:00:00Z"})
    # The router recorded the new approval when it happened, before anyone opened the page.
    audit.record(t, actor="bob", action="Approved alert type", target="AWS_NEW", now="2026-12-16T03:00:00.120Z")
    assert audit.seed_once(t, cfg, NOW) == 1
    assert sorted(e.get("target") for e in entries(tables)) == ["AWS_NEW", "AWS_OLD"]


class RecordingTable:
    """Passes calls to the moto table, and fails like DynamoDB on unused ExpressionAttributeNames."""
    def __init__(self, table):
        self.t, self.updates = table, []

    def scan(self, **kw):
        return self.t.scan(**kw)

    def update_item(self, **kw):
        self.updates.append(kw)
        text = kw["UpdateExpression"]
        unused = [n for n in kw.get("ExpressionAttributeNames", {}) if n not in text]
        if unused:
            raise ClientError({"Error": {"Code": "ValidationException",
                                         "Message": f"unused in expressions: {unused}"}}, "UpdateItem")
        return self.t.update_item(**kw)


def test_owner_sync_owner_only_or_description_only(tables):
    cfg = RecordingTable(tables.Table("compass-config"))
    tags = {A: [{"Key": "curtin:primary-contact-owner-email", "Value": "pat@example.org"}],
            B: [{"Key": "curtin:description", "Value": "Payments"}],
            C: []}
    out = sync_account_owners(orgs(tags), cfg, NOW)
    assert (out["checked"], out["failed"], out["remaining"]) == (3, 0, 0), out
    assert tables.Table("compass-config").get_item(Key={"pk": f"ROUTING#{A}"})["Item"]["owner"] == "pat@example.org"
    assert tables.Table("compass-config").get_item(Key={"pk": f"ROUTING#{B}"})["Item"]["account_description"] == "Payments"
    assert "ExpressionAttributeNames" not in [u for u in cfg.updates if f"ROUTING#{C}" in u["Key"]["pk"]][0]


def test_owner_sync_counts_write_failures_once(tables):
    class Failing(RecordingTable):
        def update_item(self, **kw):
            raise ClientError({"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "x"}}, "UpdateItem")
    out = sync_account_owners(orgs({}), Failing(tables.Table("compass-config")), NOW)
    assert (out["checked"], out["failed"], out["remaining"]) == (0, 3, 0), out
