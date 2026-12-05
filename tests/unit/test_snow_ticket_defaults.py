"""ServiceNow ticket field defaults: validation, incident body, lookups, endpoints."""
import importlib.util
import json
import os
import sys
from unittest.mock import MagicMock

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(__file__)))
sys.path.insert(0, os.path.join(ROOT, "lambdas/shared/python"))
sys.path.insert(0, os.path.join(ROOT, "lambdas/api"))

from resolve_core import snow_ticket_defaults as std  # noqa: E402
from resolve_core.itsm_client import TicketCreateRequest  # noqa: E402
from resolve_core.servicenow_client import ServiceNowClient  # noqa: E402

SVC = {"sysId": "c280757ddb1914505c7984a214961910", "name": "AWS - Curtin Account"}
CALLER = {"sysId": "328f663c" + "0" * 24, "name": "AWS Integration"}
GOOD = {"channel": "Event", "category": "Cloud & Hosting", "subcategory": "AWS",
        "service": SVC, "caller": CALLER, "impact": 3, "urgency": 2}


def test_validate_and_incident_fields():
    item, errors = std.validate(GOOD)
    assert errors == []
    assert std.incident_fields(item) == {
        "contact_type": "Event", "category": "Cloud & Hosting", "subcategory": "AWS",
        "business_service": SVC["sysId"], "caller_id": CALLER["sysId"]}
    assert std.levels(item) == (3, 2)
    # Empty fields are simply not set; levels default to Medium.
    item, errors = std.validate({})
    assert errors == [] and std.incident_fields(item) == {} and std.levels(item) == (2, 2)
    assert std.incident_fields(None) == {} and std.levels(None) == (2, 2)


@pytest.mark.parametrize("bad", [
    {"category": "x^y=z"}, {"channel": "a" * 81}, {"service": {"sysId": "nope"}},
    {"caller": "328f663c"}, {"impact": 4}, {"urgency": "2"}, ["x"],
])
def test_validate_rejects(bad):
    item, errors = std.validate(bad)
    assert item is None and errors


def _client():
    c = ServiceNowClient.__new__(ServiceNowClient)
    c._formatter = MagicMock(format_description=lambda content: "desc")
    c._record_type = "incident"
    c._instance_url = "https://x.service-now.com"
    return c


def _req(record_type, extra):
    return TicketCreateRequest(campaign_id="EC2:X", summary="s", description_content=None,
                               routing_target="g" * 32, record_type=record_type, extra_fields=extra)


def test_incident_body_uses_defaults_and_change_request_ignores_them():
    c = _client()
    extra = std.incident_fields(std.validate(GOOD)[0])
    body = c._build_create_body(_req("incident", extra))
    assert body["category"] == "Cloud & Hosting" and body["contact_type"] == "Event"
    assert body["business_service"] == SVC["sysId"] and body["caller_id"] == CALLER["sysId"]
    # Without defaults the previous behaviour is unchanged.
    assert c._build_create_body(_req("incident", {}))["category"] == "Cloud"
    # caller_id/contact_type aren't change_request fields.
    cr = c._build_create_body(_req("change_request", extra))
    assert "caller_id" not in cr and "contact_type" not in cr


def test_lookup_strips_encoded_query_operators():
    c = _client()
    c._request_with_retry = MagicMock(return_value={"result": [{"sys_id": SVC["sysId"], "name": SVC["name"]}]})
    assert c.lookup("service", "AWS^ORactive=false") == [{"sysId": SVC["sysId"], "name": SVC["name"], "detail": ""}]
    path = c._request_with_retry.call_args.args[1]
    # The user's ^ and = are removed, so the only operator is our ORDERBY.
    assert path.startswith("/api/now/table/cmdb_ci_service?sysparm_query=nameLIKEAWSORactivefalse%5EORDERBYname&")
    assert c.lookup("user", "a") == []   # too short: no call
    assert c._request_with_retry.call_count == 1


def test_integration_applies_defaults_to_incidents(monkeypatch):
    for k, v in {"AWS_DEFAULT_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "t", "AWS_SECRET_ACCESS_KEY": "t"}.items():
        monkeypatch.setenv(k, v)
    spec = importlib.util.spec_from_file_location("snow_int_t", os.path.join(ROOT, "lambdas/servicenow_integration/handler.py"))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m._config_table = MagicMock()
    m._config_table.get_item.return_value = {"Item": {"pk": std.PK, **std.validate(GOOD)[0]}}
    client = MagicMock()
    client.create_ticket.return_value = MagicMock(ticket_id="INC1", ticket_url="u", raw_response={"sys_id": "s"})
    payload = {"event": {"campaignId": "EC2:X", "service": "EC2", "eventTypeCode": "AWS_EC2_X"},
               "resources": [{"resourceId": "i-1"}], "routing": {}}
    m._create_ticket(client, payload, {"assignmentGroupId": "g" * 32, "recordType": "incident"})
    req = client.create_ticket.call_args.args[0]
    assert req.extra_fields["caller_id"] == CALLER["sysId"] and (req.impact, req.urgency) == (3, 2)
    client.create_ticket.reset_mock()
    m._create_ticket(client, payload, {"assignmentGroupId": "g" * 32, "recordType": "change_request"})
    req = client.create_ticket.call_args.args[0]
    assert req.extra_fields == {} and (req.impact, req.urgency) == (2, 2)


@pytest.fixture()
def api(monkeypatch):
    moto = pytest.importorskip("moto")
    import boto3
    for k, v in {"AWS_DEFAULT_REGION": "us-east-1", "AWS_ACCESS_KEY_ID": "t", "AWS_SECRET_ACCESS_KEY": "t"}.items():
        monkeypatch.setenv(k, v)
    with moto.mock_aws():
        boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="compass-config", BillingMode="PAY_PER_REQUEST",
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}],
            AttributeDefinitions=[{"AttributeName": "pk", "AttributeType": "S"}])
        mods = {}
        for name in ("dashboard_handlers", "routing_handlers"):
            spec = importlib.util.spec_from_file_location(name, os.path.join(ROOT, f"lambdas/api/{name}.py"))
            mods[name] = importlib.util.module_from_spec(spec)
            sys.modules[name] = mods[name]
            spec.loader.exec_module(mods[name])
        spec = importlib.util.spec_from_file_location("snow_defaults_t", os.path.join(ROOT, "lambdas/api/snow_defaults_handlers.py"))
        sd = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sd)
        yield sd, mods["routing_handlers"]
        for name in mods:
            sys.modules.pop(name, None)


def test_endpoints(api):
    sd, rh = api
    body = lambda out: json.loads(out["body"])
    view = body(sd.handle_ticket_defaults_get({}, None))
    assert view["configured"] is False and view["suggested"]["category"] == "Cloud & Hosting"
    ctx = {"requestContext": {"authorizer": {"userId": "admin@example.org"}}}
    out = sd.handle_ticket_defaults_save({"body": json.dumps(GOOD), **ctx}, None)
    assert out["statusCode"] == 200 and body(out)["caller"] == CALLER and body(out)["updatedBy"] == "admin@example.org"
    assert body(sd.handle_ticket_defaults_get({}, None))["service"] == SVC
    assert sd.handle_ticket_defaults_save({"body": json.dumps({"impact": 9})}, None)["statusCode"] == 400

    assert sd.handle_lookup({"queryStringParameters": {"type": "group", "q": "x"}}, None)["statusCode"] == 400
    sd.rh._get_snow_client_or_none = lambda: None
    assert sd.handle_lookup({"queryStringParameters": {"type": "user", "q": "AWS"}}, None)["statusCode"] == 409
    fake = MagicMock(); fake.lookup.return_value = [{"sysId": CALLER["sysId"], "name": "AWS Integration", "detail": "aws.int"}]
    sd.rh._get_snow_client_or_none = lambda: fake
    out = sd.handle_lookup({"queryStringParameters": {"type": "user", "q": "AWS"}}, None)
    assert out["statusCode"] == 200 and body(out)["results"][0]["name"] == "AWS Integration"


def test_routes_registered():
    src = open(os.path.join(ROOT, "lambdas/api/handler.py")).read()
    for r in ('("GET", "/api/config/servicenow/ticket-defaults")', '("POST", "/api/config/servicenow/ticket-defaults")',
              '("GET", "/api/config/servicenow/lookup")'):
        assert r in src


@pytest.mark.parametrize("table,state,active,closed", [
    ("incident", "6", "true", True),        # Resolved stays active
    ("incident", "2", "true", False),
    ("change_request", "4", "false", True), # Canceled
    ("change_request", "-5", "true", False),
    ("sc_task", "3", "false", True),        # unknown table: active flag decides
])
def test_get_record_state_closed(table, state, active, closed):
    from resolve_core.servicenow_client import ServiceNowClient
    c = ServiceNowClient.__new__(ServiceNowClient)
    c._record_type = "incident"
    seen = {}
    def req(method, path, body):
        seen["path"] = path
        return {"result": {"number": {"value": "X1", "display_value": "X1"},
                           "state": {"value": state, "display_value": "Lbl"},
                           "active": {"value": active, "display_value": active}}}
    c._request_with_retry = req
    out = c.get_record_state(f"{table}/abc")
    assert out["closed"] is closed and out["stateLabel"] == "Lbl" and out["number"] == "X1"
    assert seen["path"].startswith(f"/api/now/table/{table}/abc?")
