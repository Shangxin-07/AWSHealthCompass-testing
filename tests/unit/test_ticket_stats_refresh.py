"""Ticket writes by the ITSM integrations bring per-account ticket counts up to date.

Without this, Alert Approvals kept offering "Send now" (and campaign ticket
figures stayed stale) after tickets were created, until the hourly Sync recount.
"""
import importlib.util
import json
import os
import sys
from types import SimpleNamespace

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lambdas/shared/python"))
moto = pytest.importorskip("moto")
import boto3  # noqa: E402

from resolve_core import campaign_stats as cs  # noqa: E402

CID = "arn:aws:health:us-east-1::event/ACM/AWS_ACM_RENEWAL_STATE_CHANGE/x1"
A, B = "600000000001", "600000000003"
NOW = "2026-12-14T03:00:00Z"


@pytest.fixture()
def ddb(monkeypatch):
    for k, v in {"AWS_DEFAULT_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "t",
                 "AWS_SECRET_ACCESS_KEY": "t", "AWS_REGION": "us-east-1"}.items():
        monkeypatch.setenv(k, v)
    with moto.mock_aws():
        r = boto3.resource("dynamodb", region_name="us-east-1")
        s = lambda n: {"AttributeName": n, "AttributeType": "S"}
        res = r.create_table(TableName="compass-resources", BillingMode="PAY_PER_REQUEST",
                             KeySchema=[{"AttributeName": "campaignId", "KeyType": "HASH"},
                                        {"AttributeName": "trackingKey", "KeyType": "RANGE"}],
                             AttributeDefinitions=[s("campaignId"), s("trackingKey")])
        stats = r.create_table(TableName="compass-campaign-stats", BillingMode="PAY_PER_REQUEST",
                               KeySchema=[{"AttributeName": "campaignId", "KeyType": "HASH"},
                                          {"AttributeName": "accountId", "KeyType": "RANGE"}],
                               AttributeDefinitions=[s("campaignId"), s("accountId")])
        r.create_table(TableName="compass-config", BillingMode="PAY_PER_REQUEST",
                       KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
                       AttributeDefinitions=[s("pk")])
        r.create_table(TableName="compass-campaigns", BillingMode="PAY_PER_REQUEST",
                       KeySchema=[{"AttributeName": "campaignId", "KeyType": "HASH"}],
                       AttributeDefinitions=[s("campaignId")])
        for acct in (A, B):
            for i in range(3):
                v = f"arn:aws:acm:us-east-1:{acct}:certificate/c{i}"
                res.put_item(Item={"campaignId": CID, "trackingKey": v, "entityValue": v,
                                   "accountId": acct, "healthStatus": "PENDING",
                                   "ticketStatus": "none", "ticketId": "", "tickets": {}})
            # Stats as the Processor left them: everything unticketed.
            stats.put_item(Item={"campaignId": CID, "accountId": acct, "total": 3, "pending": 3,
                                 "resolved": 0, "t_none": 3})
        yield res, stats


def _summary(stats, acct):
    item = stats.get_item(Key={"campaignId": CID, "accountId": acct})["Item"]
    return cs.summarize_account(item)


def _ticket_rows(res, acct, ticket_id="INC1"):
    for i in range(3):
        res.update_item(Key={"campaignId": CID, "trackingKey": f"arn:aws:acm:us-east-1:{acct}:certificate/c{i}"},
                        UpdateExpression="SET ticketStatus = :s, ticketId = :t",
                        ExpressionAttributeValues={":s": "Created", ":t": ticket_id})


# ---------------------------------------------------------------- recount_account

def test_recount_account_rebuilds_only_that_account(ddb):
    res, stats = ddb
    _ticket_rows(res, A)
    assert cs.recount_account(res, stats, CID, A, NOW) is True
    a = _summary(stats, A)
    assert a["unticketedUnresolved"] == 0
    assert a["ticketStatus"] == {"Created": 3}
    assert (a["total"], a["pending"], a["resolved"]) == (3, 3, 0)
    assert _summary(stats, B)["unticketedUnresolved"] == 3        # untouched


def test_recount_account_ignores_bad_input_and_never_raises(ddb):
    res, stats = ddb
    assert cs.recount_account(res, stats, CID, "not-an-account", NOW) is False
    assert cs.recount_account(res, None, CID, A, NOW) is False
    assert cs.recount_account(res, stats, CID, "600000000099", NOW) is False   # no rows
    missing = boto3.resource("dynamodb", region_name="us-east-1").Table("no-such-table")
    assert cs.recount_account(res, missing, CID, A, NOW) is False             # ClientError swallowed


# ---------------------------------------------------------------- ServiceNow

class FakeSnow:
    def __init__(self):
        self.n = 0

    def create_ticket(self, req):
        self.n += 1
        return SimpleNamespace(ticket_id=f"INC00{self.n:05d}", ticket_url=f"https://x/{self.n}",
                               raw_response={"sys_id": f"sys{self.n}"})

    def update_ticket(self, ref, fields):
        pass

    def add_work_note(self, ref, note):
        pass

    def get_record_state(self, ref):
        return {"number": "", "state": "1", "stateLabel": "New", "closed": False}


def _load(name, rel):
    sys.path.insert(0, os.path.join(ROOT, os.path.dirname(rel)))
    spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, rel))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


def test_servicenow_ticket_updates_the_accounts_counts(ddb, monkeypatch):
    res, stats = ddb
    monkeypatch.setenv("STATS_TABLE", "compass-campaign-stats")
    m = _load("snow_stats_t", "lambdas/servicenow_integration/handler.py")
    target = {"assignmentGroupId": "grp1", "recordType": "incident"}
    payload = {"event": {"campaignId": CID, "affectedAccount": A, "service": "ACM",
                         "eventTypeCode": "AWS_ACM_RENEWAL_STATE_CHANGE", "action": "CREATE",
                         "accountTags": {}},
               "resources": [{"entityValue": f"arn:aws:acm:us-east-1:{A}:certificate/c{i}"} for i in range(3)],
               "routing": {"accountName": "lt-finance-prod", "platforms": {"servicenow": target}}}
    m._process_event(FakeSnow(), payload, target)
    assert _summary(stats, A)["unticketedUnresolved"] == 0
    assert _summary(stats, A)["ticketStatus"] == {"Created": 3}
    assert _summary(stats, B)["unticketedUnresolved"] == 3


def test_servicenow_without_stats_table_still_records_ticket(ddb, monkeypatch):
    res, stats = ddb
    monkeypatch.delenv("STATS_TABLE", raising=False)
    m = _load("snow_stats_t2", "lambdas/servicenow_integration/handler.py")
    target = {"assignmentGroupId": "grp1", "recordType": "incident"}
    payload = {"event": {"campaignId": CID, "affectedAccount": A, "service": "ACM",
                         "eventTypeCode": "AWS_ACM_RENEWAL_STATE_CHANGE", "action": "CREATE",
                         "accountTags": {}},
               "resources": [], "routing": {"platforms": {"servicenow": target}}}
    m._process_event(FakeSnow(), payload, target)
    rows = res.query(KeyConditionExpression="campaignId = :c",
                     ExpressionAttributeValues={":c": CID})["Items"]
    assert {r["ticketId"] for r in rows if r["accountId"] == A} == {"INC0000001"}
    assert _summary(stats, A)["unticketedUnresolved"] == 3        # unchanged: no table configured


# ---------------------------------------------------------------- Jira

def _jira(monkeypatch):
    monkeypatch.setenv("STATS_TABLE", "compass-campaign-stats")
    return _load("jira_stats_t", "lambdas/jira_integration/jira_handler.py")


def _sqs(payload):
    return {"Records": [{"messageId": "m1", "body": json.dumps({"Message": json.dumps(payload)})}]}


def test_jira_handle_refreshes_counts_after_the_message(ddb, monkeypatch):
    res, stats = ddb
    m = _jira(monkeypatch)
    payload = {"event": {"campaignId": CID, "affectedAccount": A},
               "resources": [{"accountId": A, "entityValue": "x"}]}

    def fake_handle(event, context):        # stands in for a successful ticket write
        _ticket_rows(res, A, "KAN-1")
        return {"batchItemFailures": []}
    monkeypatch.setattr(m, "_handle", fake_handle)
    assert m.handle(_sqs(payload), None) == {"batchItemFailures": []}
    assert _summary(stats, A)["unticketedUnresolved"] == 0
    assert _summary(stats, B)["unticketedUnresolved"] == 3


def test_jira_dashboard_invoke_refreshes_each_account(ddb, monkeypatch):
    res, stats = ddb
    m = _jira(monkeypatch)

    def fake_handle(event, context):
        _ticket_rows(res, A, "KAN-1")
        _ticket_rows(res, B, "KAN-2")
        return {"ticketsCreated": 2}
    monkeypatch.setattr(m, "_handle", fake_handle)
    event = {"source": "dashboard", "campaignId": CID,
             "resources": [{"accountId": A}, {"accountId": B}]}
    assert m.handle(event, None) == {"ticketsCreated": 2}
    assert _summary(stats, A)["unticketedUnresolved"] == 0
    assert _summary(stats, B)["unticketedUnresolved"] == 0


def test_jira_refresh_failure_never_fails_the_message(ddb, monkeypatch):
    m = _jira(monkeypatch)
    monkeypatch.setattr(m, "_handle", lambda e, c: {"batchItemFailures": []})

    def boom(event):
        raise RuntimeError("stats down")
    monkeypatch.setattr(m, "_refresh_ticket_stats", boom)
    assert m.handle(_sqs({"event": {"campaignId": CID}}), None) == {"batchItemFailures": []}
