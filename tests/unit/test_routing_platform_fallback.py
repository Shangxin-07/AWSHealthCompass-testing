"""Per-platform routing fallback: a mapping lacking a platform's target uses the next tier's."""
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lambdas/shared/python"))

from resolve_core.routing import resolve_routing  # noqa: E402

GROUP_DEFAULT, GROUP_ACCT = "d" * 32, "a" * 32
ACCT = "600000000001"


def _route(cache, account=ACCT, service="EC2", account_tags=None):
    detail = {"affectedAccount": account, "service": service}
    return resolve_routing(detail, {"account": account}, account_tags or {}, [], cache)


DEFAULT = {"pk": "ROUTING_DEFAULT", "jira_project": "KAN", "jira_issue_type": "Task",
           "snow_assignment_group_id": GROUP_DEFAULT, "snow_record_type": "incident"}


def test_jira_only_account_mapping_falls_back_to_default_servicenow_group():
    cache = {"ROUTING_DEFAULT": DEFAULT, f"ROUTING#{ACCT}": {"jira_project": "OPS"}}
    r = _route(cache)
    assert r["resolvedBy"] == "account"
    assert r["platforms"]["jira"]["project"] == "OPS"            # account's own JIRA target kept
    snow = r["platforms"]["servicenow"]
    assert snow["assignmentGroupId"] == GROUP_DEFAULT and snow["recordType"] == "incident"
    assert snow["inheritedFrom"] == "ROUTING_DEFAULT"


def test_account_group_without_record_type_inherits_the_default_record_type():
    cache = {"ROUTING_DEFAULT": DEFAULT, f"ROUTING#{ACCT}": {"snow_assignment_group_id": GROUP_ACCT}}
    snow = _route(cache)["platforms"]["servicenow"]
    assert snow["assignmentGroupId"] == GROUP_ACCT and snow["recordType"] == "incident"
    assert "inheritedFrom" not in snow


def test_explicit_record_type_and_no_default_record_type():
    cache = {"ROUTING_DEFAULT": {"snow_assignment_group_id": GROUP_DEFAULT},
             f"ROUTING#{ACCT}": {"snow_assignment_group_id": GROUP_ACCT, "snow_record_type": "incident"}}
    assert _route(cache)["platforms"]["servicenow"]["recordType"] == "incident"
    cache[f"ROUTING#{ACCT}"] = {"snow_assignment_group_id": GROUP_ACCT}
    assert _route(cache)["platforms"]["servicenow"]["recordType"] == "change_request"


def test_service_routing_is_used_before_the_default():
    svc_group = "5" * 32
    cache = {"ROUTING_DEFAULT": DEFAULT, f"ROUTING#{ACCT}": {"jira_project": "OPS"},
             "SERVICE_ROUTING#EC2": {"snow_assignment_group_id": svc_group}}
    snow = _route(cache)["platforms"]["servicenow"]
    assert snow["assignmentGroupId"] == svc_group and snow["inheritedFrom"] == "SERVICE_ROUTING#EC2"
    assert snow["recordType"] == "incident"


def test_tag_mapping_without_servicenow_uses_the_account_mapping_then_default():
    cache = {"ROUTING_DEFAULT": DEFAULT,
             "ROUTING_STRATEGY": {"mode": "tag", "tag_key": "Team", "tag_source": "account"},
             "TAG_ROUTING#platform": {"jira_project": "PLAT"},
             f"ROUTING#{ACCT}": {"snow_assignment_group_id": GROUP_ACCT}}
    r = _route(cache, account_tags={"Team": "platform"})
    assert r["resolvedBy"] == "tag" and r["platforms"]["jira"]["project"] == "PLAT"
    assert r["platforms"]["servicenow"]["assignmentGroupId"] == GROUP_ACCT
    del cache[f"ROUTING#{ACCT}"]
    r = _route(cache, account_tags={"Team": "platform"})
    assert r["platforms"]["servicenow"]["assignmentGroupId"] == GROUP_DEFAULT


def test_jira_only_deployments_unchanged():
    cache = {"ROUTING_DEFAULT": {"jira_project": "KAN"}, f"ROUTING#{ACCT}": {"jira_project": "OPS"}}
    r = _route(cache)
    assert r["resolvedProject"] == "OPS" and set(r["platforms"]) == {"jira"}
