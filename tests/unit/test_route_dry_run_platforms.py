"""POST /api/test/route also reports per-platform targets from the real routing."""
import importlib.util
import json
import os
import sys
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lambdas/shared/python"))
spec = importlib.util.spec_from_file_location("test_handlers_t", os.path.join(ROOT, "lambdas/api/test_handlers.py"))
th = importlib.util.module_from_spec(spec)
spec.loader.exec_module(th)

GROUP = "a" * 32


class FakeTable:
    def __init__(self, items):
        self.items = items

    def get_item(self, Key, **_):
        return {"Item": self.items[Key["pk"]]} if Key["pk"] in self.items else {}


def _run(items, **body):
    body = {"accountId": "600000000001", "service": "ec2", **body}
    with mock.patch.object(th, "_config_table", lambda: FakeTable(items)):
        r = th.handle_test_route({"body": json.dumps(body)}, None)
    assert r["statusCode"] == 200
    return json.loads(r["body"])


def test_servicenow_target_with_group_name_and_inheritance():
    b = _run({"ROUTING_DEFAULT": {"jira_project": "KAN", "snow_assignment_group_id": GROUP,
                                  "snow_assignment_group_name": "CPO Platforms Operations",
                                  "snow_record_type": "incident"},
              "ROUTING#600000000001": {"jira_project": "OPS"},
              "INTEGRATIONS_ENABLED": {"platforms": ["servicenow"]}})
    assert b["enabledPlatforms"] == ["servicenow"]
    snow = b["platforms"]["servicenow"]
    assert snow == {"assignmentGroupId": GROUP, "assignmentGroupName": "CPO Platforms Operations",
                    "recordType": "incident", "inheritedFrom": "ROUTING_DEFAULT"}
    assert b["fallbackChain"]          # legacy trace still returned


def test_routing_failure_still_returns_legacy_trace():
    with mock.patch("resolve_core.routing.resolve_routing", side_effect=RuntimeError("x")):
        b = _run({"ROUTING_DEFAULT": {"jira_project": "KAN"}})
    assert b["resolved"] is True and "platforms" not in b
