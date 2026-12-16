"""Account names from Organizations: name-only mappings, the import path, and the daily sync."""
import importlib.util
import json
import logging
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

from resolve_core.account_names import sync_account_names  # noqa: E402
from resolve_core import routing  # noqa: E402

A, B, C = "111111111111", "222222222222", "333333333333"
GROUP = "a" * 32
NOW = "2026-12-16T02:00:00Z"


@pytest.fixture()
def config(monkeypatch):
    for k, v in {"AWS_DEFAULT_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "t",
                 "AWS_SECRET_ACCESS_KEY": "t", "AWS_REGION": "us-east-1"}.items():
        monkeypatch.setenv(k, v)
    with moto.mock_aws():
        r = boto3.resource("dynamodb", region_name="us-east-1")
        t = r.create_table(TableName="compass-config", BillingMode="PAY_PER_REQUEST",
                           KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
                           AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}])
        yield t


def orgs(accounts=None, error=None):
    pager = MagicMock()
    if error:
        pager.paginate.side_effect = ClientError({"Error": {"Code": error, "Message": "x"}}, "ListAccounts")
    else:
        pager.paginate.return_value = [{"Accounts": accounts[:1]}, {"Accounts": accounts[1:]}]
    return MagicMock(get_paginator=lambda _n: pager)


ORG = [{"Id": A, "Name": "Audit", "Status": "ACTIVE"},
       {"Id": B, "Name": "networks-dev", "Status": "ACTIVE"},
       {"Id": C, "Name": "isu-prod", "Status": "SUSPENDED"}]


# ---------------------------------------------------------------- daily sync

def test_sync_adds_missing_and_renames_without_touching_targets(config):
    config.put_item(Item={"pk": f"ROUTING#{A}", "account_id": A, "account_name": "old name",
                          "snow_assignment_group_id": GROUP, "snow_record_type": "incident"})
    config.put_item(Item={"pk": f"ROUTING#{B}", "account_id": B, "account_name": "networks-dev"})
    out = sync_account_names(orgs(ORG), config, NOW)
    assert out == {"status": "completed", "orgAccounts": 3, "added": 1, "renamed": 1, "failed": 0}
    a = config.get_item(Key={"pk": f"ROUTING#{A}"})["Item"]
    assert a["account_name"] == "Audit"
    assert a["snow_assignment_group_id"] == GROUP and a["snow_record_type"] == "incident"   # untouched
    c = config.get_item(Key={"pk": f"ROUTING#{C}"})["Item"]
    assert c["account_name"] == "isu-prod" and c["account_id"] == C
    assert "snow_assignment_group_id" not in c and "jira_project" not in c                 # name only
    assert "name_synced_at" not in config.get_item(Key={"pk": f"ROUTING#{B}"})["Item"]       # unchanged: not rewritten


def test_sync_skips_quietly_outside_the_management_account(config):
    out = sync_account_names(orgs(error="AccessDeniedException"), config, NOW)
    assert out == {"status": "skipped", "reason": "AccessDeniedException"}
    assert config.scan()["Items"] == []


# ---------------------------------------------------------------- routing

def test_name_only_mapping_routes_to_default_without_a_warning(caplog):
    cache = {f"ROUTING#{A}": {"pk": f"ROUTING#{A}", "account_name": "Audit"},
             "ROUTING_DEFAULT": {"pk": "ROUTING_DEFAULT", "snow_assignment_group_id": GROUP,
                                 "snow_record_type": "incident"}}
    with caplog.at_level(logging.WARNING):
        r = routing.resolve_account_routing(A, cache, "EC2")
    assert r["resolvedBy"] == "default"
    assert r["platforms"]["servicenow"]["assignmentGroupId"] == GROUP
    assert r["accountName"] == "Audit"
    assert "no platform targets" not in caplog.text
    # A mapping with neither a target nor a name is still flagged.
    with caplog.at_level(logging.WARNING):
        routing.resolve_account_routing(B, {f"ROUTING#{B}": {"pk": f"ROUTING#{B}"}, **cache}, "EC2")
    assert "no platform targets" in caplog.text


# ---------------------------------------------------------------- import (Edit Routing Rules → Save)

def _rh(monkeypatch, config):
    spec = importlib.util.spec_from_file_location("rh_names_t", os.path.join(ROOT, "lambdas/api/routing_handlers.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    monkeypatch.setattr(m, "_config_table", lambda: config)
    monkeypatch.setattr(m, "operative_platform", lambda _p: "servicenow")
    monkeypatch.setattr(m, "resolve_platforms", lambda _t: ["servicenow"])
    return m


def test_import_keeps_name_only_rows_and_saves_names(config, monkeypatch):
    m = _rh(monkeypatch, config)
    data = [{"accountId": A, "accountName": "Audit", "jiraProject": ""},
            {"accountId": B, "accountName": "networks-dev", "jiraProject": ""},
            {"accountId": C, "jiraProject": ""}]                       # no target, no name: invalid
    prev = json.loads(m.handle_routing_import({"body": json.dumps({"format": "json", "data": json.dumps(data)})}, None)["body"])
    prev = prev.get("data", prev)
    assert prev["totalValid"] == 2 and prev["totalInvalid"] == 1
    assert "account name" in prev["invalid"][0]["errors"][0]
    out = m.handle_routing_import_confirm({"body": json.dumps({"importId": prev["importId"]})}, None)
    assert out["statusCode"] == 200, out["body"]
    a = config.get_item(Key={"pk": f"ROUTING#{A}"})["Item"]
    assert a["account_name"] == "Audit" and not a.get("snow_assignment_group_id")


# ---------------------------------------------------------------- reconciliation hook

def test_reconciliation_syncs_names_even_with_the_health_api_off(config, monkeypatch):
    monkeypatch.setenv("CONFIG_TABLE", "compass-config")
    sys.path.insert(0, os.path.join(ROOT, "lambdas/reconciliation"))
    spec = importlib.util.spec_from_file_location("recon_names_t", os.path.join(ROOT, "lambdas/reconciliation/handler.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    calls = []
    monkeypatch.setattr(m, "sync_account_names", lambda o, t, now: calls.append(now) or {"status": "completed"})
    monkeypatch.setattr(m, "_health_api_enabled", lambda: False)
    out = m.lambda_handler({"detail-type": "Scheduled Event"}, None)
    assert out == {"status": "skipped", "reason": "health_api_disabled"}
    assert len(calls) == 1

    def boom(*_a):
        raise RuntimeError("orgs down")
    monkeypatch.setattr(m, "sync_account_names", boom)
    assert m.lambda_handler({"detail-type": "Scheduled Event"}, None)["reason"] == "health_api_disabled"
